"""Regression tests for #4621: uncertain verification exits, safe pre-dispatch retries,
bad accounting alongside valid results, and missing final output across adapter, recovery,
and public CLI/MCP status views."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_agent_step as agent_step
import autocode_chat_view as chat_view
import autocode_command_supervision as commands
import autocode_cost as cost
import autocode_cost_coverage as cost_coverage
import autocode_mcp as mcp
import autocode_network_retry as network_retry
import autocode_provider_auth as provider_auth
import autocode_provider_error_lines as error_lines
import autocode_provider_exit as provider_exit
import autocode_provider_recovery as provider_recovery
import autocode_resolver_human as resolver_human
import autocode_resolver_runtime as resolver_runtime
import autocode_role_launch as role_launch
import autocode_run_records as run_records
import autocode_run_view as run_view
import autocode_status_command as status_command
import autocode_stop_explanations as stop_explanations
import autocode_support as support
import autocode_usage as usage
import autocode_util as util
from providers import command as command_provider

CANARY = "CANARY_SECRET_BEARER_999"


def _git_repo(root: Path) -> Path:
    workspace = root / "repo"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=workspace, check=True)
    (workspace / "app.py").write_text("def ok():\n    return True\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=workspace, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=workspace, check=True)
    return workspace


def _write_events(path: Path, lines: list[dict | str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = [line if isinstance(line, str) else json.dumps(line) for line in lines]
    path.write_text("\n".join(encoded) + ("\n" if encoded else ""), encoding="utf-8")
    return path


def _prior_completed_stage(run_dir: Path, *, stage="builder", role="builder", model="claude-sonnet-5-5"):
    events = _write_events(
        run_dir / "iterations" / "001" / f"{stage}-01.jsonl",
        [
            {"type": "thread.started", "thread_id": "thr_prior"},
            {"type": "turn.started"},
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 2000,
                    "cached_input_tokens": 500,
                    "output_tokens": 400,
                    "reasoning_output_tokens": 0,
                },
                "cost_usd": 0.42,
            },
        ],
    )
    return {
        "stage": stage,
        "role": role,
        "iteration": 1,
        "engine": "opencode",
        "output_mode": "codex_events",
        "model": model,
        "launch_route": {"engine": "opencode", "model": model, "provider": "claude"},
        "events": str(events),
        "output": str(events.with_suffix(".json")),
        "started_at": "2026-12-15T10:00:00+00:00",
        "finished_at": "2026-12-15T10:01:00+00:00",
        "duration_seconds": 60.0,
        "exit_code": 0,
        "accounted": True,
        "metrics": support.event_metrics(events),
    }


def _supervision_receipt(workspace: Path, run_dir: Path, name: str, *, exit_code: int) -> dict:
    result = commands.run(
        f'{sys.executable} -c "raise SystemExit({exit_code})"',
        workspace,
        run_dir / "owned" / f"{name}.log",
        timeout=10,
        env=None,
    )
    return result["supervision"]


class _RetryRuntime:
    """Minimal runtime stub for exercising autocode_network_retry.recover."""

    support = support
    autocode_status = SimpleNamespace(role_name=lambda stage, _state: stage)

    def __init__(self):
        self.archived = []
        self.recoveries = 0

    def assert_stage_stopped(self, record):
        return None

    def timeout_recovery_guard(self, state):
        return None

    def account_stage(self, state, record):
        record["accounted"] = True

    def write_json(self, path, data):
        Path(path).write_text(json.dumps(data), encoding="utf-8")

    def attempt_id(self, record):
        return f"{record['iteration']:03d}/{Path(record['output']).stem}"

    def archive_rejected_stage(self, state, run_dir, record, reason):
        record["rejected"] = True
        record["rejection_reason"] = reason
        state.setdefault("stages", []).append(copy.deepcopy(record))
        state.pop("active_stage", None)
        self.archived.append((copy.deepcopy(record), reason))
        return []

    def count_automatic_recovery(self, state):
        self.recoveries += 1
        state["automatic_recoveries_since_resume"] = state.get("automatic_recoveries_since_resume", 0) + 1

    def now(self):
        return "2026-12-15T10:05:00+00:00"


class PreDispatchAndTracingTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="uncertain-pre-"))
        self.root = Path(scratch).resolve()
        self.workspace = _git_repo(self.root)
        self.run_dir = self.workspace / ".autocode" / "runs" / "r1"
        (self.run_dir / "iterations" / "001").mkdir(parents=True)

    def _prepare_active(
        self, stage: str, role: str, lines: list[dict | str], *, exit_code: int = 1, duration: float = 0.5
    ):
        base = self.run_dir / "iterations" / "001" / f"{stage}-01"
        events = _write_events(base.with_suffix(".jsonl"), lines)
        before = support.snapshot(self.workspace)
        before_ref = base.with_suffix(".before.json")
        before_ref.write_text(json.dumps(before), encoding="utf-8")
        record = {
            "stage": stage,
            "role": role,
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "model": "gpt-6.2-sol",
            "launch_route": {"engine": "opencode", "model": "gpt-6.2-sol", "provider": "codex"},
            "events": str(events),
            "output": str(base.with_suffix(".json")),
            "before_ref": str(before_ref),
            "started_at": "2026-12-15T10:00:00+00:00",
            "finished_at": "2026-12-15T10:00:01+00:00",
            "duration_seconds": duration,
            "exit_code": exit_code,
            "timed_out": False,
            "activity": {"active_tool_count": 0, "completed_tool_count": 0},
            "supervision": _supervision_receipt(self.workspace, self.run_dir, base.name, exit_code=exit_code),
            "metrics": support.event_metrics(events),
            "withheld_env": [],
            "accounted": True,
        }
        state = {
            "task": "Fix verification bug",
            "task_id": None,
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "status": "RUNNING",
            "next_stage": stage,
            "iteration": 1,
            "settings": {"limits": {"max_cost_usd": 0}},
            "user_events": [],
            "stages": [_prior_completed_stage(self.run_dir)],
            "history": [],
            "failure_history": {},
            "sessions": {},
            "active_stage": record,
        }
        network_retry.bind_attempt(state, record, before, self.workspace)
        return state, record, events, base.with_suffix(".json")

    def test_codex_rust_tracing_error_lines_are_recognized_without_matching_warn_or_tool_output(self):
        tracing_429 = (
            "2026-12-15T10:02:01.621678Z ERROR codex_core::codex: "
            "exceeded retry limit, last status: 429 Too Many Requests"
        )
        tracing_warn = "2026-12-15T10:02:00.100000Z WARN codex_core::codex: 429 inside warning ignored"
        log = _write_events(self.run_dir / "rust-trace.jsonl", [tracing_warn, tracing_429])
        self.assertEqual([tracing_429], error_lines.trailing(log))
        self.assertEqual("PAUSED_RATE_LIMIT", support.failure_status(log))

        # A WARN line alone at EOF is not a provider error line.
        warn_only = _write_events(self.run_dir / "rust-warn.jsonl", [tracing_warn])
        self.assertEqual([], error_lines.trailing(warn_only))
        self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", support.failure_status(warn_only))

    def test_pre_dispatch_retryable_transport_exit_is_distinguished_and_safely_retried_once(self):
        state, record, events, output = self._prepare_active(
            "tester",
            "tester",
            [
                {
                    "type": "error",
                    "message": f"error sending request for url (https://api.example.invalid): connection refused (ECONNREFUSED) {CANARY}",
                }
            ],
        )
        with self.assertRaises(support.Paused) as caught:
            role_launch.raise_for_exit(
                state,
                record,
                role="tester",
                events=events,
                output=output,
                exit_code=1,
                cleanup_error=None,
                interrupted=False,
                timed_out=False,
                engine="opencode",
                configured_tool=False,
                adapter=None,
                supports_sessions=False,
                session=None,
                report_only=False,
                route_role="tester",
            )
        self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", caught.exception.status)
        self.assertNotIn(CANARY, str(caught.exception))
        exit_info = record.get("provider_exit") or {}
        self.assertEqual("before_dispatch", exit_info.get("phase"))
        self.assertFalse(exit_info.get("dispatch_uncertain"))
        self.assertEqual("ECONNREFUSED", exit_info.get("safe_pre_dispatch_retry"))

        runtime = _RetryRuntime()
        recovered = network_retry.recover(runtime, state, self.run_dir, self.workspace, caught.exception)
        self.assertTrue(recovered, "proven pre-dispatch transport refusal should auto-retry once")
        self.assertEqual(1, len(runtime.archived))
        archived, _ = runtime.archived[0]
        self.assertEqual("ECONNREFUSED", archived["network_retry_chain"]["cause"])
        self.assertEqual(1, archived["network_retry_chain"]["retry_number"])

        # A second consecutive pre-dispatch failure does NOT renew automatically.
        state2, record2, events2, output2 = self._prepare_active(
            "tester",
            "tester",
            [{"type": "error", "message": "connection refused (ECONNREFUSED)"}],
        )
        state2["stages"].append(archived)
        record2.pop("network_retry_chain", None)
        network_retry.bind_attempt(state2, record2, support.snapshot(self.workspace), self.workspace)
        recovered_again = network_retry.recover(
            runtime, state2, self.run_dir, self.workspace, support.Paused("PAUSED_PROVIDER_UNCERTAIN", "exited 1")
        )
        self.assertFalse(recovered_again, "a consumed pre-dispatch retry chain must not renew")

    def test_non_retryable_pre_dispatch_exit_is_explained_as_before_dispatch_with_no_retry_or_payload_leak(self):
        state, record, events, output = self._prepare_active(
            "tester",
            "tester",
            [
                {
                    "type": "turn.failed",
                    "error": {
                        "code": "provider_start_failed",
                        "message": f"Error: --unknown-flag rejected ({CANARY})",
                    },
                }
            ],
        )
        with self.assertRaises(support.Paused) as caught:
            role_launch.raise_for_exit(
                state,
                record,
                role="tester",
                events=events,
                output=output,
                exit_code=1,
                cleanup_error=None,
                interrupted=False,
                timed_out=False,
                engine="opencode",
                configured_tool=False,
                adapter=None,
                supports_sessions=False,
                session=None,
                report_only=False,
                route_role="tester",
            )
        exit_info = record.get("provider_exit") or {}
        self.assertEqual("before_dispatch", exit_info.get("phase"))
        self.assertIsNone(exit_info.get("safe_pre_dispatch_retry"))

        runtime = _RetryRuntime()
        with (
            patch.object(network_retry.processes, "live_processes", return_value=[]),
            patch.object(network_retry.receipts, "completed", return_value=True),
        ):
            self.assertFalse(network_retry.recover(runtime, state, self.run_dir, self.workspace, caught.exception))

        self._record_exhaustion(state, caught.exception)
        view = run_view.view(state, run_dir=self.run_dir, workspace=self.workspace)
        self.assertIn("before dispatching", view["stop_reason"])
        self.assertIn("before dispatching", view["recovery"]["what_happened"])
        self.assertIn("before dispatching", view["explanation"]["explanation"])
        self.assertNotIn("--", view["stop_reason"])
        self.assertNotIn(CANARY, json.dumps(view))

    def _record_exhaustion(self, state, error):
        runner = SimpleNamespace(recovery_count=lambda _s: 0, MAX_AUTOMATIC_RECOVERIES=3)
        with (
            patch.object(
                resolver_human, "pending_interruptions", return_value={"pending": [], "pause_requested": False}
            ),
            patch.object(util, "runner_identity", return_value={"path": str(self.workspace), "commit": "fixture"}),
        ):
            resolver_runtime.record_operational_exhaustion(runner, state, self.run_dir, error)


class PostDispatchUncertainExitTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="uncertain-post-"))
        self.root = Path(scratch).resolve()
        self.workspace = _git_repo(self.root)
        self.run_dir = self.workspace / ".autocode" / "runs" / "r2"
        (self.run_dir / "iterations" / "002").mkdir(parents=True)

    def _post_dispatch_state(self, *, stage="tester", role="tester", events_lines=None, duration=139.0):
        base = self.run_dir / "iterations" / "002" / f"{stage}-01"
        if events_lines is None:
            events_lines = [
                {"type": "thread.started", "thread_id": "thr_sol_1"},
                {"type": "turn.started"},
                *[
                    {
                        "type": "item.completed",
                        "item": {
                            "id": f"cmd_{i}",
                            "type": "command_execution",
                            "command": f"pytest -k check_{i}",
                            "exit_code": 0,
                            "aggregated_output": f"1 passed ({CANARY})",
                        },
                    }
                    for i in range(1, 5)
                ],
                f"2026-12-15T10:02:19.123456Z ERROR codex_api::responses: stream dropped ({CANARY})",
                '{"type":"turn.completed","usage":{"input_tokens":',  # truncated event line
            ]
        events = _write_events(base.with_suffix(".jsonl"), events_lines)
        before = support.snapshot(self.workspace)
        before_ref = base.with_suffix(".before.json")
        before_ref.write_text(json.dumps(before), encoding="utf-8")
        record = {
            "stage": stage,
            "role": role,
            "iteration": 2,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "model": "gpt-6.2-sol",
            "launch_route": {"engine": "opencode", "model": "gpt-6.2-sol", "provider": "codex"},
            "events": str(events),
            "output": str(base.with_suffix(".json")),
            "before_ref": str(before_ref),
            "started_at": "2026-12-15T10:00:00+00:00",
            "finished_at": "2026-12-15T10:02:19+00:00",
            "duration_seconds": duration,
            "exit_code": 1,
            "timed_out": False,
            "activity": {"active_tool_count": 0, "completed_tool_count": 4},
            "supervision": _supervision_receipt(self.workspace, self.run_dir, base.name, exit_code=1),
            "metrics": support.event_metrics(events),
            "withheld_env": [],
            "accounted": True,
        }
        prior = _prior_completed_stage(self.run_dir)
        state = {
            "task": "Fix tenacity cause cycle",
            "task_id": None,
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "status": "RUNNING",
            "next_stage": stage,
            "iteration": 2,
            "settings": {"limits": {"max_cost_usd": 0}},
            "user_events": [],
            "stages": [prior],
            "history": [],
            "failure_history": {},
            "sessions": {},
            "active_stage": record,
        }
        network_retry.bind_attempt(state, record, before, self.workspace)
        return state, record, events, base.with_suffix(".json")

    def test_post_dispatch_uncertain_exit_preserves_attempt_blocks_retry_keeps_unknown_usage_and_explains(self):
        for stage, role, label in (
            ("tester", "tester", "Tester"),
            ("review_completion", "completion", "Completion Reviewer"),
        ):
            with self.subTest(stage=stage):
                state, record, events, output = self._post_dispatch_state(stage=stage, role=role)
                with self.assertRaises(support.Paused) as caught:
                    role_launch.raise_for_exit(
                        state,
                        record,
                        role=role,
                        events=events,
                        output=output,
                        exit_code=1,
                        cleanup_error=None,
                        interrupted=False,
                        timed_out=False,
                        engine="opencode",
                        configured_tool=False,
                        adapter=None,
                        supports_sessions=False,
                        session=None,
                        report_only=False,
                        route_role=role,
                    )
                self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", caught.exception.status)
                self.assertNotIn(CANARY, str(caught.exception))

                # 1. Reliable sanitized exit evidence saved on the attempt.
                exit_info = record.get("provider_exit") or {}
                self.assertEqual("after_dispatch", exit_info.get("phase"))
                self.assertTrue(exit_info.get("dispatch_uncertain"))
                self.assertIsNone(exit_info.get("safe_pre_dispatch_retry"))
                self.assertFalse(exit_info.get("timed_out"))
                self.assertEqual(1, exit_info.get("exit_code"))
                self.assertEqual("unknown", exit_info.get("usage_state"))
                self.assertEqual(4, exit_info.get("tools_completed"))

                # 2. Automatic retry is strictly blocked; original attempt preserved untouched.
                runtime = _RetryRuntime()
                with (
                    patch.object(network_retry.processes, "live_processes", return_value=[]),
                    patch.object(network_retry.receipts, "completed", return_value=True),
                ):
                    self.assertFalse(
                        network_retry.recover(runtime, state, self.run_dir, self.workspace, caught.exception)
                    )
                    self.assertFalse(
                        provider_recovery.recover_startup(
                            runtime, state, self.run_dir, self.workspace, caught.exception
                        )
                    )
                self.assertEqual([], runtime.archived)
                self.assertIs(record, state["active_stage"])

                # 3. Direct pause explanation (before operational exhaustion) stays accurate and consistent.
                direct_state = copy.deepcopy(state)
                direct_state["status"] = "PAUSED_PROVIDER_UNCERTAIN"
                direct_state["stop_reason"] = str(caught.exception)
                direct_view = run_view.view(direct_state, run_dir=self.run_dir, workspace=self.workspace)
                self.assertIn("after dispatching", direct_view["recovery"]["what_happened"])
                self.assertIn("--abandon-stage", direct_view["explanation"]["what_the_command_does"])
                self.assertNotIn("Check Connections", direct_view["chat"]["notice"] or "")
                self.assertNotIn(CANARY, json.dumps(direct_view))

                # 4. Operational exhaustion public view: actionable explanation, retained usage, explicit unknown usage, zero leak.
                runner = SimpleNamespace(recovery_count=lambda _s: 0, MAX_AUTOMATIC_RECOVERIES=3)
                with (
                    patch.object(
                        resolver_human, "pending_interruptions", return_value={"pending": [], "pause_requested": False}
                    ),
                    patch.object(
                        util, "runner_identity", return_value={"path": str(self.workspace), "commit": "fixture"}
                    ),
                ):
                    resolver_runtime.record_operational_exhaustion(runner, state, self.run_dir, caught.exception)

                view = run_view.view(state, run_dir=self.run_dir, workspace=self.workspace)
                self.assertEqual("PAUSED_PROVIDER_UNCERTAIN", view["status"])
                self.assertFalse(view["done"])
                self.assertIn(f"The {label} step stopped", view["stop_reason"])
                self.assertIn("after dispatching", view["stop_reason"])
                self.assertIn("exit code 1", view["stop_reason"])
                self.assertIn("no recorded timeout", view["stop_reason"])
                self.assertIn("dispatch or billing remains uncertain", view["stop_reason"])
                self.assertIn("unknown (not zero)", view["stop_reason"])
                self.assertIn("earlier attempt(s) is retained", view["stop_reason"])
                self.assertNotIn("--", view["stop_reason"])
                self.assertEqual(view["stop_reason"], view["recovery"]["what_happened"])
                self.assertEqual(view["stop_reason"], view["explanation"]["what_happened"])
                self.assertEqual(view["stop_reason"], view["chat"]["notice"])

                # 5. Accounting preserves original attempt + earlier spend, keeps stopped attempt usage explicitly None.
                model_attempts = [row for row in view["usage"]["accounting"]["attempts"] if not row["runner_owned"]]
                self.assertEqual(2, len(model_attempts))
                stopped_row = model_attempts[-1]
                self.assertEqual(stage, stopped_row["stage"])
                self.assertIsNone(stopped_row["tokens"]["input_tokens"])
                self.assertIsNone(stopped_row["tokens"]["output_tokens"])
                self.assertFalse(view["usage"]["accounting"]["complete"])
                self.assertFalse(view["cost"]["complete"])
                self.assertAlmostEqual(0.42, view["usage"]["cost_usd"]["reported"])

                # 6. Zero private payload leaks in public view or MCP status.
                self.assertNotIn(CANARY, json.dumps(view))

    def test_silent_exit_with_no_events_blocks_automatic_retry_as_uncertain(self):
        state, record, events, output = self._post_dispatch_state(stage="tester", role="tester", events_lines=[])
        record["activity"] = {"active_tool_count": 0, "completed_tool_count": 0}
        with self.assertRaises(support.Paused) as caught:
            role_launch.raise_for_exit(
                state,
                record,
                role="tester",
                events=events,
                output=output,
                exit_code=1,
                cleanup_error=None,
                interrupted=False,
                timed_out=False,
                engine="opencode",
                configured_tool=False,
                adapter=None,
                supports_sessions=False,
                session=None,
                report_only=False,
                route_role="tester",
            )
        exit_info = record.get("provider_exit") or {}
        self.assertEqual("no_events", exit_info.get("phase"))
        self.assertTrue(exit_info.get("dispatch_uncertain"))
        self.assertIsNone(exit_info.get("safe_pre_dispatch_retry"))

        runtime = _RetryRuntime()
        with (
            patch.object(network_retry.processes, "live_processes", return_value=[]),
            patch.object(network_retry.receipts, "completed", return_value=True),
        ):
            self.assertFalse(network_retry.recover(runtime, state, self.run_dir, self.workspace, caught.exception))

        runner = SimpleNamespace(recovery_count=lambda _s: 0, MAX_AUTOMATIC_RECOVERIES=3)
        with (
            patch.object(
                resolver_human, "pending_interruptions", return_value={"pending": [], "pause_requested": False}
            ),
            patch.object(util, "runner_identity", return_value={"path": str(self.workspace), "commit": "fixture"}),
        ):
            resolver_runtime.record_operational_exhaustion(runner, state, self.run_dir, caught.exception)
        view = run_view.view(state, run_dir=self.run_dir, workspace=self.workspace)
        self.assertIn("without recording any events", view["stop_reason"])
        self.assertNotIn("before dispatching", view["stop_reason"])
        self.assertIn("dispatch or billing remains uncertain", view["stop_reason"])


class AccountingAndValidResultTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="uncertain-acct-"))
        self.root = Path(scratch).resolve()

    def test_malformed_usage_event_does_not_crash_or_erase_valid_result_and_keeps_unknown_explicit(self):
        base = self.root / "tester-01"
        report_path = base.with_suffix(".json")
        report_path.write_text(json.dumps({"verdict": "PASS", "summary": "All checks passed"}), encoding="utf-8")
        events = _write_events(
            base.with_suffix(".jsonl"),
            [
                {"type": "thread.started", "thread_id": "thr_ok"},
                {"type": "turn.started"},
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 1200,
                        "cached_input_tokens": None,
                        "output_tokens": 300,
                        "reasoning_output_tokens": "not-an-int",
                    },
                },
            ],
        )
        # Must NOT raise TypeError (on base 05c4c88d56 this crashes with unsupported operand type(s) for +).
        metrics = support.event_metrics(events)
        self.assertEqual(1200, metrics["provider_tokens"]["input_tokens"])
        self.assertEqual(300, metrics["provider_tokens"]["output_tokens"])
        self.assertIsNone(metrics["provider_tokens"]["cached_input_tokens"])
        self.assertIsNone(metrics["provider_tokens"]["reasoning_output_tokens"])
        self.assertTrue(metrics["provider_tokens_partial"])

        # Valid report is preserved and readable.
        provider = command_provider.load("codex")
        loaded = provider.final_report(events)
        self.assertEqual({"verdict": "PASS", "summary": "All checks passed"}, loaded)

    def test_truncated_event_line_alongside_valid_result_keeps_result_and_marks_accounting_and_cost_incomplete(self):
        base = self.root / "tester-02"
        report_path = base.with_suffix(".json")
        report_path.write_text(json.dumps({"verdict": "PASS", "summary": "Verified"}), encoding="utf-8")
        events = _write_events(
            base.with_suffix(".jsonl"),
            [
                {"type": "thread.started", "thread_id": "thr_trunc"},
                {"type": "turn.started"},
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 5000,
                        "cached_input_tokens": 1000,
                        "output_tokens": 500,
                        "reasoning_output_tokens": 100,
                    },
                },
                '{"type":"turn.completed","usage":{"input_tokens":',
            ],
        )
        metrics = support.event_metrics(events)
        provider = command_provider.load("codex")
        self.assertEqual("PASS", provider.final_report(events)["verdict"])

        record = {
            "stage": "tester",
            "role": "tester",
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "model": "gpt-6.1-sol",
            "events": str(events),
            "output": str(report_path),
            "started_at": "2026-12-15T10:00:00+00:00",
            "finished_at": "2026-12-15T10:01:00+00:00",
            "duration_seconds": 60.0,
            "exit_code": 0,
            "metrics": metrics,
        }
        state = {"status": "TASK_COMPLETE", "stages": [record]}
        summary = usage.summary(state)
        acct = summary["accounting"]
        cost_view = cost.view(state, accounting=acct)

        # Accounting and cost MUST both explicitly reflect incomplete stream coverage while preserving known tokens.
        self.assertEqual(5000, acct["attempts"][0]["tokens"]["input_tokens"])
        self.assertGreater(cost_view["estimated_usd"], 0)
        self.assertIn("unparsed or truncated event line", acct["attempts"][0]["issues"])
        self.assertNotIn(cost_coverage.NO_FINISH_ISSUE, acct["attempts"][0]["issues"])
        self.assertFalse(acct["complete"])
        self.assertFalse(cost_view["complete"])
        self.assertFalse(cost_coverage.summarise([{"accounting": acct}])["by_run"][0]["complete"])

    def test_clean_codex_toml_report_file_stage_is_not_falsely_stamped_no_native_finish(self):
        base = self.root / "tester-clean"
        report_path = base.with_suffix(".json")
        report_path.write_text(json.dumps({"verdict": "PASS"}), encoding="utf-8")
        events = _write_events(
            base.with_suffix(".jsonl"),
            [
                {"type": "thread.started", "thread_id": "thr_clean"},
                {"type": "turn.started"},
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 4000,
                        "cached_input_tokens": 1000,
                        "output_tokens": 400,
                        "reasoning_output_tokens": 50,
                    },
                },
            ],
        )
        record = {
            "stage": "tester",
            "role": "tester",
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "model": "gpt-6.1-sol",
            "events": str(events),
            "output": str(report_path),
            "started_at": "2026-12-15T10:00:00+00:00",
            "finished_at": "2026-12-15T10:01:00+00:00",
            "duration_seconds": 60.0,
            "exit_code": 0,
            "metrics": support.event_metrics(events),
        }
        state = {"status": "TASK_COMPLETE", "stages": [record]}
        summary = usage.summary(state)
        acct = summary["accounting"]
        attempt = acct["attempts"][0]
        cost_view = cost.view(state, accounting=acct)
        self.assertEqual([], attempt["issues"])
        self.assertEqual("complete", cost_coverage.completion_event(attempt))
        self.assertFalse(attempt["unobserved_usage_possible"])
        self.assertGreater(cost_view["estimated_usd"], 0)
        self.assertTrue(cost_view["complete"])
        self.assertTrue(cost_coverage.summarise([{"accounting": acct}])["by_run"][0]["complete"])


class MissingFinalOutputAndZeroSpawnStatusTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="uncertain-missing-"))
        self.root = Path(scratch).resolve()
        self.workspace = _git_repo(self.root)
        self.run_dir = self.workspace / ".autocode" / "runs" / "r3"
        (self.run_dir / "iterations" / "001").mkdir(parents=True)

    def test_missing_report_file_and_report_file_turn_failed_never_become_approval(self):
        # Case A: report_file exits 0 with NO report file.
        base_a = self.run_dir / "iterations" / "001" / "completion-01"
        events_a = _write_events(
            base_a.with_suffix(".jsonl"),
            [
                {"type": "thread.started", "thread_id": "thr_m1"},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "partial answer"}},
            ],
        )
        rec_a = {
            "stage": "completion_review",
            "role": "completion",
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "events": str(events_a),
            "output": str(base_a.with_suffix(".json")),
            "exit_code": 0,
            "timed_out": False,
            "withheld_env": [],
        }
        state_a = {"status": "RUNNING", "next_stage": "completion_review", "sessions": {}, "active_stage": rec_a}
        with self.assertRaises(support.Paused) as caught_a:
            role_launch.raise_for_exit(
                state_a,
                rec_a,
                role="completion",
                events=events_a,
                output=base_a.with_suffix(".json"),
                exit_code=0,
                cleanup_error=None,
                interrupted=False,
                timed_out=False,
                engine="opencode",
                configured_tool=False,
                adapter=None,
                supports_sessions=False,
                session=None,
                report_only=False,
                route_role="completion",
            )
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", caught_a.exception.status)
        self.assertEqual("missing_final_output", (rec_a.get("provider_exit") or {}).get("phase"))

        # Case B: report_file exits 0 with a leftover approval JSON at output, BUT events recorded turn.failed without turn.completed.
        base_b = self.run_dir / "iterations" / "001" / "completion-02"
        output_b = base_b.with_suffix(".json")
        output_b.write_text(json.dumps({"verdict": "COMPLETE", "summary": "premature"}), encoding="utf-8")
        events_b = _write_events(
            base_b.with_suffix(".jsonl"),
            [
                {"type": "thread.started", "thread_id": "thr_m2"},
                {"type": "turn.started"},
                {"type": "turn.failed", "error": {"message": f"partial turn interrupted ({CANARY})"}},
            ],
        )
        rec_b = {
            "stage": "completion_review",
            "role": "completion",
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "events": str(events_b),
            "output": str(output_b),
            "exit_code": 0,
            "timed_out": False,
            "withheld_env": [],
        }
        state_b = {"status": "RUNNING", "next_stage": "completion_review", "sessions": {}, "active_stage": rec_b}
        self.assertFalse(
            run_records.stage_completed(state_b, rec_b),
            "a report_file attempt whose events ended with turn.failed without turn.completed must not count as completed",
        )
        with self.assertRaises(support.Paused) as caught_b:
            role_launch.raise_for_exit(
                state_b,
                rec_b,
                role="completion",
                events=events_b,
                output=output_b,
                exit_code=0,
                cleanup_error=None,
                interrupted=False,
                timed_out=False,
                engine="opencode",
                configured_tool=False,
                adapter=None,
                supports_sessions=False,
                session=None,
                report_only=False,
                route_role="completion",
            )
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", caught_b.exception.status)
        self.assertEqual("missing_final_output", (rec_b.get("provider_exit") or {}).get("phase"))
        self.assertNotIn(CANARY, str(caught_b.exception))

    def test_repeated_status_reads_via_view_agent_step_and_mcp_launch_zero_model_calls(self):
        base = self.run_dir / "iterations" / "001" / "completion-01"
        events = _write_events(
            base.with_suffix(".jsonl"),
            [
                {"type": "thread.started", "thread_id": "thr_zero"},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"id": "c1", "type": "agent_message", "text": f"partial {CANARY}"}},
            ],
        )
        record = {
            "stage": "completion_review",
            "role": "completion",
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "model": "gpt-6.2-sol",
            "events": str(events),
            "output": str(base.with_suffix(".json")),
            "started_at": "2026-12-15T10:00:00+00:00",
            "finished_at": "2026-12-15T10:01:30+00:00",
            "duration_seconds": 90.0,
            "exit_code": 0,
            "timed_out": False,
            "metrics": support.event_metrics(events),
            "withheld_env": [],
            "accounted": True,
        }
        state = {
            "version": 3,
            "task": "Verify zero-spawn status reads",
            "task_id": None,
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "status": "RUNNING",
            "next_stage": "completion_review",
            "iteration": 1,
            "settings": {"limits": {"max_cost_usd": 0}},
            "user_events": [],
            "stages": [_prior_completed_stage(self.run_dir)],
            "history": [],
            "failure_history": {},
            "sessions": {},
            "active_stage": record,
        }
        with self.assertRaises(support.Paused) as caught:
            role_launch.raise_for_exit(
                state,
                record,
                role="completion",
                events=events,
                output=base.with_suffix(".json"),
                exit_code=0,
                cleanup_error=None,
                interrupted=False,
                timed_out=False,
                engine="opencode",
                configured_tool=False,
                adapter=None,
                supports_sessions=False,
                session=None,
                report_only=False,
                route_role="completion",
            )
        state["status"] = caught.exception.status
        state["stop_reason"] = str(caught.exception)
        (self.run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

        before_state = copy.deepcopy(state)
        before_disk = (self.run_dir / "state.json").read_text(encoding="utf-8")

        with patch.object(subprocess, "Popen", side_effect=AssertionError("status reads must not launch any process")):
            # Repeated run_view.view reads.
            view1 = run_view.view(state, run_dir=self.run_dir, workspace=self.workspace)
            view2 = run_view.view(state, run_dir=self.run_dir, workspace=self.workspace)
            self.assertEqual(view1, view2)
            self.assertEqual(before_state, state)
            self.assertFalse(view1["done"])
            self.assertIn("partial output is not accepted as approval", view1["explanation"]["explanation"])
            self.assertNotIn(CANARY, json.dumps(view1))

            # Repeated AgentStep.status + MCP autocode_status reads.
            step = agent_step.AgentStep(self.workspace, (), caller="mcp")
            server = mcp.Server(step, "test")

            def _read_saved_view():
                saved = json.loads((self.run_dir / "state.json").read_text(encoding="utf-8"))
                return run_view.view(saved, run_dir=self.run_dir, workspace=self.workspace)

            fake_run = SimpleNamespace(run_dir=self.run_dir, status=_read_saved_view)
            with patch.object(step, "_task_run", return_value=fake_run):
                status1 = step.status(str(self.run_dir), full=True)
                status2 = step.status(str(self.run_dir), full=True)
                self.assertEqual(status1, status2)
                self.assertIn("partial output is not accepted as approval", status1["explanation"])
                self.assertNotIn(CANARY, json.dumps(status1))

                out = io.StringIO()
                reqs = [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": idx,
                            "method": "tools/call",
                            "params": {"name": "autocode_status", "arguments": {"run_dir": str(self.run_dir)}},
                        }
                    )
                    for idx in (1, 2)
                ]
                mcp.serve(server, reqs, out)
                responses = [json.loads(line) for line in out.getvalue().splitlines()]
                self.assertEqual(2, len(responses))
                for resp in responses:
                    self.assertFalse(resp["result"]["isError"])
                    payload = json.loads(resp["result"]["content"][0]["text"])
                    self.assertEqual("PAUSED_UNCERTAIN_STAGE", payload["status"])
                    self.assertIn("partial output is not accepted as approval", payload["explanation"])
                    self.assertNotIn(CANARY, resp["result"]["content"][0]["text"])

        self.assertEqual(before_disk, (self.run_dir / "state.json").read_text(encoding="utf-8"))


class AuditRegressionTests(unittest.TestCase):
    """Regression probes covering multi-turn lifecycle, strict pre-dispatch isolation,
    canary containment, malformed tool_use, reported-cost truncation, and view parity."""

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="uncertain-audit-"))
        self.root = Path(scratch).resolve()
        self.workspace = _git_repo(self.root)
        self.run_dir = self.workspace / ".autocode" / "runs" / "r4"
        (self.run_dir / "iterations" / "001").mkdir(parents=True)

    def _call_raise_for_exit(self, state, record, events, output, *, exit_code=0, supports_sessions=False):
        role_launch.raise_for_exit(
            state,
            record,
            role=record["role"],
            events=events,
            output=output,
            exit_code=exit_code,
            cleanup_error=None,
            interrupted=False,
            timed_out=False,
            engine="opencode",
            configured_tool=False,
            adapter=None,
            supports_sessions=supports_sessions,
            session=None,
            report_only=False,
            route_role=record["role"],
        )

    def test_multi_turn_failed_after_completed_and_dropped_final_event_are_rejected_for_both_modes(self):
        cases = (
            (
                "multi_turn_failed_after_completed",
                [
                    {"type": "thread.started", "thread_id": "thr_multi"},
                    {"type": "turn.started"},
                    {"type": "turn.completed"},
                    {"type": "turn.started"},
                    {"type": "turn.failed", "error": {"message": "second turn failed"}},
                ],
                "turn_failed",
            ),
            (
                "dropped_final_event_on_open_turn",
                [
                    {"type": "thread.started", "thread_id": "thr_drop"},
                    {"type": "turn.started"},
                    {"type": "item.completed", "item": {"id": "c1", "type": "agent_message", "text": "draft"}},
                    '{"type":"turn.completed","usage":',
                ],
                "missing_turn_completed",
            ),
        )
        for name, lines, expected_signal in cases:
            for supports_sessions in (False, True):
                with self.subTest(case=name, supports_sessions=supports_sessions):
                    base = self.run_dir / "iterations" / "001" / f"{name}-{int(supports_sessions)}"
                    output = base.with_suffix(".json")
                    output.write_text(json.dumps({"verdict": "COMPLETE"}), encoding="utf-8")
                    events = _write_events(base.with_suffix(".jsonl"), lines)
                    record = {
                        "stage": "review_completion",
                        "role": "completion",
                        "iteration": 1,
                        "engine": "opencode",
                        "output_mode": "codex_events" if supports_sessions else "report_file",
                        "supports_sessions": supports_sessions,
                        "events": str(events),
                        "output": str(output),
                        "exit_code": 0,
                        "timed_out": False,
                        "withheld_env": [],
                    }
                    state = {
                        "status": "RUNNING",
                        "next_stage": "review_completion",
                        "sessions": {},
                        "active_stage": record,
                    }
                    self.assertFalse(run_records.stage_completed(state, record))
                    with self.assertRaises(support.Paused) as caught:
                        self._call_raise_for_exit(
                            state, record, events, output, exit_code=0, supports_sessions=supports_sessions
                        )
                    self.assertEqual("PAUSED_UNCERTAIN_STAGE", caught.exception.status)
                    self.assertEqual("missing_final_output", (record.get("provider_exit") or {}).get("phase"))
                    self.assertEqual(expected_signal, (record.get("provider_exit") or {}).get("signal"))

        # Compatibility: a custom report_file tool that emits zero turn lifecycle events still completes normally.
        base_custom = self.run_dir / "iterations" / "001" / "custom-report-only"
        output_custom = base_custom.with_suffix(".json")
        output_custom.write_text(json.dumps({"verdict": "COMPLETE"}), encoding="utf-8")
        events_custom = _write_events(base_custom.with_suffix(".jsonl"), ["custom tool finished writing report"])
        rec_custom = {
            "stage": "review_completion",
            "role": "completion",
            "iteration": 1,
            "engine": "opencode",
            "output_mode": "report_file",
            "supports_sessions": False,
            "events": str(events_custom),
            "output": str(output_custom),
            "exit_code": 0,
            "timed_out": False,
            "withheld_env": [],
        }
        state_custom = {
            "status": "RUNNING",
            "next_stage": "review_completion",
            "sessions": {},
            "active_stage": rec_custom,
        }
        self.assertTrue(run_records.stage_completed(state_custom, rec_custom))
        self._call_raise_for_exit(
            state_custom, rec_custom, events_custom, output_custom, exit_code=0, supports_sessions=False
        )

    def test_ambiguous_translator_metadata_http_5xx_truncated_and_unknown_events_never_classify_pre_dispatch(self):
        post_dispatch_cases = (
            (
                "claude_session_id",
                [
                    {
                        "type": "turn.failed",
                        "error": {"message": "connection reset (ECONNRESET)"},
                        "claude": {"session_id": "ses_1", "exit_code": 1},
                    }
                ],
            ),
            (
                "agy_status",
                [
                    {
                        "type": "turn.failed",
                        "error": {"message": "connection reset (ECONNRESET)"},
                        "agy": {"status": "ERROR", "exit_code": 1},
                    }
                ],
            ),
            (
                "first_request_usage",
                [
                    {
                        "type": "turn.failed",
                        "error": {"message": "connection reset (ECONNRESET)"},
                        "first_request_usage": {"input_tokens": 100},
                    }
                ],
            ),
            (
                "compaction",
                [
                    {
                        "type": "turn.failed",
                        "error": {"message": "connection reset (ECONNRESET)"},
                        "compaction": {"from": 100000},
                    }
                ],
            ),
            (
                "context_window",
                [
                    {
                        "type": "turn.failed",
                        "error": {"message": "connection reset (ECONNRESET)"},
                        "context_window": {"limit_tokens": 200000},
                    }
                ],
            ),
            (
                "http_503_statusCode",
                [
                    {
                        "type": "error",
                        "error": {"statusCode": 503, "message": "service unavailable ECONNRESET"},
                    }
                ],
            ),
            (
                "http_502_status_code",
                [
                    {
                        "type": "turn.failed",
                        "error": {"status_code": 502, "message": "connection reset (ECONNRESET)"},
                    }
                ],
            ),
            (
                "http_502_plain_text",
                ["ERROR: HTTP 502 Bad Gateway connection reset (ECONNRESET)"],
            ),
            (
                "truncated_non_error_line_before_error",
                ['{"type":"thread.started","thread_id":"thr_cut', "ERROR: connection refused (ECONNREFUSED)"],
            ),
            (
                "unknown_json_event_type",
                [
                    {"type": "response.created", "id": "resp_123"},
                    {"type": "error", "message": "connection reset (ECONNRESET)"},
                ],
            ),
        )
        for name, lines in post_dispatch_cases:
            with self.subTest(case=name):
                base = self.run_dir / "iterations" / "001" / f"ambig-{name}"
                events = _write_events(base.with_suffix(".jsonl"), lines)
                before = support.snapshot(self.workspace)
                before_ref = base.with_suffix(".before.json")
                before_ref.write_text(json.dumps(before), encoding="utf-8")
                record = {
                    "stage": "tester",
                    "role": "tester",
                    "iteration": 1,
                    "engine": "opencode",
                    "output_mode": "report_file",
                    "supports_sessions": False,
                    "events": str(events),
                    "output": str(base.with_suffix(".json")),
                    "before_ref": str(before_ref),
                    "started_at": "2026-12-15T10:00:00+00:00",
                    "finished_at": "2026-12-15T10:00:01+00:00",
                    "duration_seconds": 1.0,
                    "exit_code": 1,
                    "timed_out": False,
                    "activity": {"active_tool_count": 0, "completed_tool_count": 0},
                    "supervision": _supervision_receipt(self.workspace, self.run_dir, f"ambig-{name}", exit_code=1),
                    "metrics": support.event_metrics(events),
                }
                state = {
                    "task": "Audit strict pre-dispatch predicate",
                    "workspace": str(self.workspace),
                    "run_dir": str(self.run_dir),
                    "status": "RUNNING",
                    "next_stage": "tester",
                    "iteration": 1,
                    "settings": {"limits": {"max_cost_usd": 0}},
                    "stages": [],
                    "active_stage": record,
                }
                network_retry.bind_attempt(state, record, before, self.workspace)
                info = provider_exit.observe(events, record=record, exit_code=1)
                self.assertEqual("after_dispatch", info["phase"])
                self.assertTrue(info["dispatch_uncertain"])
                self.assertIsNone(info["safe_pre_dispatch_retry"])
                self.assertIsNone(provider_exit.pre_dispatch_retryable(events.read_text(encoding="utf-8")))
                self.assertFalse(
                    network_retry.recover(
                        _RetryRuntime(),
                        state,
                        self.run_dir,
                        self.workspace,
                        support.Paused("PAUSED_PROVIDER_UNCERTAIN", "tester exited 1"),
                    )
                )

        # Bare translator exit_code-only startup failure stays before_dispatch (non-retryable).
        start_log = _write_events(
            self.run_dir / "iterations" / "001" / "claude-start-only.jsonl",
            [
                {
                    "type": "turn.failed",
                    "error": {"code": "provider_start_failed", "message": "Error: bad flag"},
                    "claude": {"exit_code": 1},
                }
            ],
        )
        start_info = provider_exit.observe(start_log, exit_code=1)
        self.assertEqual("before_dispatch", start_info["phase"])
        self.assertFalse(start_info["dispatch_uncertain"])
        self.assertIsNone(start_info["safe_pre_dispatch_retry"])

    def test_incomplete_turn_at_clean_exit_never_leaks_canary_into_any_public_view_field(self):
        for supports_sessions in (False, True):
            with self.subTest(supports_sessions=supports_sessions):
                base = self.run_dir / "iterations" / "001" / f"leak-{int(supports_sessions)}"
                output = base.with_suffix(".json")
                output.write_text(json.dumps({"verdict": "COMPLETE"}), encoding="utf-8")
                events = _write_events(
                    base.with_suffix(".jsonl"),
                    [
                        {"type": "thread.started", "thread_id": "thr_leak"},
                        {"type": "turn.started"},
                        {
                            "type": "turn.failed",
                            "error": {"code": "incomplete_turn", "message": f"upstream failed: {CANARY}"},
                        },
                    ],
                )
                record = {
                    "stage": "review_completion",
                    "role": "completion",
                    "iteration": 1,
                    "engine": "opencode",
                    "output_mode": "codex_events" if supports_sessions else "report_file",
                    "supports_sessions": supports_sessions,
                    "events": str(events),
                    "output": str(output),
                    "started_at": "2026-12-15T10:00:00+00:00",
                    "finished_at": "2026-12-15T10:01:00+00:00",
                    "duration_seconds": 60.0,
                    "exit_code": 0,
                    "timed_out": False,
                    "metrics": support.event_metrics(events),
                    "withheld_env": [],
                    "accounted": True,
                }
                state = {
                    "task": "Ensure no secret leak",
                    "task_id": None,
                    "workspace": str(self.workspace),
                    "run_dir": str(self.run_dir),
                    "status": "RUNNING",
                    "next_stage": "review_completion",
                    "iteration": 1,
                    "settings": {"limits": {"max_cost_usd": 0}},
                    "user_events": [],
                    "stages": [],
                    "history": [],
                    "failure_history": {},
                    "sessions": {},
                    "active_stage": record,
                }
                with self.assertRaises(support.Paused) as caught:
                    self._call_raise_for_exit(
                        state, record, events, output, exit_code=0, supports_sessions=supports_sessions
                    )
                self.assertEqual("PAUSED_UNCERTAIN_STAGE", caught.exception.status)
                self.assertNotIn(CANARY, str(caught.exception))

                runner = SimpleNamespace(recovery_count=lambda _s: 0, MAX_AUTOMATIC_RECOVERIES=3)
                with (
                    patch.object(
                        resolver_human, "pending_interruptions", return_value={"pending": [], "pause_requested": False}
                    ),
                    patch.object(
                        util, "runner_identity", return_value={"path": str(self.workspace), "commit": "fixture"}
                    ),
                ):
                    resolver_runtime.record_operational_exhaustion(runner, state, self.run_dir, caught.exception)
                view = run_view.view(state, run_dir=self.run_dir, workspace=self.workspace)
                self.assertNotIn(CANARY, json.dumps(view))

    def test_malformed_tool_use_state_string_does_not_crash_observe(self):
        events = _write_events(
            self.run_dir / "iterations" / "001" / "malformed-tool-use.jsonl",
            [{"type": "tool_use", "part": {"state": "completed"}}],
        )
        info = provider_exit.observe(events, exit_code=1)
        self.assertEqual("after_dispatch", info["phase"])
        self.assertEqual(0, info["tools_completed"])

    def test_reported_cost_and_cost_state_alongside_truncated_event_line_mark_cost_incomplete(self):
        for case, extra in (
            ("provider_cost_usd", {"cost_usd": 0.15}),
            ("cost_state", {"cost_state": {"session_id": "thr_cost", "total_cost_usd": 0.15}}),
        ):
            with self.subTest(case=case):
                base = self.run_dir / "iterations" / "001" / f"reported-trunc-{case}"
                events = _write_events(
                    base.with_suffix(".jsonl"),
                    [
                        {"type": "thread.started", "thread_id": "thr_cost"},
                        {
                            "type": "turn.completed",
                            "usage": {
                                "input_tokens": 1000,
                                "cached_input_tokens": 0,
                                "output_tokens": 200,
                                "reasoning_output_tokens": 0,
                            },
                            **extra,
                        },
                        '{"type":"turn.completed","usage":{"input_tokens":',
                    ],
                )
                record = {
                    "stage": "tester",
                    "role": "tester",
                    "iteration": 1,
                    "engine": "opencode",
                    "output_mode": "report_file",
                    "supports_sessions": False,
                    "model": "gpt-6.1-sol",
                    "events": str(events),
                    "output": str(base.with_suffix(".json")),
                    "started_at": "2026-12-15T10:00:00+00:00",
                    "finished_at": "2026-12-15T10:01:00+00:00",
                    "duration_seconds": 60.0,
                    "exit_code": 0,
                    "metrics": support.event_metrics(events),
                }
                state = {"status": "TASK_COMPLETE", "stages": [record]}
                summary = usage.summary(state)
                acct = summary["accounting"]
                cost_view = cost.view(state, accounting=acct)
                self.assertAlmostEqual(0.15, cost_view["spent_usd"])
                self.assertFalse(acct["complete"])
                self.assertFalse(cost_view["complete"])
                self.assertFalse(summary["cost_usd"]["complete"])

    def test_explain_cli_parity_no_events_chat_retry_wording_and_auth_precedence(self):
        # 1. chat_notice for no_events must not claim "after dispatch".
        no_events_state = {
            "status": "PAUSED_PROVIDER_UNCERTAIN",
            "active_stage": {
                "stage": "tester",
                "provider_exit": {
                    "version": 1,
                    "phase": "no_events",
                    "signal": "silent_exit",
                    "exit_code": 1,
                    "timed_out": False,
                    "dispatch_uncertain": True,
                    "safe_pre_dispatch_retry": None,
                    "usage_state": "unknown",
                },
            },
        }
        notice = chat_view.notice({"status": "PAUSED_PROVIDER_UNCERTAIN"}, state=no_events_state)
        self.assertIn("without recording any events", notice)
        self.assertNotIn("after dispatch", notice)

        # 2. cause_sentence does not claim retry allowance is spent unless network_retry_chain.consumed is True.
        base_pre = {
            "status": "PAUSED_PROVIDER_UNCERTAIN",
            "stages": [],
            "active_stage": {
                "stage": "tester",
                "provider_exit": {
                    "version": 1,
                    "phase": "before_dispatch",
                    "signal": "provider_error",
                    "exit_code": 1,
                    "timed_out": False,
                    "dispatch_uncertain": False,
                    "safe_pre_dispatch_retry": "ECONNREFUSED",
                    "usage_state": "unknown",
                },
            },
        }
        not_run = provider_exit.cause_sentence("Tester", "PAUSED_PROVIDER_UNCERTAIN", base_pre)
        self.assertIn("automatic retry did not run", not_run)
        self.assertNotIn("allowance is spent", not_run)

        spent_pre = copy.deepcopy(base_pre)
        spent_pre["active_stage"]["network_retry_chain"] = {
            "consumed": True,
            "cause": "ECONNREFUSED",
            "retry_number": 1,
        }
        spent_text = provider_exit.cause_sentence("Tester", "PAUSED_PROVIDER_UNCERTAIN", spent_pre)
        self.assertIn("automatic retry allowance is spent", spent_text)

        # 3. Direct HTTP 401 and auth-helper timeout keep auth explanation ahead of generic provider_exit.
        auth_401_state = {
            **no_events_state,
            "stop_reason": f"{provider_auth.AUTH_FAILED}. tester exited 1; reconcile x.jsonl, no automatic replay",
        }
        self.assertIn("HTTP 401", chat_view.notice({"status": "PAUSED_PROVIDER_UNCERTAIN"}, state=auth_401_state))
        exp_401 = stop_explanations.explain(
            "PAUSED_PROVIDER_UNCERTAIN", stop_reason=auth_401_state["stop_reason"], state=auth_401_state
        )
        self.assertIn("HTTP 401", exp_401["what_it_means"])

        helper_state = {
            **no_events_state,
            "stop_reason": (
                "provider auth helper gocode timed out after 5000 ms; raise its timeout_ms (or check the helper) and retry. "
                "tester exited 1; reconcile x.jsonl, no automatic replay"
            ),
        }
        self.assertIn("timed out", chat_view.notice({"status": "PAUSED_PROVIDER_UNCERTAIN"}, state=helper_state))
        exp_helper = stop_explanations.explain(
            "PAUSED_PROVIDER_UNCERTAIN", stop_reason=helper_state["stop_reason"], state=helper_state
        )
        self.assertIn("timed out", exp_helper["what_it_means"])

        # 4. autocode --explain (status_command.render) matches run_view.view["explanation"].
        explain_state = {
            "version": 3,
            "task": "Verify explain parity",
            "workspace": str(self.workspace),
            "run_dir": str(self.run_dir),
            "status": "PAUSED_PROVIDER_UNCERTAIN",
            "stop_reason": "tester exited 1 (after dispatch without a confirmed result); reconcile x.jsonl, no automatic replay",
            "next_stage": "tester",
            "iteration": 1,
            "stages": [],
            "active_stage": {
                "stage": "tester",
                "role": "tester",
                "iteration": 1,
                "output": str(self.run_dir / "iterations" / "001" / "tester-01.json"),
                "events": str(self.run_dir / "iterations" / "001" / "tester-01.jsonl"),
                "exit_code": 1,
                "provider_exit": {
                    "version": 1,
                    "phase": "after_dispatch",
                    "signal": "turn_failed",
                    "exit_code": 1,
                    "timed_out": False,
                    "dispatch_uncertain": True,
                    "safe_pre_dispatch_retry": None,
                    "usage_state": "unknown",
                },
            },
        }
        view_exp = run_view.view(explain_state, run_dir=self.run_dir, workspace=self.workspace)["explanation"]
        buf = io.StringIO()
        fake_runner = SimpleNamespace(run_view=run_view)
        with (
            patch.object(status_command, "sample", return_value=(explain_state, "tok", {"kind": "none"})),
            contextlib.redirect_stdout(buf),
        ):
            status_command.render(
                fake_runner, explain_state, SimpleNamespace(explain=True), self.workspace, self.run_dir
            )
        rendered = buf.getvalue()
        self.assertIn(view_exp["what_it_means"], rendered)
        self.assertIn(view_exp["what_the_command_does"], rendered)
        self.assertIn("after dispatching", rendered)
        self.assertIn("--abandon-stage", rendered)


if __name__ == "__main__":
    unittest.main()
