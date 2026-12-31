"""Authenticated no-effect network recovery through policy and public task runs."""

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode as runner
import autocode_command_supervision as commands
import autocode_network_retry as retry
import autocode_source_scope as scope
import autocode_tool_containment as containment
import autocode_util as util
from autocode_taskrun import TaskRun

from . import test_subprocess
from .operational_fixtures import assert_view_blocked


def failure(**data):
    return {
        "type": "error",
        "sessionID": "ses_fresh",
        "error": {
            "name": "APIError",
            "data": {
                "message": "Connection reset by server",
                "isRetryable": True,
                "metadata": {"code": "ECONNRESET", "syscall": "read", "message": "Connection reset by server"},
                **data,
            },
        },
    }


def generic_network_failure():
    """The archived #1797 row: isRetryable, empty errno facts, a generic connection loss."""
    return {
        "type": "error",
        "timestamp": 1792607931467,
        "sessionID": "ses_ea03f73b9ffe17xYxX2pRT17JX",
        "error": {
            "name": "APIError",
            "data": {
                "message": "Network connection failed",
                "isRetryable": True,
                "metadata": {"code": "", "syscall": "", "message": "network connection was lost"},
            },
        },
    }


class NetworkDiagnosticTests(unittest.TestCase):
    def test_explicit_network_code_or_http_status(self):
        for code in retry.NETWORK_CODES:
            with self.subTest(code=code):
                self.assertEqual(code, retry.retryable_error(json.dumps(failure(metadata={"code": code}))))
        for status in retry.HTTP_CODES:
            with self.subTest(status=status):
                self.assertEqual(
                    str(status), retry.retryable_error(json.dumps(failure(metadata={}, statusCode=status)))
                )
        self.assertEqual("ECONNRESET", retry.retryable_error(json.dumps({**failure(), "timestamp": 1})))
        self.assertEqual(
            "ECONNRESET",
            retry.retryable_error(json.dumps(failure(metadata={"code": "ECONNRESET", "syscall": "", "message": ""}))),
        )
        self.assertEqual(
            "503",
            retry.retryable_error(
                json.dumps(
                    failure(
                        metadata={"url": "https://provider.example.test/generate"},
                        statusCode=503,
                        responseHeaders={"retry-after": "1"},
                        responseBody="Service unavailable",
                    )
                )
            ),
        )

    def test_retryable_boolean_and_network_identity_are_required(self):
        controls = [failure(isRetryable=value) for value in (False, None, 1, "true")]
        controls += [
            failure(metadata={}),
            failure(metadata={"code": "ENOTFOUND"}),
            failure(statusCode=429),
            failure(statusCode=True),
            failure(message="Quota exhausted"),
            failure(message="Authentication failed"),
            failure(message="output token limit"),
            failure(metadata={"code": "ECONNRESET", "message": "output token limit"}),
            failure(metadata={"code": "ECONNRESET", "message": "Quota exhausted"}),
            failure(metadata={"code": "ECONNRESET", "message": "Authentication failed"}),
            failure(responseBody="Quota exhausted"),
            failure(metadata={"code": "ECONNRESET", "errno": True}),
            failure(metadata={"code": "ECONNRESET", "syscall": {}}),
            failure(metadata={"code": "ECONNRESET", "address": []}),
            failure(metadata={"code": "ECONNRESET", "port": True}),
            failure(metadata={"code": "ECONNRESET", "extra": 1}),
            failure(statusCode=None),
            failure(responseBody={}),
            failure(responseHeaders={"retry-after": 1}),
            failure(url=[]),
            {**failure(), "sessionID": None},
            {**failure(), "timestamp": True},
        ]
        for row in controls:
            with self.subTest(row=row):
                self.assertIsNone(retry.retryable_error(json.dumps(row)))

    def test_a_generic_network_loss_with_empty_errno_facts_classifies(self):
        # Live row from #1797: OpenCode set isRetryable, wrote empty code/syscall
        # strings and named the loss only in the messages.
        self.assertEqual("network", retry.retryable_error(json.dumps(generic_network_failure())))

    def test_a_generic_network_message_still_needs_the_retryable_flag_and_a_network_cause(self):
        row = generic_network_failure()
        data = row["error"]["data"]

        def changed(**fields):
            return json.dumps({**row, "error": {"name": "APIError", "data": {**data, **fields}}})

        for value in (False, None, 1, "true"):
            with self.subTest(isRetryable=value):
                self.assertIsNone(retry.retryable_error(changed(isRetryable=value)))
        for message in ("Connection reset by server", "Quota exhausted", "429 rate limit exceeded"):
            with self.subTest(message=message):
                self.assertIsNone(retry.retryable_error(changed(message=message, metadata={"code": "", "syscall": ""})))
        with self.subTest(code="ENOTFOUND"):
            self.assertIsNone(retry.retryable_error(changed(metadata={"code": "ENOTFOUND", "syscall": ""})))

    def test_partial_turn_tools_text_unknown_rows_and_duplicate_keys_refuse(self):
        raw = json.dumps(failure())
        for kind in ("step_start", "step_finish", "text", "tool_use", "turn.completed", "usage", "unknown"):
            for stream in (json.dumps({"type": kind}) + "\n" + raw, raw + "\n" + json.dumps({"type": kind})):
                with self.subTest(kind=kind, stream=stream):
                    self.assertIsNone(retry.retryable_error(stream))
        for stream in (
            "diagnostic\n" + raw,
            raw + "\n{}",
            raw[:-1],
            raw.replace('"type": "error"', '"type":"text","type":"error"'),
            json.dumps({**failure(), "usage": {"output_tokens": 0}}),
            json.dumps({**failure(), "unexpected": True}),
            json.dumps(failure()).replace("true", "NaN"),
            json.dumps(failure(metadata={"code": "ECONNRESET", "port": 1})).replace('"port": 1', '"port": 1e309'),
        ):
            with self.subTest(stream=stream):
                self.assertIsNone(retry.retryable_error(stream))


