"""The built-in claude provider's stream translator (tools/providers/claude_stream.py, #717).

Claude Code's ``--output-format stream-json`` rows become Codex rows the runner already reads. The
three saved streams are trimmed live samples from Claude Code 2.1.299 on claude-haiku-4-5-20251001
(tools/fixtures/claude-2.1.299-run.jsonl, claude-2.1.299-resume.jsonl and
claude-2.1.299-length-stop.jsonl):

- run: ``claude -p --setting-sources project --model claude-haiku-4-5-20251001 --output-format stream-json
  --verbose --include-partial-messages --json-schema <schema> --permission-mode acceptEdits --allowedTools
  Bash Read``, prompt on stdin; three Bash calls exiting 7, 1 and 0, then the report. claude exited 0.
- resume: the same command with ``--resume <run's session>``; one Bash call, then the report. claude exited 0.
- length-stop: ``--tools Bash,Read,Edit,Write,Glob,Grep`` and the provider's other flags, with
  ``CLAUDE_CODE_MAX_OUTPUT_TOKENS=64``; three automatic continuations, then a length stop. claude exited 1.

claude-2.1.330-background.jsonl is a trimmed live sample from Claude Code 2.1.330 on claude-haiku-4-5
(``claude -p --output-format stream-json --verbose --allowedTools Bash``): one Bash call with
``run_in_background``, a result that ends the turn while the command runs, the task's end, and the new
turn Claude Code starts for it. The three ``keep_alive`` rows stand for the wait the #3989 run logged.

Cases labelled "synthesized" are shapes not yet seen live (Claude Code's own error texts, a refusal).
"""

import copy
import json
import math
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import autocode_event_metrics
import autocode_output_cap as output_cap
import autocode_provider_env as provider_env
import autocode_report_edits as report_edits
import autocode_support as support
import autocode_usage
from autocode_activity import ActivityMonitor
from autocode_util import file_hash
from providers import claude, claude_stream

FIXTURES = Path(__file__).resolve().parents[1] / "tools" / "fixtures"
RUN = FIXTURES / "claude-2.1.299-run.jsonl"
BACKGROUND = FIXTURES / "claude-2.1.330-background.jsonl"
RESUME = FIXTURES / "claude-2.1.299-resume.jsonl"
LENGTH_STOP = FIXTURES / "claude-2.1.299-length-stop.jsonl"
SESSION = "11111111-2222-4333-8444-555555555555"
STREAM = Path(claude_stream.__file__)
CODEX_TYPES = {
    "thread.started",
    "turn.started",
    "item.started",
    "item.updated",
    "item.completed",
    "usage.partial",
    "turn.completed",
    "turn.failed",
    "error",
}


def sample(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def translate(rows, exit_code=0, clock=None, **options):
    translator = claude_stream.Translator(clock=clock or (lambda: 0.0), **options)
    out = []
    for row in rows:
        out += translator.feed(row)
    end, code = translator.finish(exit_code)
    return out + end, code


def items(rows, kind=None, event="item.completed"):
    return [row["item"] for row in rows if row["type"] == event and (kind is None or row["item"]["type"] == kind)]


def init(session=SESSION):
    return {"type": "system", "subtype": "init", "session_id": session}


def tool_use(tool_id, name, arguments):
    message = {
        "id": f"msg_{tool_id}",
        "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": arguments}],
    }
    return {"type": "assistant", "message": message}


def tool_result(tool_id, content, *, is_error=False, meta=None):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": content, "is_error": is_error}
    return {"type": "user", "message": {"role": "user", "content": [block]}, "tool_use_result": meta}


def result(**fields):
    row = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": SESSION,
        "usage": {
            "input_tokens": 7,
            "cache_creation_input_tokens": 1,
            "cache_read_input_tokens": 2,
            "output_tokens": 3,
        },
        "total_cost_usd": 0.25,
    }
    row.update(fields)
    return row


def api_error(kind, text):
    message = {"id": "synthetic", "model": "<synthetic>", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": message, "error": kind, "is_api_error_message": True}


class TempMixin:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, rows, name="events.jsonl"):
        path = self.root / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path