def cut_short_stream(*extra, error=None):
    """The #1717 shape: progress, read-only tools and text, then a retryable reset, Kilo's echo and flushed text."""
    error = failure() if error is None else error
    rows = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "autocode_progress", "detail": "native provider stream advanced"},
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"status": "completed"}}},
        {"type": "step_finish", "part": {"type": "step-finish", "reason": "tool-calls"}},
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "reasoning", "part": {"type": "reasoning", "text": "thinking"}},
        error,
    ]
    lines = [json.dumps(row) for row in rows[:-1]] + [
        f"\x1b[91m\x1b[1mError: \x1b[0m{error['error']['data']['message']}"
    ]
    lines += [json.dumps(error), json.dumps({"type": "text", "part": {"type": "text", "text": '{"contract": {'}})]
    return ("\n".join(lines + [json.dumps(row) for row in extra]) + "\n").encode()


def no_effect(raw, *, read_only=True, clean_exit=False):
    return retry.no_effect_stream(raw, read_only=read_only, clean_exit=clean_exit)


def aborted_error():
    """OpenCode's row when it aborted a Tester 34 s in, before its first tool (2026-11-18)."""
    return {
        "type": "error",
        "timestamp": 1795029501000,
        "sessionID": "ses_aborted",
        "error": {"name": "MessageAbortedError", "data": {"message": "Aborted"}},
    }


def aborted_stream(*extra):
    rows = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "autocode_progress", "detail": "native provider stream advanced"},
        {"type": "reasoning", "part": {"type": "reasoning", "text": "reading the plan"}},
        aborted_error(),
        *extra,
    ]
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode()


class NoEffectStreamTests(unittest.TestCase):
    """One observation (no tool ran, no turn finished) decides, not the provider's wording."""

    def test_a_stream_cut_short_by_a_retryable_reset_classifies(self):
        self.assertEqual("ECONNRESET", no_effect(cut_short_stream()))

    def test_a_stream_cut_short_by_the_generic_network_loss_classifies(self):
        # The archived #1797 discovery stream: five completed reads, then the generic row.
        stream = cut_short_stream(error=generic_network_failure())
        self.assertEqual("network", no_effect(stream))

    def test_a_call_the_provider_aborted_before_any_tool_classifies_for_every_role(self):
        for read_only in (True, False):
            with self.subTest(read_only=read_only):
                self.assertEqual("provider_ended", no_effect(aborted_stream(), read_only=read_only))
        bare = (
            "\n".join([json.dumps({"name": "UnknownError", "data": {"message": "model exploded"}})]) + "\n"
        ).encode()
        self.assertEqual("provider_ended", no_effect(bare, read_only=False))

    def test_a_tool_call_keeps_a_writer_or_tester_on_hold(self):
        # The Builder writes and the Tester runs commands: once one of them ran a tool, the call had an effect.
        tool = {"type": "tool_use", "part": {"type": "tool", "tool": "bash", "state": {"status": "completed"}}}
        self.assertIsNone(no_effect(aborted_stream(tool), read_only=False))
        self.assertIsNone(no_effect(cut_short_stream(), read_only=False))
        self.assertEqual("provider_ended", no_effect(aborted_stream(tool), read_only=True))

    def test_an_error_another_recovery_owns_or_the_provider_called_final_does_not(self):
        for name, data in (
            ("APIError", {"message": "429 rate limit exceeded", "isRetryable": True}),
            ("ProviderAuthError", {"message": "Unauthorized: authentication failed"}),
            ("APIError", {"message": "insufficient credits"}),
            ("APIError", {"message": "content filter triggered"}),
            ("APIError", {"message": "Bad request", "isRetryable": False}),
            ("APIError", {"message": "Invalid API key", "statusCode": 401}),
            ("APIError", {"message": "Request too large", "statusCode": 413}),
            ("", {"message": "Aborted"}),
        ):
            row = {"type": "error", "error": {"name": name, "data": data}}
            stream = aborted_stream().replace(json.dumps(aborted_error()).encode(), json.dumps(row).encode())
            with self.subTest(name=name, data=data):
                self.assertIsNone(no_effect(stream))

    def test_a_finished_turn_a_running_tool_an_unknown_row_or_a_second_error_does_not(self):
        for extra in (
            {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}},
            {"type": "tool_use", "part": {"type": "tool", "state": {"status": "running"}}},
            {"type": "turn.completed"},
            {"type": "usage"},
            failure(),
        ):
            with self.subTest(extra=extra):
                self.assertIsNone(no_effect(cut_short_stream(extra)))
        self.assertIsNone(no_effect(cut_short_stream() + b"a diagnostic line\n"))
        not_retryable = cut_short_stream().replace(b'"isRetryable": true', b'"isRetryable": false')
        self.assertIsNone(no_effect(not_retryable))
        # An errno that is not a network one names no transport cause, but the call still had no effect.
        self.assertEqual("provider_ended", no_effect(cut_short_stream().replace(b"ECONNRESET", b"ENOTFOUND")))


def dropped_stream(*extra, reason="other", tokens=None):
    """2026-11-05: Kilo on MiMo streamed reasoning, then ended the step with reason "other", zero tokens, exit 0."""
    tokens = {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}} if tokens is None else tokens
    rows = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"status": "completed"}}},
        {"type": "autocode_progress", "progress": {"kind": "reasoning", "position": 18860}},
        {"type": "step_finish", "part": {"type": "step-finish", "reason": reason, "tokens": tokens}},
        *extra,
    ]
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode()