class LiveSampleTests(TempMixin, unittest.TestCase):
    def test_live_bash_results_keep_their_real_exit_codes(self):
        rows, code = translate(sample(RUN))
        commands = items(rows, "command_execution")
        self.assertEqual([7, 1, 0], [item["exit_code"] for item in commands])
        self.assertEqual(["seven", "", "hello"], [item["aggregated_output"] for item in commands])
        self.assertEqual(["failed", "failed", "completed"], [item["status"] for item in commands])
        self.assertTrue(all(item["id"].startswith("item_") and item["id"][5:].isdigit() for item in commands))
        self.assertEqual([], [row for row in rows if "StructuredOutput" in json.dumps(row.get("item", {}))[:80]])
        reports = [item for item in items(rows) if item["id"] == claude_stream.REPORT_ITEM]
        self.assertEqual([{"ok": True, "codes": "7, 1, 0"}], [json.loads(item["text"]) for item in reports])
        self.assertEqual(
            [{"type": "thread.started", "thread_id": sample(RUN)[2]["session_id"]}, {"type": "turn.started"}], rows[:2]
        )
        self.assertEqual(1, sum(row["type"] == "thread.started" for row in rows))
        last = rows[-1]
        self.assertEqual("turn.completed", last["type"])
        self.assertEqual(
            {
                "input_tokens": 60174,
                "cached_input_tokens": 29842,
                "cache_write_tokens": 30314,
                "fresh_input_tokens": 18,
                "output_tokens": 559,
                "reasoning_output_tokens": 238,
            },
            last["usage"],
        )
        # Fresh input, cache writes and cache reads are the three parts of input, each counted once.
        self.assertEqual(last["usage"]["input_tokens"], 18 + 30314 + 29842)
        metrics = support.event_metrics(self.write(rows))
        self.assertEqual(30314, metrics["provider_tokens"]["cache_write_tokens"])
        self.assertEqual(18, metrics["provider_tokens"]["fresh_input_tokens"])
        self.assertEqual(0.0665591, last["cost_usd"])
        self.assertEqual(sample(RUN)[2]["session_id"], last["claude"]["session_id"])
        self.assertEqual(0, code)

    def test_a_finished_claude_stage_counts_its_cache_writes_and_is_complete(self):
        rows, _ = translate(sample(RUN))
        metrics = autocode_event_metrics.summarize(rows, {"accounting": {"requests": [], "issues": []}}, 0.0665591)
        record = {
            "stage": "builder",
            "role": "builder",
            "attempt_id": "001/builder-01",
            "engine": "opencode",  # the Claude facade runs on the OpenCode engine with Codex-shaped events
            "output_mode": "codex_events",
            "provider": "claude",
            "command": ["autocode", "--model", "claude-haiku-4-5"],
            "metrics": metrics,
        }
        measured = autocode_usage.accounting({"stages": [record]})
        attempt = measured["attempts"][0]
        self.assertEqual([], attempt["issues"])
        self.assertFalse(attempt["unobserved_usage_possible"])
        self.assertEqual(30314, attempt["tokens"]["cache_write_tokens"])
        self.assertEqual(
            {"value": 30314, "complete": True},
            {k: measured["tokens"]["cache_write_tokens"][k] for k in ("value", "complete")},
        )
        # A native OpenCode stage with no request finishes still says its usage may be unobserved.
        native = {**record, "output_mode": "opencode_events"}
        self.assertTrue(autocode_usage.accounting({"stages": [native]})["attempts"][0]["unobserved_usage_possible"])
        # A cut Claude stream stays a lower bound.
        cut = {**record, "metrics": {**metrics, "provider_tokens_partial": True}}
        self.assertTrue(autocode_usage.accounting({"stages": [cut]})["attempts"][0]["unobserved_usage_possible"])

    def test_the_terminal_row_names_each_provider_request_and_the_model_that_served_it(self):
        """#4239: each API message id Claude Code reported, once, with the model the provider resolved."""
        rows, _ = translate(sample(RUN))
        receipts = [
            {"id": "msg_011Cg1brq3R48ACjnBMXPCQj", "model": "claude-haiku-4-5-20251001"},
            {"id": "msg_011Cg1bs3RYmqziV9TnJjc3d", "model": "claude-haiku-4-5-20251001"},
        ]
        self.assertEqual(receipts, rows[-1]["provider_requests"])
        self.assertEqual(receipts, support.event_metrics(self.write(rows))["provider_receipts"])

    def test_a_request_receipt_is_never_invented_or_read_as_the_failure(self):
        """No message, no receipt; no model on the message, no model; a 429 in an id is no rate limit."""
        bare, _ = translate([init(), result()])
        self.assertNotIn("provider_requests", bare[-1])
        self.assertIsNone(support.event_metrics(self.write(bare))["provider_receipts"])
        unnamed, _ = translate([init(), tool_use("t1", "Read", {"file_path": "a"}), result()])
        self.assertEqual([{"id": "msg_t1", "model": None}], unnamed[-1]["provider_requests"])
        answer = {
            "type": "assistant",
            "message": {"id": "msg_429x", "model": "claude-sonnet-4-5", "content": [{"type": "text", "text": "Hi"}]},
        }
        failed, _ = translate(
            [
                init(),
                answer,
                api_error("server_error", "API Error"),
                result(is_error=True, result="API Error", api_error_status=500),
            ],
            1,
        )
        self.assertEqual("turn.failed", failed[-1]["type"])
        self.assertEqual([{"id": "msg_429x", "model": "claude-sonnet-4-5"}], failed[-1]["provider_requests"])
        self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", support.failure_status(self.write(failed)))

    def test_provider_receipts_merge_once_and_a_conflicting_model_stays_unknown(self):
        first = {
            "type": "turn.completed",
            "provider_requests": [{"id": "a", "model": "m1"}, {"id": "b", "model": None}],
        }
        second = {
            "type": "turn.failed",
            "provider_requests": [{"id": "b", "model": "m2"}, {"id": "a", "model": "m3"}, {"id": "c"}, "junk", {}],
        }
        merged = autocode_event_metrics.summarize([first, second], None, None)["provider_receipts"]
        self.assertEqual([{"id": "a", "model": None}, {"id": "b", "model": "m2"}, {"id": "c", "model": None}], merged)

    def test_cache_split_stays_unknown_unless_every_usage_row_reports_it(self):
        claude_row = {"input_tokens": 10, "cached_input_tokens": 4, "cache_write_tokens": 5, "fresh_input_tokens": 1}
        codex_row = {"input_tokens": 7, "cached_input_tokens": 2, "output_tokens": 1, "reasoning_output_tokens": 0}
        both = autocode_event_metrics.summarize(
            [{"type": "turn.completed", "usage": {**claude_row, "output_tokens": 1, "reasoning_output_tokens": 0}}] * 2,
            None,
            None,
        )["provider_tokens"]
        self.assertEqual((10, 2), (both["cache_write_tokens"], both["fresh_input_tokens"]))
        mixed = autocode_event_metrics.summarize(
            [
                {"type": "turn.completed", "usage": {**claude_row, "output_tokens": 1, "reasoning_output_tokens": 0}},
                {"type": "turn.completed", "usage": codex_row},
            ],
            None,
            None,
        )["provider_tokens"]
        self.assertNotIn("cache_write_tokens", mixed)
        self.assertNotIn("fresh_input_tokens", mixed)
        self.assertEqual(17, mixed["input_tokens"])

    def test_resumed_call_reports_only_its_own_cost(self):
        session = sample(RESUME)[2]["session_id"]
        rows, _ = translate(sample(RESUME), resumed=session, previous_cost=0.0665591)
        self.assertTrue(math.isclose(0.0120008, rows[-1]["cost_usd"], abs_tol=1e-9))
        unknown, _ = translate(sample(RESUME), resumed=session, previous_cost=None)
        self.assertNotIn("cost_usd", unknown[-1])
        self.assertIsNone(autocode_usage.reported_cost(unknown))
        # A resume Claude Code answered with another session forgets the ledger's total.
        other, _ = translate(sample(RESUME), resumed="another-session", previous_cost=0.0665591)
        self.assertNotIn("cost_usd", other[-1])

    def test_the_terminal_row_carries_the_saved_cost_state_for_reconciliation(self):
        rows, _ = translate(sample(RUN))
        state = rows[-1]["cost_state"]
        self.assertEqual(sample(RUN)[2]["session_id"], state["session_id"])
        self.assertAlmostEqual(0.0665591, state["total_cost_usd"])
        self.assertNotIn("previous_total_usd", state)  # a fresh session's total is its own spend
        self.assertEqual(0.0, state["updated_at"])
        session = sample(RESUME)[2]["session_id"]
        resumed, _ = translate(sample(RESUME), resumed=session, previous_cost=0.0665591)
        state = resumed[-1]["cost_state"]
        self.assertEqual(0.0665591, state["previous_total_usd"])  # the chain delta is this attempt's spend
        self.assertAlmostEqual(resumed[-1]["cost_usd"], state["total_cost_usd"] - state["previous_total_usd"])
        # A resume answered with another session keeps the ledger total out of the record, as out of the cost.
        other, _ = translate(sample(RESUME), resumed="another-session", previous_cost=0.0665591)
        self.assertNotIn("cost_state", other[-1])
        # A failed call still carries its spend; a cut stream knows no session total and reports none.
        failed, _ = translate([init(), result(is_error=True, subtype="error_max_structured_output_retries", result="")])
        self.assertAlmostEqual(0.25, failed[-1]["cost_state"]["total_cost_usd"])
        rows = sample(RUN)
        last_bash = max(
            index for index, row in enumerate(rows) if "tool_use_result" in row and "hello" in json.dumps(row)
        )
        out, _ = translate(rows[: last_bash + 1], exit_code=1)
        self.assertNotIn("cost_state", out[-1])

    def test_live_length_stop_is_an_authenticated_output_cap(self):
        rows, code = translate(sample(LENGTH_STOP), exit_code=1)
        self.assertEqual(0, code)
        last = rows[-1]
        self.assertEqual(("turn.failed", "output_token_limit"), (last["type"], last["error"]["code"]))
        message = last["error"]["message"]
        for words in ("output token limit", "64 output token maximum", "3 automatic continuations"):
            self.assertIn(words, message)
        self.assertFalse(message.startswith(output_cap.LENGTH_STOP))
        path = self.write(rows)
        self.assertTrue(output_cap.terminal_transport(path.read_text()))
        record = {"finished_at": "x", "exit_code": 0, "expected_session": None}
        self.assertEqual(output_cap.STATUS, support.failure_status(path, record=record))
        self.assertEqual(256, last["usage"]["output_tokens"])
        self.assertEqual("Claude Code exhausted its output token limit", support.terminal_failure_reason(path)[:44])

    def test_context_window_is_not_an_output_cap(self):
        """Synthesized: the same Claude error kind with Claude Code's context-window text."""
        rows = []
        for row in sample(LENGTH_STOP):
            text = json.dumps(row).replace(
                "Claude's response exceeded the 64 output token maximum.",
                "The model has reached its context window limit.",
            )
            rows.append(json.loads(text))
        out, code = translate(rows, exit_code=1)
        self.assertEqual("context_window_exceeded", out[-1]["error"]["code"])
        self.assertEqual(1, code)
        # A context-window stop is typed (#1942): a person names a model with a larger window.
        self.assertEqual("PAUSED_CONTEXT_WINDOW", support.failure_status(self.write(out)))

    def test_thinking_notes_earn_liveness(self):
        rows, _ = translate(sample(RUN))
        notes = [
            row
            for row in rows
            if row["type"] in ("item.updated", "item.completed") and row["item"]["type"] == "reasoning"
        ]
        self.assertTrue(
            notes and all("thinking ~" in row["item"]["text"] or "input" in row["item"]["text"] for row in notes)
        )
        self.assertTrue(
            notes[0]["item"]["text"].startswith("thinking ~50 tokens"), notes[0]
        )  # 2.1.299 streams no thinking text
        path = self.root / "events.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows[:2]))
        now = [0.0]
        monitor = ActivityMonitor(path, idle_seconds=300, tool_seconds=1800, clock=lambda: now[0])
        monitor.poll()
        now[0] = 200.0
        self.assertEqual(200.0, monitor.poll()["idle_seconds"])
        with path.open("a") as handle:
            handle.write(json.dumps(notes[0]) + "\n")
        snapshot = monitor.poll()
        self.assertEqual(("provider_active", 0), (snapshot["activity"], snapshot["idle_seconds"]))
        now[0] = 290.0
        with path.open("a") as handle:  # the same note again is not new progress
            handle.write(json.dumps(notes[0]) + "\n")
        self.assertEqual(90.0, monitor.poll()["idle_seconds"])
        with path.open("a") as handle:  # the grown note is
            handle.write(json.dumps(notes[1]) + "\n")
        self.assertEqual(0, monitor.poll()["idle_seconds"])