class DroppedStreamTests(unittest.TestCase):
    def test_an_unexplained_finish_with_no_usage_classifies(self):
        self.assertEqual("dropped_stream", no_effect(dropped_stream(), clean_exit=True))
        self.assertEqual("dropped_stream", no_effect(dropped_stream(reason="unknown"), clean_exit=True))

    def test_a_finished_turn_counted_usage_an_error_or_unknown_row_does_not(self):
        for stream in (
            dropped_stream(reason="stop"),
            dropped_stream(reason="tool-calls"),
            dropped_stream(reason="length"),
            dropped_stream(tokens={"input": 10, "output": 0}),
            dropped_stream(tokens=None).replace(b'"tokens": {', b'"tokenz": {'),
            dropped_stream(failure()),
            dropped_stream({"type": "turn.completed"}),
            dropped_stream({"type": "tool_use", "part": {"type": "tool", "state": {"status": "running"}}}),
            dropped_stream() + b"a diagnostic line\n",
            b"",
        ):
            with self.subTest(stream=stream[-120:]):
                self.assertIsNone(no_effect(stream, clean_exit=True))


class CommandProviderShapeTests(unittest.TestCase):
    """#1001: command providers (kilocode) log the bare name/data error row —
    the same APIError/isRetryable facts, a different nesting than OpenCode's
    type/error row. Both must classify; unknown fields keep refusing."""

    def kilo(self, name, **data):
        return json.dumps({"name": name, "data": data})

    def test_a_retryable_command_provider_api_error_classifies(self):
        # Live shape from the #979 flap (requirements-revise-03/04 jsonl tails).
        raw = self.kilo("APIError", message="Network connection failed", isRetryable=True)
        self.assertIsNotNone(retry.retryable_error(raw), raw)

    def test_isretryable_false_and_conflict_messages_still_refuse(self):
        self.assertIsNone(
            retry.retryable_error(self.kilo("APIError", message="Network connection failed", isRetryable=False))
        )
        self.assertIsNone(
            retry.retryable_error(self.kilo("APIError", message="429 rate limit exceeded", isRetryable=True))
        )

    def test_unknown_fields_in_the_bare_row_refuse(self):
        raw = json.dumps({"name": "APIError", "data": {"message": "x", "isRetryable": True}, "surprise": 1})
        self.assertIsNone(retry.retryable_error(raw))
        raw = json.dumps({"name": "APIError", "data": {"message": "x", "isRetryable": True, "statusCode": 503}})
        self.assertIsNone(retry.retryable_error(raw))

    def test_a_tls_certificate_unknown_error_classifies_for_one_spawn(self):
        # Live shape from the 0.4s death (requirements-revise-05 jsonl tail).
        raw = self.kilo("UnknownError", message="unable to get local issuer certificate")
        self.assertEqual("certificate", retry.retryable_error(raw))

    def test_other_unknown_errors_still_refuse(self):
        self.assertIsNone(retry.retryable_error(self.kilo("UnknownError", message="model exploded")))
        self.assertIsNone(retry.retryable_error(self.kilo("APIError")))


class ChainInheritanceTests(unittest.TestCase):
    def setUp(self):
        # Explicit saved-history policy inputs; authority production/archival is
        # covered separately by the owned-process and public CLI controls.
        self.chain = {
            "root_attempt": "001/requirements-gather-01",
            "binding": "failed-launch-binding",
            "consumed": True,
            "cause": "ECONNRESET",
        }
        self.saved = {"stages": [{"stage": "requirements_gather", "rejected": True, "network_retry_chain": self.chain}]}
        self.fresh = {"stage": "requirements_gather", "engine": "opencode", "expected_session": None}
        for name, value in (("_binding", "synthetic-launch-binding"), ("_index", "synthetic-index-pin")):
            authority = patch.object(retry, name, return_value=value)
            authority.start()
            self.addCleanup(authority.stop)

    def bind(self, state, record):
        retry.bind_attempt(state, record, {}, Path("/synthetic-owned-workspace"))

    def test_unbound_rejected_attempts_cannot_renew_a_consumed_chain(self):
        controls = (
            ({"report_only": True}, None),
            ({"expected_session": "ses_prior"}, None),
            ({}, "_index"),
            ({}, "_binding"),
        )
        for fields, unavailable in controls:
            with self.subTest(fields=fields, unavailable=unavailable):
                state = copy.deepcopy(self.saved)
                intermediary = {**self.fresh, **fields}
                if unavailable:
                    with patch.object(retry, unavailable, side_effect=OSError("authority unavailable")):
                        self.bind(state, intermediary)
                else:
                    self.bind(state, intermediary)
                self.assertEqual(self.chain, intermediary.get("network_retry_chain"))
                self.assertNotIn("network_retry_binding", intermediary)
                state["stages"].append({**intermediary, "rejected": True})
                restored = dict(self.fresh)
                state = json.loads(json.dumps(state))
                self.bind(state, restored)
                self.assertEqual(self.chain, restored.get("network_retry_chain"))
                self.assertIn("network_retry_binding", restored)

    def test_command_provider_attempts_are_bound_like_the_native_engine(self):
        """#1001: a codex-interfaced attempt carries retry authority too."""
        state = copy.deepcopy(self.saved)
        intermediary = {**self.fresh, "engine": "codex"}
        self.bind(state, intermediary)
        self.assertIn("network_retry_binding", intermediary)
        self.assertEqual(self.chain, intermediary.get("network_retry_chain"))

    def test_only_accepted_ordinary_work_resets_a_saved_failed_chain(self):
        for intermediary in (
            {"stage": "resolver", "runner_owned": True},
            {"stage": "requirements_gather_report_repair", "report_only": True},
            {"stage": "requirements_gather", "rejected": True},
        ):
            with self.subTest(intermediary=intermediary):
                state = copy.deepcopy(self.saved)
                state["stages"].append(intermediary)
                restored = dict(self.fresh)
                self.bind(state, restored)
                self.assertEqual(self.chain, restored.get("network_retry_chain"))
        state = copy.deepcopy(self.saved)
        state["stages"].append({"stage": "requirements_gather", "exit_code": 0})
        accepted = dict(self.fresh)
        self.bind(state, accepted)
        self.assertIn("network_retry_binding", accepted)
        self.assertNotIn("network_retry_chain", accepted)
        no_chain = dict(self.fresh)
        self.bind({"stages": []}, no_chain)
        self.assertEqual(accepted, no_chain)


class RecoveryAdmissionTests(unittest.TestCase):
    def setUp(self):
        sleeper = patch.object(util, "sleep")  # the #704 seam: backoff never costs suite time
        sleeper.start()
        self.addCleanup(sleeper.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.run = self.workspace / ".autocode/runs/retry"
        self.run.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", self.workspace], check=True)
        (self.workspace / "seed.txt").write_text("unchanged source\n")
        subprocess.run(["git", "-C", self.workspace, "add", "seed.txt"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                self.workspace,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "--allow-empty",
                "-qm",
                "seed",
            ],
            check=True,
        )
        self.state = {
            "status": "RUNNING",
            "iteration": 1,
            "next_stage": "requirements_gather",
            "settings": {"roles": {}, "limits": {}},
            "stages": [],
        }
        self.base = self.run / "iterations/001/requirements-gather-01"
        self.base.parent.mkdir(parents=True)
        self.record = {
            "stage": "requirements_gather",
            "role": "planner",
            "engine": "opencode",
            "iteration": 1,
            "expected_session": None,
            "launch_route": {
                "engine": "opencode",
                "provider": "fixture",
                "model": "fixture-model",
                "reasoning_effort": "medium",
            },
            "events": str(self.base.with_suffix(".jsonl")),
            "output": str(self.base.with_suffix(".json")),
            "before_ref": str(self.base.with_suffix(".before.json")),
            "started_at": util.now(),
            "finished_at": util.now(),
            "duration_seconds": 1,
            "exit_code": 3,
            "processes": [],
            "metrics": {},
            "supports_sessions": True,
        }
        before = scope.snapshot(self.workspace, self.state)
        util.atomic_json(Path(self.record["before_ref"]), before)
        retry.bind_attempt(self.state, self.record, before, self.workspace)
        Path(self.record["events"]).write_text(json.dumps(failure()) + "\n")
        Path(self.record["events"]).chmod(0o400)
        result = commands.run(
            f'{sys.executable} -c "raise SystemExit(3)"',
            self.workspace,
            self.run / "owned/output.log",
            timeout=10,
            env=None,
        )
        self.assertEqual(3, result["exit_code"])
        self.record["supervision"] = result["supervision"]
        self.owned_metadata = copy.deepcopy(result["supervision"])
        self.state["active_stage"] = self.record
        self.error = util.Paused("PAUSED_PROVIDER_UNCERTAIN", "fixture network failure")

    def recover(self):
        return retry.recover(runner, self.state, self.run, self.workspace, self.error)

    def test_normal_owned_failure_archives_raw_charges_usage_and_reserves_one_retry(self):
        raw = Path(self.record["events"]).read_bytes()
        self.assertTrue(self.recover())
        archived = self.state["stages"][-1]
        self.assertEqual(raw, Path(archived["events"]).read_bytes())
        self.assertEqual(self.state["next_stage"], archived["stage"])
        self.assertTrue(archived["accounted"])
        child = {**self.record, "output": str(self.base.with_name("requirements-gather-02").with_suffix(".json"))}
        child.pop("network_retry_chain")
        retry.bind_attempt(self.state, child, scope.snapshot(self.workspace, self.state), self.workspace)
        self.assertTrue(child["network_retry_chain"]["consumed"])
        # Restarting from a saved JSON checkpoint cannot create a new allowance.
        loaded = json.loads((self.run / "state.json").read_text())
        retry.bind_attempt(loaded, child, scope.snapshot(self.workspace, loaded), self.workspace)
        self.assertTrue(child["network_retry_chain"]["consumed"])
        for marker in ({"consumed": False}, None, [], "invalid"):
            with self.subTest(marker=marker):
                loaded["stages"][-1]["network_retry_chain"] = marker
                loaded["settings"]["roles"] = {"planner": "operator-changed-model"}
                child.pop("network_retry_chain", None)
                retry.bind_attempt(loaded, child, scope.snapshot(self.workspace, loaded), self.workspace)
                self.assertIn("network_retry_chain", child)
                self.state = loaded
                self.state["active_stage"] = child
                self.assertFalse(self.recover())

    def test_missing_dirty_live_or_uncertain_ownership_refuses_without_mutation(self):
        controls = [{}, {**self.record["supervision"], "nonce": "0" * 32}]
        for metadata in controls:
            with self.subTest(metadata=metadata):
                self.record["supervision"] = metadata
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)
        metadata = self.record["supervision"] = self.owned_metadata
        receipt_path = Path(metadata["receipt"])
        raw = receipt_path.read_bytes()
        value = json.loads(raw)
        for changed in (
            {"cleanup_error": "inspection unavailable"},
            {"cause": "controller_interrupted"},
            {"phase": "armed", "cause": None},
        ):
            with self.subTest(changed=changed):
                util.atomic_json(receipt_path, {**value, **changed})
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)
        receipt_path.write_bytes(raw)

    def test_source_index_task_contract_settings_and_route_drift_refuse(self):
        for change in (
            lambda: self.state.update(task="changed"),
            lambda: self.state.update(current_task={"id": "new"}),
            lambda: self.state.update(goal_contract={"hash": "new"}),
            lambda: self.state["settings"].update(permission="new"),
            lambda: self.record["launch_route"].update(model="new"),
        ):
            with self.subTest(change=change):
                state = copy.deepcopy(self.state)
                change()
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)
                self.state = state
                self.record = self.state["active_stage"]
        (self.workspace / "effect.txt").write_text("partial source effect")
        self.assertFalse(self.recover())
        (self.workspace / "effect.txt").unlink()
        original = scope.snapshot(self.workspace, self.state)
        subprocess.run(["git", "-C", self.workspace, "update-index", "--assume-unchanged", "seed.txt"], check=True)
        self.assertEqual(original, scope.snapshot(self.workspace, self.state))
        before = copy.deepcopy(self.state)
        self.assertFalse(self.recover())
        self.assertEqual(before, self.state)

    def test_open_questions_and_human_requests_refuse_without_mutation(self):
        for changed in (
            {"user_request": {"kind": "ask", "text": "operator?"}},
            {"pending_questions": [{"id": "Q1"}]},
        ):
            with self.subTest(changed=changed):
                self.state.update(changed)
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)
                self.state.pop("user_request", None)
                self.state.pop("pending_questions", None)

    def test_timeout_interruption_session_report_human_and_partial_tools_refuse(self):
        for key, value in (
            ("timed_out", True),
            ("interrupted", True),
            ("exit_code", None),
            ("exit_code", False),
            ("exit_code", -15),
            ("expected_session", "ses_prior"),
            ("report_only", True),
            ("activity", {"active_tool_count": 1}),
            ("activity", ["unknown"]),
            ("output", str(self.workspace / "foreign.json")),
            ("events", str(self.base.parent / "foreign.jsonl")),
            ("network_retry_chain", {"consumed": True}),
        ):
            with self.subTest(key=key, value=value):
                previous = copy.deepcopy(self.record)
                self.record[key] = value
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)
                self.record.clear()
                self.record.update(previous)
        self.state["pending_questions"] = [{"id": "human"}]
        self.assertFalse(self.recover())
        self.state.pop("pending_questions")
        raw = (json.dumps(failure()) + "\n").encode()
        events = Path(self.record["events"])
        events.chmod(0o600)
        events.write_bytes(raw + b'{"type":"tool_use"}\n')
        events.chmod(0o400)
        before = copy.deepcopy(self.state)
        with patch.object(retry.os, "read", return_value=raw):
            self.assertFalse(self.recover())
        self.assertEqual(before, self.state)
        self.assertEqual(raw + b'{"type":"tool_use"}\n', events.read_bytes())
        Path(self.record["output"]).write_text("partial report")
        self.assertFalse(self.recover())

    def cut_short(self, role):
        events = Path(self.record["events"])
        events.chmod(0o600)
        events.write_bytes(cut_short_stream())
        events.chmod(0o400)
        self.record.update(role=role, activity={"active_tool_count": 0, "completed_tool_count": 1})

    def test_a_read_only_stage_cut_short_by_a_reset_retries_once(self):
        # #1717: the laptop slept mid-plan; on wake the stream reset after read-only tools and partial text.
        self.cut_short("planner")
        self.assertTrue(self.recover())
        archived = self.state["stages"][-1]
        self.assertEqual("ECONNRESET", archived["network_retry_chain"]["cause"])
        self.assertTrue(archived["abandoned"])

    def test_a_writer_or_tester_cut_short_the_same_way_keeps_its_hold(self):
        for role in ("builder", "tester"):
            with self.subTest(role=role):
                self.cut_short(role)
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)

    def aborted(self, role):
        events = Path(self.record["events"])
        events.chmod(0o600)
        events.write_bytes(aborted_stream())
        events.chmod(0o400)
        self.record.update(role=role, activity={"active_tool_count": 0, "completed_tool_count": 0})
        before = json.loads(Path(self.record["before_ref"]).read_text())
        retry.bind_attempt(self.state, self.record, before, self.workspace)

    def test_a_call_aborted_before_its_first_tool_retries_once_for_any_role(self):
        # 2026-11-18: OpenCode aborted the independent Tester 34 s in, before any tool, and the chat
        # was left with no way on. Nothing ran, so the call is retried once, whichever stage it was.
        for role in ("tester", "builder", "planner"):
            with self.subTest(role=role):
                self.setUp()  # a fresh run: the archive below moves this attempt's files
                self.aborted(role)
                self.assertTrue(self.recover())
                archived = self.state["stages"][-1]
                self.assertEqual("provider_ended", archived["network_retry_chain"]["cause"])
                self.assertTrue(archived["abandoned"])
                # The retry is the only one: the same abort on the child keeps its hold.
                child = {
                    **self.record,
                    "output": str(self.base.with_name("requirements-gather-02").with_suffix(".json")),
                }
                child.pop("network_retry_chain")
                retry.bind_attempt(self.state, child, scope.snapshot(self.workspace, self.state), self.workspace)
                self.assertEqual(
                    {"consumed": True, "cause": "provider_ended"},
                    {key: child["network_retry_chain"][key] for key in ("consumed", "cause")},
                )

    def test_a_tester_aborted_after_a_tool_or_with_a_changed_workspace_keeps_its_hold(self):
        self.aborted("tester")
        self.record["activity"] = {"active_tool_count": 0, "completed_tool_count": 1}
        before = copy.deepcopy(self.state)
        self.assertFalse(self.recover())
        self.assertEqual(before, self.state)
        self.aborted("tester")
        (self.workspace / "seed.txt").write_text("changed\n")
        self.assertFalse(self.recover())

    def test_a_read_only_stage_that_changed_the_workspace_keeps_its_hold(self):
        self.cut_short("task_planner")
        (self.workspace / "seed.txt").write_text("changed\n")
        self.assertFalse(self.recover())

    def dropped(self, role):
        events = Path(self.record["events"])
        events.chmod(0o600)
        events.write_bytes(dropped_stream())
        events.chmod(0o400)
        clean = commands.run(
            f'{sys.executable} -c "pass"', self.workspace, self.run / "owned/clean.log", timeout=10, env=None
        )
        self.assertEqual(0, clean["exit_code"])
        self.record.update(
            role=role,
            exit_code=0,
            supervision=clean["supervision"],
            activity={"active_tool_count": 0, "completed_tool_count": 1},
        )
        # The launch binding names the role, so the attempt is bound as the role it ran as.
        before = json.loads(Path(self.record["before_ref"]).read_text())
        retry.bind_attempt(self.state, self.record, before, self.workspace)
        self.error = util.Paused("PAUSED_UNCERTAIN_STAGE", "Process exited without turn.completed")

    def test_a_read_only_stream_dropped_without_an_answer_retries_once(self):
        self.dropped("task_planner")
        self.assertTrue(self.recover())
        archived = self.state["stages"][-1]
        self.assertEqual("dropped_stream", archived["network_retry_chain"]["cause"])
        self.assertTrue(archived["abandoned"])
        # The retry is the only one: a second dropped stream on the child keeps its hold.
        child = {**self.record, "output": str(self.base.with_name("requirements-gather-02").with_suffix(".json"))}
        child.pop("network_retry_chain")
        retry.bind_attempt(self.state, child, scope.snapshot(self.workspace, self.state), self.workspace)
        self.assertEqual("dropped_stream", child["network_retry_chain"]["cause"])

    def test_dropped_tester_requires_the_same_verified_read_only_copy(self):
        self.record.update(
            stage="tester",
            provider_exit={"signal": "missing_turn_completed"},
            tool_containment={
                "workspace": str(self.workspace),
                "allow_write": False,
                "tools": ["bash"],
                "verification_copy": "copy",
                "verification_copy_sha256": "pinned",
            },
        )
        self.state["next_stage"] = "tester"
        self.dropped("tester")
        self.assertFalse(self.recover())  # The stream names a tool outside the verified shell.
        events = Path(self.record["events"])
        events.chmod(0o600)
        events.write_bytes(dropped_stream().replace(b'"read"', b'"bash"'))
        events.chmod(0o400)
        with patch.object(containment, "verify") as verify_copy:
            boundary = self.record["tool_containment"]
            for change in ({"allow_write": True}, {"verification_copy": None}, {"verification_copy_sha256": "changed"}):
                with self.subTest(change=change), patch.dict(boundary, change):
                    self.assertFalse(self.recover())
            verify_copy.side_effect = RuntimeError("Verification copy changed")
            self.assertFalse(self.recover())
            verify_copy.reset_mock(side_effect=True)
            self.assertTrue(self.recover())
            verify_copy.assert_called_once_with(boundary)
        archived = self.state["stages"][-1]
        self.assertEqual("dropped_stream", archived["network_retry_chain"]["cause"])
        self.assertTrue(archived["abandoned"])
        self.assertEqual("tester", self.state["next_stage"])

    def test_a_dropped_stream_on_a_writer_a_changed_workspace_or_another_pause_keeps_its_hold(self):
        for role in ("builder", "tester"):
            with self.subTest(role=role):
                self.dropped(role)
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)
        self.dropped("task_planner")
        self.error = util.Paused("PAUSED_PROVIDER_UNCERTAIN", "a clean exit is not a provider failure")
        self.assertFalse(self.recover())
        self.dropped("task_planner")
        (self.workspace / "seed.txt").write_text("changed\n")
        self.assertFalse(self.recover())

    def test_a_clean_exit_with_an_error_row_is_not_admitted(self):
        self.dropped("task_planner")
        events = Path(self.record["events"])
        events.chmod(0o600)
        events.write_bytes(cut_short_stream())
        events.chmod(0o400)
        self.assertFalse(self.recover())

    def test_live_actor_or_denied_process_inspection_never_archives(self):
        for result in ([{"pid": 1}], retry.processes.ProcessError("inspection denied")):
            with (
                self.subTest(result=result),
                patch.object(
                    retry.processes,
                    "live_processes",
                    **({"side_effect": result} if isinstance(result, Exception) else {"return_value": result}),
                ),
            ):
                before = copy.deepcopy(self.state)
                self.assertFalse(self.recover())
                self.assertEqual(before, self.state)