class BackgroundTaskTests(TempMixin, unittest.TestCase):
    """A command Claude Code moves to the background is a running tool until it ends (#3989)."""

    def wait_index(self, rows):
        return next(n for n, row in enumerate(rows) if row.get("type") == "keep_alive")

    def test_a_backgrounded_command_is_a_running_tool_not_inactivity(self):
        raw = sample(BACKGROUND)
        wait = self.wait_index(raw)
        translator = claude_stream.Translator(clock=lambda: 0.0)
        before = [event for row in raw[:wait] for event in translator.feed(row)]
        path = self.write(before)
        now = [0.0]
        monitor = ActivityMonitor(path, idle_seconds=300, tool_seconds=1800, clock=lambda: now[0])
        monitor.poll()
        now[0] = 1200.0
        snapshot = monitor.poll()  # 20 minutes of keep_alive rows: still the running command, not idle
        self.assertEqual(("running_tool", None), (snapshot["activity"], monitor.expired()), snapshot)
        bounded = ActivityMonitor(path, idle_seconds=300, tool_seconds=1800, clock=lambda: now[0])
        bounded.poll()
        now[0] = 1200.0 + 1800
        self.assertEqual("tool", bounded.expired()["kind"])  # the tool limit still bounds it
        now[0] = 1300.0
        after = [event for row in raw[wait:] for event in translator.feed(row)]
        with path.open("a") as handle:
            handle.write("".join(json.dumps(event) + "\n" for event in after))
        self.assertEqual(0, monitor.poll()["active_tool_count"])
        now[0] = 1300.0 + 300
        self.assertEqual("idle", monitor.expired()["kind"])  # once it ends, the inactivity limit applies again

    def test_the_turn_claude_code_starts_after_the_task_ends_is_translated(self):
        rows, code = translate(sample(BACKGROUND))
        self.assertEqual(0, code)
        self.assertEqual(set(), {row["type"] for row in rows} - CODEX_TYPES)
        command = items(rows, "command_execution")
        self.assertEqual(
            [(None, "moved to the background")], [(i["exit_code"], i["exit_code_unknown"]) for i in command]
        )
        started = items(rows, "tool_call", "item.started")
        task = [item for item in started if item["name"] == claude_stream.BACKGROUND_TOOL]
        self.assertEqual([{"description": "sleep 25; echo finished"}], [item["display_input"] for item in task])
        ended = [item for item in items(rows, "tool_call") if item["id"] == task[0]["id"]]
        self.assertEqual(["completed"], [item["status"] for item in ended])
        texts = [item["text"] for item in items(rows, "agent_message") if item["id"] == claude_stream.RESULT_TEXT_ITEM]
        self.assertEqual(["DONE"], texts)  # the new turn's answer, not the earlier "Waiting ..."
        self.assertEqual("turn.completed", rows[-1]["type"])

    def test_a_report_from_either_turn_is_the_stage_report(self):
        raw = sample(BACKGROUND)
        results = [n for n, row in enumerate(raw) if row.get("type") == "result"]
        later = copy.deepcopy(raw)
        later[results[-1]]["structured_output"] = {"verdict": "PASS"}
        earlier = copy.deepcopy(raw)
        earlier[results[0]]["structured_output"] = {"verdict": "FAIL"}
        for stream, verdict in ((later, "PASS"), (earlier, "FAIL")):
            rows, _ = translate(stream)
            report = [i["text"] for i in items(rows, "agent_message") if i["id"] == claude_stream.REPORT_ITEM]
            self.assertEqual([json.dumps({"verdict": verdict}, separators=(",", ":"))], report)

    def test_a_task_that_never_ends_is_closed_with_the_stage(self):
        raw = sample(BACKGROUND)
        rows, _ = translate(raw[: self.wait_index(raw)], exit_code=143)
        task = [i for i in items(rows, "tool_call") if i.get("name") == claude_stream.BACKGROUND_TOOL]
        self.assertEqual(["failed"], [item["status"] for item in task])

    def test_a_later_move_to_the_background_opens_the_tool_and_a_foreground_task_adds_none(self):
        task = {
            "type": "system",
            "subtype": "task_started",
            "task_id": "t1",
            "description": "pytest",
            "is_backgrounded": False,
        }
        moved = {"type": "system", "subtype": "task_updated", "task_id": "t1", "patch": {"is_backgrounded": True}}
        killed = {"type": "system", "subtype": "task_updated", "task_id": "t1", "patch": {"status": "killed"}}
        translator = claude_stream.Translator()
        self.assertEqual([], translator.feed(init()) and translator.feed(task))
        opened = translator.feed(moved)
        self.assertEqual(["item.started"], [row["type"] for row in opened])
        self.assertEqual([], translator.feed(moved))
        closed = translator.feed(killed)
        self.assertEqual([("item.completed", "failed")], [(row["type"], row["item"]["status"]) for row in closed])
        self.assertEqual([], translator.feed(moved))  # an ended task never reopens
        foreground = claude_stream.Translator()
        foreground.feed(init())
        ended = {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "completed"}
        self.assertEqual([], foreground.feed(task) + foreground.feed(ended))


class DisplayInputTests(unittest.TestCase):
    def test_a_tool_call_says_what_it_looked_at_for_the_live_log(self):
        """Synthesized Read, Grep, Glob and Task calls: the chat's live log names the file or search, not
        "Read a file", and the call's full signature never appears as ``arguments``."""
        import autocode_chat_activity as activity

        rows, _ = translate(
            [
                init(),
                tool_use("t1", "Grep", {"pattern": "def context_packet", "path": "/work/tools", "output_mode": "x"}),
                tool_result("t1", "tools/autocode_stage_context.py"),
                tool_use("t2", "Read", {"file_path": "/work/tools/autocode_stage_context.py", "limit": 40}),
                tool_result("t2", "source"),
                tool_use("t3", "Glob", {"pattern": "**/*.ts"}),
                tool_use("t4", "Task", {"description": "find the callers", "prompt": "p" * 500}),
                tool_use("t5", "WebFetch", {"url": "https://example.com/" + "a" * 400}),
                result(structured_output={"ok": True}),
            ]
        )
        started = items(rows, "tool_call", "item.started")
        self.assertEqual(
            [
                {"pattern": "def context_packet", "path": "/work/tools"},
                {"file_path": "/work/tools/autocode_stage_context.py"},
                {"pattern": "**/*.ts"},
                {"description": "find the callers"},
                {"url": "https://example.com/" + "a" * (claude_stream.DISPLAY_LIMIT - 20)},
            ],
            [item["display_input"] for item in started],
            "only what a call looked at, each bounded",
        )
        completed = items(rows, "tool_call")
        self.assertEqual(
            [started[0]["display_input"], started[1]["display_input"]], [item["display_input"] for item in completed]
        )
        self.assertTrue(all("arguments" not in item for item in started + completed))
        shown = [activity.item_event(row, "/work") for row in rows if row["type"] == "item.completed"]
        self.assertEqual(
            [
                ("Searched tools for “def context_packet”", "Searched code"),
                ("Read tools/autocode_stage_context.py", "Read files"),
            ],
            [(event["text"], event["summary"]) for _, event in filter(None, shown)],
        )
        shown = [activity.item_event(row, "/work")[1]["text"] for row in rows if row["type"] == "item.started"]
        self.assertEqual("Looked for files matching **/*.ts", shown[2])
        self.assertEqual("Asked a helper agent to find the callers", shown[3])

    def test_long_workspace_paths_are_not_truncated_at_display_limit(self):
        """#4388: Read/Grep/NotebookRead paths over 200 chars stay intact for citation checks."""
        deep = "/" + "/".join(["segment_" + "a" * 30 for _ in range(7)]) + "/target.py"
        notebook = "/" + "/".join(["segment_" + "b" * 30 for _ in range(7)]) + "/analysis.ipynb"
        self.assertGreater(len(deep), 260)
        rows, _ = translate(
            [
                init(),
                tool_use("t1", "Read", {"file_path": deep}),
                tool_result("t1", "x = 1\n"),
                tool_use("t2", "NotebookRead", {"notebook_path": notebook}),
                tool_result("t2", "{}"),
                tool_use("t3", "Grep", {"path": deep, "pattern": "q" * 300}),
                tool_result("t3", ""),
                result(structured_output={"ok": True}),
            ]
        )
        completed = items(rows, "tool_call")
        self.assertEqual(deep, completed[0]["display_input"]["file_path"])
        self.assertEqual(notebook, completed[1]["display_input"]["notebook_path"])
        self.assertEqual(deep, completed[2]["display_input"]["path"])
        self.assertEqual(claude_stream.DISPLAY_LIMIT, len(completed[2]["display_input"]["pattern"]))