FAULT = r"""
import json,os,subprocess,sys
from pathlib import Path
prompt=sys.stdin.read(); data=json.loads(prompt.split("CURRENT HANDOFF DATA\n",1)[1]);stage=data['stage']
root=Path(os.environ['NETWORK_FIXTURE_ROOT']); calls=root/'calls.jsonl'
rows=[json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
row={'stage':stage,'model':sys.argv[sys.argv.index('--model')+1] if '--model' in sys.argv else None}
with calls.open('a') as stream:stream.write(json.dumps(row)+'\n')
if (stage=='requirements_gather' or os.environ['NETWORK_FIXTURE_MODE']=='abandon') and (os.environ['NETWORK_FIXTURE_MODE']!='once' or not any(r['stage']==stage for r in rows)):
    if os.environ['NETWORK_FIXTURE_MODE']=='effect':
        Path('effect.txt').write_text('retained partial source')
        print(json.dumps({'type':'tool_use','sessionID':'ses_fresh','part':{'tool':'bash'}}),flush=True)
    print(json.dumps({'type':'error','sessionID':'ses_fresh','error':{'name':'APIError','data':{'message':'Connection reset by server','isRetryable':True,'metadata':{'code':'ECONNRESET','syscall':'read','message':'Connection reset by server'}}}}),flush=True)
    raise SystemExit(3)
result=subprocess.run(sys.argv[1:],input=prompt,text=True)
raise SystemExit(result.returncode)
"""