class FailClosedTests(TempMixin, unittest.TestCase):
    def bash(self, block_content, *, is_error=False, meta=None, command="make test"):
        rows, _ = translate(
            [
                init(),
                tool_use("t1", "Bash", {"command": command}),
                tool_result("t1", block_content, is_error=is_error, meta=meta),
                result(structured_output={"ok": True}),
            ]
        )
        return rows, items(rows, "command_execution")[0]

    def test_unknown_exits_fail_closed(self):
        """Synthesized: results Claude Code reports without an exit code it vouches for."""
        cases = {
            "background": (
                "Command running in background",
                False,
                {"stdout": "", "stderr": "", "backgroundTaskId": "b1"},
            ),
            "timeout": ("partial", False, {"stdout": "partial", "stderr": "", "timedOutAfterMs": 120000}),
            "interrupted": ("partial", False, {"stdout": "partial", "stderr": "", "interrupted": True}),
            "denied": (
                "Permission to use Bash has been denied.",
                True,
                "Error: Permission to use Bash has been denied.",
            ),
            "disagreement": ("Exit code 7\nboom", True, "Error: Exit code 3\nboom"),
            "interpretation": (
                "done",
                False,
                {"stdout": "done", "stderr": "", "returnCodeInterpretation": "Files copied"},
            ),
        }
        for name, (content, is_error, meta) in cases.items():
            with self.subTest(name):
                rows, item = self.bash(content, is_error=is_error, meta=meta)
                self.assertIsNone(item["exit_code"])
                self.assertTrue(item["exit_code_unknown"])
                self.assertEqual("failed", item["status"])
                path = self.write(rows)
                check = {"command": "make test", "exit_code": None, "evidence_ref": "event:"}
                with self.assertRaises(ValueError):
                    support.verify_checks([check], self.root, path)
                cited = {"command": "make test", "exit_code": 0, "evidence_ref": "event:" + item["id"]}
                with self.assertRaises(ValueError):
                    support.verify_checks([cited], self.root, path)
        rows, item = self.bash("Exit code 2\nlong", is_error=True, meta="Error: Exit code 2\nlong")
        self.assertEqual((2, "long", "failed"), (item["exit_code"], item["aggregated_output"], item["status"]))
        meta = {"stdout": "head", "stderr": "", "persistedOutputPath": "/tmp/out.txt"}
        rows, item = self.bash("head", meta=meta)
        self.assertEqual((0, True), (item["exit_code"], item["output_truncated"]))
        rows, item = self.bash(
            "(Bash completed with no output)",
            meta={"stdout": "", "stderr": "", "returnCodeInterpretation": "No matches found"},
        )
        self.assertEqual((1, ""), (item["exit_code"], item["aggregated_output"]))
        path = self.write(rows)
        check = {"command": "make test", "exit_code": None, "evidence_ref": "event:"}
        support.verify_checks([check], self.root, path)
        self.assertEqual(1, check["exit_code"])

    def test_large_output_keeps_its_head_and_tail(self):
        text = "a" * 70000 + "MIDDLE" + "z" * 70000
        _, item = self.bash(text, meta={"stdout": text, "stderr": ""})
        self.assertTrue(
            item["aggregated_output"].startswith("a" * 100) and item["aggregated_output"].endswith("z" * 100)
        )
        self.assertNotIn("MIDDLE", item["aggregated_output"])
        self.assertIn("characters omitted", item["aggregated_output"])

    def test_api_errors_reach_their_pause(self):
        """Synthesized table: Claude Code's API-error shapes (binary 2.1.299) reach the matching pause."""
        allowed = {
            "type": "rate_limit_event",
            "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour", "overageStatus": "rejected"},
        }
        rejected = {
            "type": "rate_limit_event",
            "rate_limit_info": {"status": "rejected", "resetsAt": 1791966600, "rateLimitType": "five_hour"},
        }
        cases = {
            "usage limit": (
                [rejected, api_error("rate_limit", "You've hit your limit · resets 5pm")],
                {"api_error_status": 429},
                "PAUSED_BUDGET",
            ),
            "usage credits": (
                [api_error("unknown", "API Error")],
                {"api_error": "model_requires_usage_credits"},
                "PAUSED_BUDGET",
            ),
            "rate limit": (
                [allowed, api_error("rate_limit", "API Error: Request rejected (429)")],
                {"api_error_status": 429},
                "PAUSED_RATE_LIMIT",
            ),
            "overloaded": (
                [api_error("overloaded", "API Error: Overloaded")],
                {"api_error_status": 529},
                "PAUSED_PROVIDER_CAPACITY",
            ),
            "authentication": (
                [allowed, api_error("authentication_failed", "Invalid API key · Please run /login")],
                {"api_error_status": 401},
                "PAUSED_AUTH",
            ),
            "server": (  # a rate_limit_event arrives on every live call: a failure row must not read as one
                [allowed, api_error("server_error", "API Error: 500")],
                {"api_error_status": 500},
                "PAUSED_PROVIDER_UNCERTAIN",
            ),
        }
        for name, (before, fields, status) in cases.items():
            with self.subTest(name):
                said = before[-1]["message"]["content"][0]["text"]
                rows, code = translate([init(), *before, result(is_error=True, result=said, **fields)], exit_code=1)
                self.assertEqual("turn.failed", rows[-1]["type"])
                self.assertEqual(1, code)
                path = self.write(rows)
                self.assertEqual(status, support.failure_status(path), rows[-1])
                # An access probe can identify rejected authentication; a
                # launched stage still requires partial-work reconciliation.
                stage_status = "PAUSED_PROVIDER_UNCERTAIN" if name == "authentication" else status
                self.assertEqual(stage_status, support.failure_status(path, record={"stage": "requirements_gather"}))
                hint = provider_env.authentication_hint(rows, ["CLAUDE_CODE_OAUTH_TOKEN"])
                self.assertEqual(name == "authentication", bool(hint))
        rows, _ = translate(sample(RUN)[:4])  # init, status, rate_limit_event with overageStatus "rejected"
        self.assertNotIn("usage_limit", json.dumps(rows))
        rows, _ = translate([init(), allowed, result(structured_output={"ok": True})])
        self.assertEqual("turn.completed", rows[-1]["type"])
        self.assertEqual("five_hour", rows[-1]["claude"]["rate_limit"]["type"])
        refusal = [
            init(),
            {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_r", "usage": {}}}},
            {
                "type": "stream_event",
                "event": {"type": "message_delta", "delta": {"stop_reason": "refusal"}, "usage": {}},
            },
            result(result=""),
        ]
        rows, code = translate(refusal)
        self.assertEqual(("content_filter", 1), (rows[-1]["error"]["code"], code))
        self.assertEqual("PAUSED_CONTENT_FILTER", support.failure_status(self.write(rows)))

    def test_accepted_report_survives_a_later_api_error(self):
        """A live ladder-16 Builder (2026-09-30) submitted its report, then the API failed mid-response."""
        rows, code = translate(
            [
                init(),
                tool_use("t1", "StructuredOutput", {"summary": "done"}),
                tool_result("t1", "Structured output provided successfully", is_error=None),
                result(is_error=True, result="API Error: Server error mid-response"),
            ],
            exit_code=1,
        )
        self.assertEqual(("turn.completed", 0), (rows[-1]["type"], code))
        response = self.root / "response.txt"
        self.assertEqual({"summary": "done"}, claude.final_report(self.write(rows), response_path=response))
        self.assertEqual({"summary": "done"}, json.loads(response.read_text()))

    def test_a_rejected_report_is_never_the_report(self):
        rows, code = translate(
            [
                init(),
                tool_use("t1", "StructuredOutput", {"summary": "done"}),
                tool_result("t1", "Output does not match the schema", is_error=True),
                result(is_error=True, result="API Error: Server error mid-response"),
            ],
            exit_code=1,
        )
        self.assertEqual(("turn.failed", 1), (rows[-1]["type"], code))
        self.assertIn("Server error mid-response", rows[-1]["error"]["message"])
        with self.assertRaisesRegex(RuntimeError, "no successful terminal result"):
            claude.final_report(self.write(rows))
        retries = [
            init(),
            tool_use("t1", "StructuredOutput", {"summary": "wrong"}),
            tool_result("t1", "Output does not match the schema", is_error=True),
            result(is_error=True, subtype="error_max_structured_output_retries", result=""),
        ]
        rows, code = translate(retries, exit_code=1)
        self.assertEqual(("turn.completed", 0), (rows[-1]["type"], code))
        response = self.root / "response.txt"
        with self.assertRaises(RuntimeError) as raised:
            claude.final_report(self.write(rows), response_path=response)
        self.assertEqual(claude.FORMAT_REJECTION, str(raised.exception))
        self.assertEqual({"summary": "wrong"}, json.loads(response.read_text()))

    def test_a_retracted_report_is_never_the_report(self):
        """Synthesized from binary 2.1.299: a model fallback tombstones an attempt whose StructuredOutput was
        already accepted. stream-json never shows the tombstone; the result says no report survived."""
        accepted = [
            init(),
            tool_use("t1", "StructuredOutput", {"verdict": "PASS"}),
            tool_result("t1", "Structured output provided successfully", is_error=None),
        ]
        said = "Structured output was retracted by a model fallback and no retry produced a valid result"
        endings = {
            "retraction": {
                "subtype": "error_max_structured_output_retries",
                "terminal_reason": "structured_output_retry_exhausted",
            },
            "retry count": {"subtype": "error_max_structured_output_retries"},
        }
        for name, fields in endings.items():
            with self.subTest(name):
                rows, code = translate([*accepted, result(is_error=True, result=said, **fields)], exit_code=1)
                self.assertEqual(("turn.completed", 0), (rows[-1]["type"], code))
                self.assertEqual([], [item for item in items(rows) if item["id"] == claude_stream.REPORT_ITEM])
                with self.assertRaises(RuntimeError) as raised:  # the same-session format correction follows
                    claude.final_report(self.write(rows))
                self.assertEqual(claude.FORMAT_REJECTION, str(raised.exception))

    def test_a_lost_session_is_never_named_in_the_failure(self):
        """The runner matches a failure's row text; a session id can contain 429 (raw sidecar keeps stderr)."""
        session = "5e1f0a2c-4290-4b7e-9a1b-0c2d3e4f5a6b"
        lost = f"No conversation found with session ID: {session}\n"
        rows, code = claude_stream.Translator(resumed=session).finish(1, stderr_tail=lost)
        self.assertEqual(("session_not_found", 1), (rows[-1]["error"]["code"], code))
        self.assertNotIn("4290", json.dumps(rows))
        self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", support.failure_status(self.write(rows)))
        rows, _ = claude_stream.Translator().finish(1, stderr_tail=f"Error: session {session} is busy")
        self.assertEqual("provider_start_failed", rows[-1]["error"]["code"])
        self.assertNotIn("4290", json.dumps(rows))

    def test_a_failed_turns_numbers_never_read_as_a_rate_limit(self):
        """A failed row keeps its usage and cost for accounting; a 429 among their digits is no rate limit."""
        heavy = {
            "input_tokens": 12,
            "cache_creation_input_tokens": 3000,
            "cache_read_input_tokens": 54290,
            "output_tokens": 900,
        }
        cases = {
            "provider error": ("server_error", {"api_error_status": 500, "total_cost_usd": 0.04291}),
            "authentication": ("authentication_failed", {"api_error_status": 401, "usage": heavy}),
            "context window": (None, {"terminal_reason": "prompt_too_long", "total_cost_usd": 0.4291}),
            "context window text": (
                None,
                {"terminal_reason": "prompt_too_long", "total_cost_usd": 0.4291},
                "Prompt is too long \u00b7 the request is ~214290 tokens (limit 200000)",
            ),
        }
        for name, (kind, fields, *said) in cases.items():
            with self.subTest(name):
                text = said[0] if said else "API Error"
                before = [api_error(kind, text)] if kind else []
                rows, _ = translate([init(), *before, result(is_error=True, result=text, **fields)], 1)
                last = rows[-1]
                self.assertEqual("turn.failed", last["type"])
                self.assertIn("429", json.dumps([last["usage"], last["cost_usd"]]))
                path = self.write(rows)
                status = {"authentication": "PAUSED_AUTH"}.get(
                    name, "PAUSED_CONTEXT_WINDOW" if name.startswith("context window") else "PAUSED_PROVIDER_UNCERTAIN"
                )
                self.assertEqual(status, support.failure_status(path), last)
                self.assertEqual(
                    "PAUSED_CONTEXT_WINDOW" if name.startswith("context window") else "PAUSED_PROVIDER_UNCERTAIN",
                    support.failure_status(path, record={"stage": "requirements_gather"}),
                    last,
                )
                self.assertEqual(last["cost_usd"], autocode_usage.reported_cost(rows))  # still counted

    def test_a_cost_state_is_accounting_not_the_failure_text(self):
        """The cost state carries a cost and a clock; a 429 among their digits is no rate limit."""

        def run(session, stamp):
            rows, _ = translate(
                [
                    init(session),
                    api_error("server_error", "API Error"),
                    result(is_error=True, result="API Error", session_id=session, total_cost_usd=0.5),
                ],
                1,
                clock=lambda: stamp,
            )
            self.assertEqual("turn.failed", rows[-1]["type"])
            self.assertAlmostEqual(0.5, rows[-1]["cost_state"]["total_cost_usd"])  # still counted
            self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", support.failure_status(self.write(rows)), rows[-1])

        for session, stamp in (("s-session", 429.5), ("s-429", 0.0)):
            with self.subTest(session=session, stamp=stamp):
                run(session, stamp)

    def test_only_one_exact_whole_record_prices_a_cut_call(self):
        """Claude Code's saved cost state prices the cut call it names; nothing else does."""
        cases = {
            "the saved record": (
                [{"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 3.5, "hasUnknownModelCost": False}],
                3.5,
            ),
            "no record": ([], None),
            "a foreign session": (
                [
                    {
                        "type": "cost-state",
                        "sessionId": "another-session",
                        "totalCostUSD": 3.5,
                        "hasUnknownModelCost": False,
                    }
                ],
                None,
            ),
            "an unknown model cost": (
                [{"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 3.5, "hasUnknownModelCost": True}],
                None,
            ),
            "a dirty last row": (
                [
                    {"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 3.5, "hasUnknownModelCost": False},
                    {"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 4.0, "hasUnknownModelCost": True},
                ],
                None,
            ),
        }
        for name, (records, expected) in cases.items():
            with self.subTest(name):
                directory = self.root / "cases" / name.replace(" ", "-") / "workspace"
                directory.mkdir(parents=True)
                (directory / f"{SESSION}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in records))
                out, _ = translate([init()], 1, native_projects=[directory.parent])
                self.assertEqual(("turn.failed", "incomplete_turn"), (out[-1]["type"], out[-1]["error"]["code"]))
                state = out[-1].get("cost_state")
                if expected is None:
                    self.assertIsNone(state, out[-1])
                else:
                    self.assertEqual(SESSION, state["session_id"])
                    self.assertAlmostEqual(expected, state["total_cost_usd"])
                    self.assertNotIn("previous_total_usd", state)

    def test_two_saved_records_price_a_cut_call_only_when_they_agree(self):
        """The same session saved under two workspaces is one amount only when their totals agree."""
        for label, totals, expected in (("agreeing", (3.5, 3.5), 3.5), ("conflicting", (3.5, 4.0), None)):
            with self.subTest(label):
                projects = self.root / "two" / label
                for index, total in enumerate(totals):
                    directory = projects / f"workspace-{index}"
                    directory.mkdir(parents=True)
                    (directory / f"{SESSION}.jsonl").write_text(
                        json.dumps(
                            {
                                "type": "cost-state",
                                "sessionId": SESSION,
                                "totalCostUSD": total,
                                "hasUnknownModelCost": False,
                            }
                        )
                        + "\n"
                    )
                out, _ = translate([init()], 1, native_projects=[projects])
                state = out[-1].get("cost_state")
                if expected is None:
                    self.assertIsNone(state, out[-1])
                else:
                    self.assertAlmostEqual(expected, state["total_cost_usd"])

    def test_an_oversized_record_the_reader_cannot_inspect_stays_unknown(self):
        """A bounded read never prices from an earlier row when a later record could not be inspected."""
        directory = self.root / "big" / "workspace"
        directory.mkdir(parents=True)
        path = directory / f"{SESSION}.jsonl"
        clean = json.dumps(
            {"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 3.5, "hasUnknownModelCost": False}
        )
        oversize = json.dumps(
            {"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 4.0, "hasUnknownModelCost": False}
        ) + "x" * (2 << 20)
        path.write_text(clean + "\n" + oversize + "\n")
        out, _ = translate([init()], 1, native_projects=[self.root / "big"])
        self.assertIsNone(out[-1].get("cost_state"), out[-1])
        # A large line that cannot be a cost record is skipped, and the priced record still reads.
        path.write_text(clean + "\n" + json.dumps({"type": "tool_result", "content": "y" * (2 << 20)}) + "\n")
        out, _ = translate([init()], 1, native_projects=[self.root / "big"])
        self.assertAlmostEqual(3.5, out[-1]["cost_state"]["total_cost_usd"])

    def test_an_api_key_source_stops_the_stage(self):
        """An init row naming an API key source (synthesized: live subscription calls say "none")."""
        for source in ("ANTHROPIC_API_KEY", "apiKeyHelper", "/login managed key"):
            with self.subTest(source):
                row = {**init(), "apiKeySource": source}
                rows, code = translate([row, result(structured_output={"ok": True})])
                self.assertEqual(("billing_route", 1), (rows[-1]["error"]["code"], code))
                self.assertEqual([], [item for item in items(rows) if item["id"] == claude_stream.REPORT_ITEM])
                self.assertEqual("PAUSED_BILLING_ROUTE", support.failure_status(self.write(rows)))
        rows, code = translate([{**init(), "apiKeySource": "none"}, result(structured_output={"ok": True})])
        self.assertEqual(("turn.completed", 0), (rows[-1]["type"], code))

    def test_the_models_prose_is_never_the_provider_error(self):
        said = "I added the content filter quota check and a 429 retry but wrote no report."
        rows, code = translate([init(), result(result=said)])
        self.assertEqual(("turn.completed", 0), (rows[-1]["type"], code))
        self.assertEqual([], [row for row in rows if row["type"] in ("turn.failed", "error")])
        self.assertEqual(
            said, [item["text"] for item in items(rows) if item["id"] == claude_stream.RESULT_TEXT_ITEM][0]
        )
        response = self.root / "response.txt"
        with self.assertRaises(RuntimeError) as raised:
            claude.final_report(self.write(rows), response_path=response)
        self.assertEqual(claude.FORMAT_REJECTION, str(raised.exception))
        self.assertEqual(said, response.read_text())

    def test_a_cut_stream_is_incomplete_never_zero(self):
        rows = sample(RUN)
        last_bash = max(
            index for index, row in enumerate(rows) if "tool_use_result" in row and "hello" in json.dumps(row)
        )
        out, code = translate(rows[: last_bash + 1], exit_code=1)
        self.assertEqual(1, code)
        self.assertEqual(("turn.failed", "incomplete_turn"), (out[-1]["type"], out[-1]["error"]["code"]))
        partial = [row for row in out if row["type"] == "usage.partial"]
        self.assertEqual(1, len(partial))
        # The first message's own usage (message_start, then its latest message_delta); known zeros only.
        expected = {
            "input_tokens": 29852,
            "cached_input_tokens": 0,
            "cache_write_tokens": 29842,
            "fresh_input_tokens": 10,
            "output_tokens": 337,
            "reasoning_output_tokens": 95,
        }
        self.assertEqual(expected, partial[0]["usage"])
        self.assertNotIn("usage", out[-1])
        self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", support.failure_status(self.write(out)))
        metrics = support.event_metrics(self.root / "events.jsonl")
        self.assertTrue(metrics["provider_tokens_partial"])

    def test_exit_policy(self):
        success = [init(), result(structured_output={"ok": True})]
        self.assertEqual(9, translate(success, exit_code=9)[1])
        retries = [init(), result(is_error=True, subtype="error_max_structured_output_retries", result="")]
        self.assertEqual(0, translate(retries, exit_code=1)[1])
        translator = claude_stream.Translator()
        self.assertEqual(
            "provider_start_failed", translator.start_failure("/x/claude", FileNotFoundError("gone"))["error"]["code"]
        )
        mixed = [init(), init("other-session"), result(structured_output={"ok": True})]
        rows, code = translate(mixed)
        self.assertEqual(("session_changed", 1), (rows[-1]["error"]["code"], code))

    def test_only_codex_rows_reach_stdout(self):
        streams = [sample(RUN), sample(RESUME), sample(LENGTH_STOP), sample(RUN)[:40]]
        streams += [
            [init(), result(result="prose")],
            [
                init(),
                api_error("authentication_failed", "bad"),
                result(is_error=True, result="bad", api_error_status=401),
            ],
            [],
        ]
        for kind, status in (("rate_limit", 429), ("overloaded", 529), ("server_error", 500)):
            said = f"API Error: {status}"
            streams.append([init(), api_error(kind, said), result(is_error=True, result=said, api_error_status=status)])
        for index, stream in enumerate(streams):
            with self.subTest(index):
                rows, _ = translate(stream, exit_code=1)
                self.assertTrue(all(row["type"] in CODEX_TYPES for row in rows))
                self.assertFalse(any("sessionID" in json.dumps(row) for row in rows))
                terminals = [
                    position for position, row in enumerate(rows) if row["type"] in ("turn.completed", "turn.failed")
                ]
                self.assertEqual([len(rows) - 1], terminals)
                # An error row appears only right before an authentication failure (SPEC #717 3.3).
                errors = [position for position, row in enumerate(rows) if row["type"] == "error"]
                last = rows[-1]
                authentication = last["type"] == "turn.failed" and last["error"]["code"] == "authentication_failed"
                self.assertEqual([len(rows) - 2] if authentication else [], errors, rows)


class TextItemTests(unittest.TestCase):
    def stream(self, message, index, kind, **delta):
        if kind == "start":
            return {
                "type": "stream_event",
                "event": {"type": "content_block_start", "index": index, "content_block": delta},
            }
        if kind == "stop":
            return {"type": "stream_event", "event": {"type": "content_block_stop", "index": index}}
        return {"type": "stream_event", "event": {"type": "content_block_delta", "index": index, "delta": delta}}

    def message(self, identifier, *texts):
        rows = [
            {"type": "stream_event", "event": {"type": "message_start", "message": {"id": identifier, "usage": {}}}},
            self.stream(identifier, 0, "start", type="text", text=""),
        ]
        rows += [self.stream(identifier, 0, "delta", type="text_delta", text=text) for text in texts]
        return rows + [self.stream(identifier, 0, "stop"), {"type": "stream_event", "event": {"type": "message_stop"}}]

    def test_text_items_are_append_only_bounded_and_flushed(self):
        rows, _ = translate([init(), *self.message("msg_a", "Hello", " world"), *self.message("msg_b", "Second")])
        texts = items(rows, "agent_message")
        self.assertEqual(["Hello world", "Second"], [item["text"] for item in texts])
        self.assertEqual(2, len({item["id"] for item in texts}))
        self.assertEqual(["Hello"], [item["text"] for item in items(rows, "agent_message", "item.updated")][:1])
        big = "x" * 40000
        rows, _ = translate([init(), *self.message("msg_c", big)])
        chunks = items(rows, "agent_message")
        self.assertEqual(3, len(chunks))
        self.assertTrue(all(len(item["text"].encode()) <= claude_stream.ITEM_TEXT_LIMIT for item in chunks))
        self.assertEqual(big, "".join(item["text"] for item in chunks))
        self.assertTrue(
            all(
                len(row["item"]["text"].encode()) <= claude_stream.ITEM_TEXT_LIMIT
                for row in rows
                if "text" in row.get("item", {})
            )
        )
        notes = [
            init(),
            {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_t", "usage": {}}}},
            {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 50},
            {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 50},
            {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 120},
            {"type": "stream_event", "event": {"type": "message_stop"}},
        ]
        rows, _ = translate(notes)
        self.assertEqual(
            ["thinking ~50 tokens; thinking ~120 tokens; "], [item["text"] for item in items(rows, "reasoning")]
        )
        now = [0.0]

        def clock():
            now[0] += 0.5
            return now[0]

        pieces = [f"part {index} " for index in range(20)]
        rows, _ = translate([init(), *self.message("msg_d", *pieces)], clock=clock)
        updates = items(rows, "agent_message", "item.updated")
        self.assertLessEqual(len(updates), 1 + (20 * 0.5) // claude_stream.THROTTLE_SECONDS)
        self.assertTrue(all(b["text"].startswith(a["text"]) for a, b in zip(updates, updates[1:], strict=False)))
        self.assertEqual("".join(pieces), items(rows, "agent_message")[-1]["text"])


class ProcessTests(TempMixin, unittest.TestCase):
    def fake(self, body):
        path = self.root / "claude"
        path.write_text(f"#!{sys.executable}\nimport json, os, sys\n" + textwrap.dedent(body))
        path.chmod(0o755)
        return path

    def run_stream(self, claude_path, *options, schema=None, env=None, ledger="ledger"):
        schema_path = self.root / "schema.json"
        schema_path.write_text(json.dumps(schema if schema is not None else {"type": "object"}))
        argv = [sys.executable, "-I", str(STREAM), "--ledger", str(self.root / ledger), "--schema", str(schema_path)]
        argv += [*options, "--", str(claude_path), "-p", "--model", "m"]
        environment = {**os.environ, **(env or {})}
        return subprocess.run(argv, input="prompt", capture_output=True, text=True, timeout=60, env=environment)

    def test_main_startup_failures_are_one_terminal_row(self):
        fake = self.fake(
            """
            sys.stderr.write(os.environ.get("FAKE_ERROR", "Error: --json-schema must be a JSON object") + "\\n")
            sys.exit(1)
            """
        )
        done = self.run_stream(fake)
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(1, len(rows), done.stdout)
        self.assertEqual(("turn.failed", "provider_start_failed"), (rows[0]["type"], rows[0]["error"]["code"]))
        self.assertIn("Error: --json-schema must be a JSON object", rows[0]["error"]["message"])
        self.assertEqual((1, ""), (done.returncode, done.stderr))
        missing = self.run_stream(self.root / "no-such-claude")
        self.assertEqual(127, missing.returncode)
        self.assertEqual("provider_start_failed", json.loads(missing.stdout)["error"]["code"])
        lost = self.run_stream(fake, "--resumed", "s1", env={"FAKE_ERROR": "No conversation found with session ID: s1"})
        self.assertEqual("session_not_found", json.loads(lost.stdout)["error"]["code"])
        marker = self.root / "spawned"
        spawned = self.fake(f"open({str(marker)!r}, 'w').close()\n")
        huge = self.run_stream(spawned, schema={"description": "x" * 130000})
        self.assertEqual((2, ""), (huge.returncode, huge.stderr))
        self.assertIn("larger than one argv string", json.loads(huge.stdout)["error"]["message"])
        self.assertFalse(marker.exists())
        (self.root / "not-a-directory").write_text("a file")
        bad = self.run_stream(spawned, ledger="not-a-directory")
        self.assertEqual((70, ""), (bad.returncode, bad.stderr))
        self.assertEqual(["adapter_error"], [json.loads(line)["error"]["code"] for line in bad.stdout.splitlines()])
        self.assertNotIn("Traceback", bad.stdout)
        self.assertFalse(marker.exists())

    def test_main_stops_claude_that_would_bill_an_api_key(self):
        fake = self.fake(
            """
            import signal
            signal.alarm(20)  # only if the translator never stops it
            print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-key",
                              "apiKeySource": "ANTHROPIC_API_KEY"}), flush=True)
            signal.pause()
            """
        )
        done = self.run_stream(fake, "--raw", str(self.root / "raw.claude.jsonl"))
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(("billing_route", 1, ""), (rows[-1]["error"]["code"], done.returncode, done.stderr))
        raw = [json.loads(line) for line in (self.root / "raw.claude.jsonl").read_text().splitlines()]
        self.assertEqual({"type": "exit", "code": 143}, raw[-1])  # SIGTERM from the translator, not the alarm

    def test_main_inserts_json_schema_after_print_and_writes_the_ledger(self):
        argv_log = self.root / "argv.json"
        fake = self.fake(
            f"""
            json.dump(sys.argv, open({str(argv_log)!r}, "w"))
            print(json.dumps({{"type": "system", "subtype": "init", "session_id": "s-ledger"}}))
            print("not json")
            print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": "s-ledger",
                               "structured_output": {{"ok": True}}, "total_cost_usd": 0.5,
                               "usage": {{"input_tokens": 1, "cache_creation_input_tokens": 0,
                                          "cache_read_input_tokens": 0, "output_tokens": 1}}}}))
            """
        )
        done = self.run_stream(fake, "--raw", str(self.root / "raw.claude.jsonl"))
        self.assertEqual((0, ""), (done.returncode, done.stderr))
        argv = json.loads(argv_log.read_text())
        self.assertEqual(["-p", "--json-schema", '{"type":"object"}', "--model", "m"], argv[1:])
        ledger = json.loads((self.root / "ledger" / "s-ledger.json").read_text())
        self.assertEqual(("s-ledger", 0.5), (ledger["session_id"], ledger["total_cost_usd"]))
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(0.5, rows[-1]["cost_usd"])
        raw = [json.loads(line) for line in (self.root / "raw.claude.jsonl").read_text().splitlines()]
        self.assertEqual(["system", "result", "stderr", "exit"], [row["type"] for row in raw])
        resumed = self.run_stream(fake, "--resumed", "s-ledger")
        self.assertNotIn("cost_usd", json.loads(resumed.stdout.splitlines()[-1]))  # same total: nothing new spent

    def reported_spend(self, rows):
        """The public chain for these rows: one attempt's metrics, then its reported spend."""
        metrics = autocode_event_metrics.summarize(
            rows, {"accounting": {"requests": [], "complete": True, "issues": []}}, None
        )
        measured = autocode_usage.accounting(
            {
                "stages": [
                    {
                        "stage": "write_acceptance_tests",
                        "role": "Tester",
                        "attempt_id": "001/cut",
                        "command": ["autocode", "--model", "claude-opus-5-5"],
                        "interrupted": True,
                        "metrics": metrics,
                    }
                ]
            }
        )
        return measured["attempts"][0]["reported_cost_usd"]

    def test_an_interrupted_call_recovers_the_cli_cost_record_for_reconciliation(self):
        """A stream cut before its result prices from the CLI's saved cost record (#2599 review)."""
        home = self.root / "home"
        transcript = home / ".claude" / "projects" / "workspace" / f"{SESSION}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(
            json.dumps(
                {
                    "type": "cost-state",
                    "sessionId": SESSION,
                    "totalCostUSD": 3.5,
                    "totalDuration": 2000,
                    "modelUsage": {},
                    "hasUnknownModelCost": False,
                }
            )
            + "\n"
        )
        fake = self.fake(
            f"""
            print(json.dumps({{"type": "system", "subtype": "init", "session_id": {SESSION!r}}}), flush=True)
            raise SystemExit(143)
            """
        )
        done = self.run_stream(fake, env={"HOME": str(home), "CLAUDE_CONFIG_DIR": str(self.root / "config")})
        self.assertEqual((143, ""), (done.returncode, done.stderr))
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(("turn.failed", "incomplete_turn"), (rows[-1]["type"], rows[-1]["error"]["code"]))
        state = rows[-1]["cost_state"]
        self.assertEqual(SESSION, state["session_id"])
        self.assertAlmostEqual(3.5, state["total_cost_usd"])
        self.assertNotIn("previous_total_usd", state)
        self.assertAlmostEqual(3.5, self.reported_spend(rows))

    def test_a_resumed_interrupted_call_prices_only_its_own_chain_delta(self):
        """The resumed cut call prices its own spend: the saved total minus the earlier attempt's (#2592)."""
        home = self.root / "home"
        transcript = home / ".claude" / "projects" / "workspace" / f"{SESSION}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(
            json.dumps({"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 3.0, "hasUnknownModelCost": False})
            + "\n"
        )
        (self.root / "ledger").mkdir(exist_ok=True)
        (self.root / "ledger" / f"{SESSION}.json").write_text(
            json.dumps({"session_id": SESSION, "total_cost_usd": 1.0})
        )
        fake = self.fake(
            f"""
            print(json.dumps({{"type": "system", "subtype": "init", "session_id": {SESSION!r}}}), flush=True)
            raise SystemExit(143)
            """
        )
        done = self.run_stream(
            fake, "--resumed", SESSION, env={"HOME": str(home), "CLAUDE_CONFIG_DIR": str(self.root / "config")}
        )
        self.assertEqual(143, done.returncode)
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        state = rows[-1]["cost_state"]
        self.assertAlmostEqual(3.0, state["total_cost_usd"])
        self.assertAlmostEqual(1.0, state["previous_total_usd"])
        self.assertAlmostEqual(2.0, self.reported_spend(rows))

    def test_a_report_edit_offer_reaches_claude_code_without_autocodes_annotation(self):
        # Live, Claude Code 2.1.314 refused the Requirements report repair before any request:
        # "Error: --json-schema is not a valid JSON Schema: strict mode: unknown keyword:
        # "x-autocode-report-edits"". This fake refuses an unknown top-level keyword the same way.
        argv_log = self.root / "argv.json"
        report = {report_edits.KEY: {"summary": "fixed", "x-note": "preserved"}}
        fake = self.fake(
            f"""
            schema = json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
            json.dump(schema, open({str(argv_log)!r}, "w"))
            unknown = sorted(set(schema) - {{"type", "properties", "required", "additionalProperties"}})
            if unknown:
                sys.stderr.write(f'Error: --json-schema is not a valid JSON Schema: strict mode: unknown keyword: "{{unknown[0]}}"\\n')
                sys.exit(1)
            print(json.dumps({{"type": "system", "subtype": "init", "session_id": "s-edits"}}))
            print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": "s-edits",
                               "structured_output": {report!r}, "total_cost_usd": 0.01}}))
            """
        )
        source = self.root / "requirements-gather-01.json"
        source.write_text(json.dumps({"summary": "first"}))
        original = self.root / "requirements.schema.json"
        named = {"summary": {"type": "string"}, "x-note": {"type": "string"}}  # a field named x-…, kept
        original.write_text(json.dumps({"type": "object", "properties": named, "required": ["summary"]}))
        descriptor = {
            "path": str(source),
            "sha256": file_hash(source),
            "format": "json",
            "truncated": False,
            "content": {"summary": "first"},
        }
        offered = json.loads(report_edits.prepare(original, descriptor, "requirements_gather").read_text())
        self.assertIn(report_edits.META, offered)  # the runner reads it back from the file
        done = self.run_stream(fake, schema=offered)
        self.assertEqual((0, ""), (done.returncode, done.stderr), done.stdout)
        sent = json.loads(argv_log.read_text())
        self.assertEqual({key: value for key, value in offered.items() if key != report_edits.META}, sent)
        self.assertEqual({report_edits.KEY}, set(sent["properties"]))
        self.assertEqual([report_edits.KEY], sent["required"])
        full_report = sent["properties"][report_edits.KEY]["anyOf"][1]
        self.assertEqual(named, full_report["properties"])
        self.assertEqual(set(named), set(full_report["required"]))
        self.assertFalse(full_report["additionalProperties"])
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        delivered = [item for item in items(rows) if item["id"] == claude_stream.REPORT_ITEM]
        self.assertEqual([report], [json.loads(item["text"]) for item in delivered])
        self.assertEqual("turn.completed", rows[-1]["type"])

    def test_split_system_and_user_prompt_enforces_system_limit_and_fallbacks(self):
        from unittest import mock

        base_sys = "CLAUDE CODE OUTPUT CONTRACT\n"
        handoff = {
            "acceptance_criteria": ["AC1"],
            "stage": "builder",
            "workspace": "/repo",
            "current_task": {"id": "T1"},
            "validation": {"verdict": "FAIL"},
        }
        raw = "Stage body.\n\nCURRENT HANDOFF DATA\n" + json.dumps(handoff, separators=(",", ":"))
        sys_out, user_out = claude_stream.split_system_and_user_prompt(base_sys, raw)
        self.assertIn("CLAUDE CODE OUTPUT CONTRACT", sys_out)
        self.assertIn("Stage body.", sys_out)
        self.assertIn("\nSTABLE HANDOFF DATA\n", sys_out)
        sys_handoff = json.loads(sys_out.split("\nSTABLE HANDOFF DATA\n", 1)[1])
        self.assertEqual({"acceptance_criteria", "stage", "workspace"}, set(sys_handoff))
        self.assertTrue(user_out.startswith("\nCURRENT HANDOFF DATA\n"))
        user_handoff = json.loads(user_out.split("\nCURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual({"current_task", "validation"}, set(user_handoff))

        # Fall back to instructions-only in system prompt when stable handoff pushes over limit.
        oversized = {"stage": "builder", "workspace": "w" * 500, "validation": {"x": 1}}
        raw_over = "Stage body.\n\nCURRENT HANDOFF DATA\n" + json.dumps(oversized, separators=(",", ":"))
        with mock.patch.object(claude_stream, "SYSTEM_PROMPT_LIMIT", 120):
            sys_fb, user_fb = claude_stream.split_system_and_user_prompt(base_sys, raw_over)
            self.assertNotIn("\nSTABLE HANDOFF DATA\n", sys_fb)
            self.assertIn("Stage body.", sys_fb)
            self.assertEqual(oversized, json.loads(user_fb.split("\nCURRENT HANDOFF DATA\n", 1)[1]))

        # Fall back to unchanged (base_sys, raw) if even instructions exceed SYSTEM_PROMPT_LIMIT,
        # or if prompt has no valid CURRENT HANDOFF DATA JSON object.
        with mock.patch.object(claude_stream, "SYSTEM_PROMPT_LIMIT", 10):
            self.assertEqual((base_sys, raw_over), claude_stream.split_system_and_user_prompt(base_sys, raw_over))
        self.assertEqual(
            (base_sys, "plain prompt"), claude_stream.split_system_and_user_prompt(base_sys, "plain prompt")
        )

    def test_first_request_usage_tracks_cold_first_message_and_ignores_rate_limit_digits(self):
        msg1 = {
            "type": "assistant",
            "message": {
                "id": "msg_1",
                "usage": {
                    "input_tokens": 50,
                    "cache_creation_input_tokens": 20429,
                    "cache_read_input_tokens": 2000,
                    "output_tokens": 100,
                },
                "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "true"}}],
            },
        }
        msg2 = {
            "type": "assistant",
            "message": {
                "id": "msg_2",
                "usage": {
                    "input_tokens": 30,
                    "cache_creation_input_tokens": 500,
                    "cache_read_input_tokens": 40000,
                    "output_tokens": 150,
                },
                "content": [{"type": "text", "text": "done"}],
            },
        }
        final = result(
            usage={
                "input_tokens": 80,
                "cache_creation_input_tokens": 20929,
                "cache_read_input_tokens": 42000,
                "output_tokens": 250,
            },
            structured_output={"ok": True},
        )
        rows, code = translate([init(), msg1, msg2, final])
        self.assertEqual(0, code)
        terminal = rows[-1]
        self.assertEqual("turn.completed", terminal["type"])
        self.assertEqual(2000, terminal["first_request_usage"]["cached_input_tokens"])
        self.assertEqual(20429, terminal["first_request_usage"]["cache_write_tokens"])
        self.assertEqual(42000, terminal["usage"]["cached_input_tokens"])

        metrics = autocode_event_metrics.summarize(rows, None, None)
        self.assertEqual(2000, metrics["first_request_tokens"]["cached_input_tokens"])
        self.assertEqual(20429, metrics["first_request_tokens"]["cache_write_tokens"])

        # Numbers like 429 in first_request_usage on turn.failed must never misclassify a generic failure.
        failed_msg = {
            "type": "assistant",
            "message": {
                "id": "msg_fail",
                "usage": {
                    "input_tokens": 1,
                    "cache_creation_input_tokens": 429,
                    "cache_read_input_tokens": 0,
                    "output_tokens": 10,
                },
                "content": [{"type": "text", "text": "stopped"}],
            },
        }
        failed_result = result(
            is_error=True,
            subtype="error_during_execution",
            result="ordinary backend crash",
            usage={
                "input_tokens": 1,
                "cache_creation_input_tokens": 429,
                "cache_read_input_tokens": 0,
                "output_tokens": 10,
            },
        )
        failed_rows, _ = translate([init(), failed_msg, failed_result], exit_code=1)
        self.assertNotEqual("PAUSED_RATE_LIMIT", support.failure_status(self.write(failed_rows)))


if __name__ == "__main__":
    unittest.main()