BOOTSTRAP = r"""
import contextlib,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,ROOT)
from tests import opencode_fixture_cli as fixture
import autocode_supervision as supervision
original=supervision.launch
@contextlib.contextmanager
def launch(args,*positional,**kwargs):
    if Path(str(args[0])).name=='opencode':args=[sys.executable,FAULT,*map(str,args)]
    with original(args,*positional,**kwargs) as child:yield child
with patch.object(supervision,'launch',launch):fixture.main()
"""


class CommandProviderRecoveryTests(unittest.TestCase):
    """#1001: command providers (kilocode, engine codex) recover under the same
    admission claims as the native engine — the attempt record is shared and the
    classifier decides. A command chain renews once more; certificate and native
    lineages never renew."""

    def setUp(self):
        sleeper = patch.object(util, "sleep")  # renewal backoff never costs suite time
        sleeper.start()
        self.addCleanup(sleeper.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.run = self.workspace / ".autocode/runs/retry"
        self.run.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", self.workspace], check=True)
        (self.workspace / "seed.txt").write_text("unchanged source\n")
        subprocess.run(["git", "-C", self.workspace, "add", "seed.txt"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                self.workspace,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@example.test",
                "commit",
                "--allow-empty",
                "-qm",
                "seed",
            ],
            check=True,
        )
        self.state = {
            "status": "RUNNING",
            "iteration": 1,
            "next_stage": "requirements_gather",
            "settings": {"roles": {}, "limits": {}},
            "stages": [],
        }
        self.base = self.run / "iterations/001/requirements-gather-01"
        self.base.parent.mkdir(parents=True)
        self.record = {
            "stage": "requirements_gather",
            "role": "planner",
            "engine": "codex",
            "iteration": 1,
            "expected_session": None,
            "launch_route": {
                "engine": "codex",
                "provider": "kilocode",
                "model": "xiaomi-sgp/mimo-v2.6-pro",
                "reasoning_effort": "high",
            },
            "events": str(self.base.with_suffix(".jsonl")),
            "output": str(self.base.with_suffix(".json")),
            "before_ref": str(self.base.with_suffix(".before.json")),
            "started_at": util.now(),
            "finished_at": util.now(),
            "duration_seconds": 1,
            "exit_code": 3,
            "processes": [],
            "metrics": {},
            "supports_sessions": False,
        }
        before = scope.snapshot(self.workspace, self.state)
        util.atomic_json(Path(self.record["before_ref"]), before)
        retry.bind_attempt(self.state, self.record, before, self.workspace)
        # The live kilo terminal row from the #979 flap (requirements-revise-03).
        Path(self.record["events"]).write_text(
            json.dumps({"name": "APIError", "data": {"message": "Network connection failed", "isRetryable": True}})
            + "\n"
        )
        Path(self.record["events"]).chmod(0o400)
        result = commands.run(
            f'{sys.executable} -c "raise SystemExit(3)"',
            self.workspace,
            self.run / "owned/output.log",
            timeout=10,
            env=None,
        )
        self.record["supervision"] = result["supervision"]
        self.template = copy.deepcopy(self.record)  # pre-recovery shape for re-dispatched children
        self.state["active_stage"] = self.record
        self.error = util.Paused("PAUSED_PROVIDER_UNCERTAIN", "fixture network failure")

    def recover(self):
        return retry.recover(runner, self.state, self.run, self.workspace, self.error)

    def test_a_command_provider_retryable_failure_recovers(self):
        self.assertTrue(self.recover())
        chain = self.state["stages"][-1]["network_retry_chain"]
        self.assertEqual("isRetryable", chain["cause"])
        self.assertEqual(1, chain["retry_number"])

    def fresh_attempt(self, name):
        """A production-shaped re-dispatch: a clean record (an archived parent
        carries rejection markers no new attempt inherits), new paths, the chain
        inherited through bind_attempt."""
        base = self.base.with_name(name)
        child = {
            **self.template,
            "events": str(base.with_suffix(".jsonl")),
            "output": str(base.with_suffix(".json")),
            "before_ref": str(base.with_suffix(".before.json")),
            "started_at": util.now(),
            "finished_at": util.now(),
        }
        child.pop("network_retry_binding")
        child.pop("network_retry_chain", None)
        before = scope.snapshot(self.workspace, self.state)
        util.atomic_json(Path(child["before_ref"]), before)
        retry.bind_attempt(self.state, child, before, self.workspace)
        Path(child["events"]).write_text(
            json.dumps({"name": "APIError", "data": {"message": "Network connection failed", "isRetryable": True}})
            + "\n"
        )
        Path(child["events"]).chmod(0o400)
        result = commands.run(
            f'{sys.executable} -c "raise SystemExit(3)"',
            self.workspace,
            self.run / f"owned/{name}.log",
            timeout=10,
            env=None,
        )
        child["supervision"] = result["supervision"]
        return child

    def test_a_command_chain_renews_once_more_then_refuses(self):
        self.assertTrue(self.recover())
        second = self.fresh_attempt("requirements-gather-02")
        self.assertEqual(1, second["network_retry_chain"]["retry_number"])
        # The lineage keeps the ROOT identity across renewals (#1001).
        root_chain = self.state["stages"][-1]["network_retry_chain"]
        self.assertEqual("001/requirements-gather-01", second["network_retry_chain"]["root_attempt"])
        self.assertEqual(root_chain["binding"], second["network_retry_chain"]["binding"])
        self.state["active_stage"] = second
        self.assertTrue(self.recover())
        self.assertEqual(2, self.state["stages"][-1]["network_retry_chain"]["retry_number"])
        third = self.fresh_attempt("requirements-gather-03")
        self.assertEqual(2, third["network_retry_chain"]["retry_number"])
        self.state["active_stage"] = third
        self.assertFalse(self.recover())

    def test_a_certificate_failure_recovers_once_only(self):
        Path(self.record["events"]).chmod(0o600)
        Path(self.record["events"]).write_text(
            json.dumps({"name": "UnknownError", "data": {"message": "unable to get local issuer certificate"}}) + "\n"
        )
        Path(self.record["events"]).chmod(0o400)
        self.assertTrue(self.recover())
        second = self.fresh_attempt("requirements-gather-02")
        self.assertEqual("certificate", second["network_retry_chain"]["cause"])
        self.state["active_stage"] = second
        self.assertFalse(self.recover())

    def test_a_native_retryable_row_recovers_on_command_engines_then_holds(self):
        """#908 (fixed by #1001/#1041): a kilocode attempt whose terminal row is
        the native type/error shape with metadata.code == ECONNRESET — the exact
        live row from the incident — gets the one automatic retry instead of
        holding for the operator's two manual commands, then holds."""
        Path(self.record["events"]).chmod(0o600)
        Path(self.record["events"]).write_text(
            json.dumps(
                {
                    "type": "error",
                    "timestamp": 1,
                    "sessionID": "ses-1",
                    "error": {
                        "name": "APIError",
                        "data": {
                            "message": "Connection reset by server",
                            "isRetryable": True,
                            "metadata": {"code": "ECONNRESET"},
                        },
                    },
                }
            )
            + "\n"
        )
        Path(self.record["events"]).chmod(0o400)
        self.assertTrue(self.recover())
        chain = self.state["stages"][-1]["network_retry_chain"]
        self.assertEqual("ECONNRESET", chain["cause"])
        second = self.fresh_attempt("requirements-gather-02")
        self.assertEqual("ECONNRESET", second["network_retry_chain"]["cause"])
        self.state["active_stage"] = second
        self.assertFalse(self.recover())

    def test_native_and_malformed_chains_never_renew(self):
        for chain in (
            {"root_attempt": "001/x-01", "binding": "b", "consumed": True, "cause": "ECONNRESET", "retry_number": 1},
            {"root_attempt": "001/x-01", "binding": "b", "consumed": False, "cause": "isRetryable", "retry_number": 1},
            {"root_attempt": "001/x-01", "binding": "b", "consumed": True, "cause": "isRetryable", "retry_number": 2},
            {"root_attempt": "001/x-01", "binding": "b", "consumed": True, "cause": "isRetryable", "surprise": 1},
        ):
            with self.subTest(chain=chain):
                self.record["network_retry_chain"] = chain
                self.assertFalse(self.recover())


class NetworkRetryCliTests(unittest.TestCase):
    def setUp(self):
        test_subprocess.SubprocessFlow.setUp(self)
        source = Path(__file__).resolve().parents[1]
        opencode = self.root / "fixture-bin/opencode"
        shutil.copy2(source / "tools/fake_opencode.py", opencode)
        opencode.chmod(0o755)
        fault = self.root / "network-provider.py"
        fault.write_text(FAULT)
        cli = self.root / "network-cli.py"
        cli.write_text("ROOT=" + repr(str(source)) + "\nFAULT=" + repr(str(fault)) + "\n" + BOOTSTRAP)
        self.command = (sys.executable, str(cli), str(source / "tools/autocode.py"))
        self.env.update(NETWORK_FIXTURE_ROOT=str(self.root), NETWORK_FIXTURE_MODE="once")
        # This fixture tests stage retries and does not implement access probes.
        self.options = ("--engine", "opencode", "--no-auto-select", "--unit", "autoplanner")

    def start(self):
        return TaskRun.start(
            self.project,
            "Build a greeting CLI",
            command=self.command,
            options=self.options,
            start_options=("--workflow", "build"),
            env=self.env,
            cwd=self.root,
            timeout=60,
        )

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def test_one_retry_reaches_real_question_frontier_and_keeps_both_attempts(self):
        run = self.start()
        view = run.status()
        self.assertEqual("answer", view["needs"]["kind"])
        self.assertFalse(view["done"])
        calls = self.calls()
        self.assertEqual(["requirements_gather", "requirements_gather"], [row["stage"] for row in calls])
        self.assertEqual(calls[0], calls[1])
        attempts = [row for row in view["usage"]["accounting"]["attempts"] if not row["runner_owned"]]
        self.assertEqual(2, len(attempts))
        self.assertEqual([3, 0], [row["exit_code"] for row in attempts])
        self.assertEqual([row["stage"] for row in calls], [row["stage"] for row in attempts])
        raw = Path(attempts[0]["events"]).read_bytes()
        self.assertEqual("ECONNRESET", retry.retryable_error(raw.decode()))
        self.assertNotEqual(attempts[0]["events"], attempts[1]["events"])
        self.assertGreaterEqual(sum(row["duration_seconds"] for row in attempts), 0)
        self.assertEqual(raw, Path(attempts[0]["events"]).read_bytes())

    def test_second_failure_and_fresh_reattachment_cannot_launch_a_third_attempt(self):
        self.env["NETWORK_FIXTURE_MODE"] = "abandon"
        run = self.start()
        view = run.status()
        assert_view_blocked(self, view, "PAUSED_PROVIDER_UNCERTAIN")
        self.assertEqual(2, len(self.calls()))
        attempts = [row for row in view["usage"]["accounting"]["attempts"] if not row["runner_owned"]]
        self.assertEqual([3, 3], [row["exit_code"] for row in attempts])
        before = [Path(row["events"]).read_bytes() for row in attempts]
        attached = TaskRun.attach(
            self.project, command=self.command, options=self.options, env=self.env, cwd=self.root, timeout=60
        )
        view = attached.resume_paused()
        assert_view_blocked(self, view, "PAUSED_PROVIDER_UNCERTAIN")
        self.assertEqual(2, len(self.calls()))
        self.assertEqual(
            before,
            [
                Path(row["events"]).read_bytes()
                for row in view["usage"]["accounting"]["attempts"]
                if not row["runner_owned"]
            ],
        )
        # Abandonment pauses without launching a provider, and an explicit
        # resume cannot renew the chain's automatic allowance: the resumed
        # attempt fails once and stops without another automatic retry.
        view = attached.abandon_stage(attempts[-1]["attempt_id"])
        self.assertEqual("PAUSED_STAGE_ABANDONED", view["status"])
        self.assertEqual(2, len(self.calls()))
        view = attached.resume_paused()
        assert_view_blocked(self, view, "PAUSED_PROVIDER_UNCERTAIN")
        self.assertEqual(3, len(self.calls()))
        retained = [row for row in view["usage"]["accounting"]["attempts"] if not row["runner_owned"]]
        self.assertEqual(before, [Path(row["events"]).read_bytes() for row in retained[:2]])
        attached.resume_paused()
        self.assertEqual(3, len(self.calls()))

    def test_observed_tool_and_source_effect_hold_with_one_call(self):
        self.env["NETWORK_FIXTURE_MODE"] = "effect"
        run = self.start()
        view = run.status()
        assert_view_blocked(self, view, "PAUSED_PROVIDER_UNCERTAIN")
        self.assertEqual(1, len(self.calls()))
        self.assertEqual("retained partial source", (self.project / "effect.txt").read_text())
        run.resume_paused()
        self.assertEqual(1, len(self.calls()))
