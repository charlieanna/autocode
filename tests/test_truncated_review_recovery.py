"""Bounded recovery for token-truncated read-only review reports."""

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocode as runner
import autocode_operational_disposition as disposition
import autocode_stage_recovery as recovery
import autocode_support as support

from tests import test_subprocess as subprocess_test_support


class TruncatedReviewRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.run = self.root / ".autocode/runs/fixture"
        self.run.mkdir(parents=True)
        self.snapshot = {"revision": "source-revision", "head": "head", "files": {}}
        self.schema = self.run / "schemas/review.json"
        self.schema.parent.mkdir(parents=True)
        self.schema.write_text("{}")

    def attempt(self, stage="tester", ordinal=1, *, report_only=False):
        actual_stage = f"{stage}_report_repair" if report_only else stage
        base = self.run / "iterations/001" / f"{actual_stage}-{ordinal:02d}"
        base.parent.mkdir(parents=True, exist_ok=True)
        before = Path(str(base) + ".before.json")
        before.write_text(json.dumps(self.snapshot))
        events = Path(str(base) + ".jsonl")
        session, message = "ses_limit", f"msg_{ordinal}"
        events.write_text(
            "\n".join(
                json.dumps(row)
                for row in [
                    {"type": "step_start", "sessionID": session, "part": {"id": "p_start", "sessionID": session}},
                    {
                        "type": "text",
                        "sessionID": session,
                        "part": {
                            "id": "p_text",
                            "sessionID": session,
                            "messageID": message,
                            "text": '{"verdict":"PASS","checks":[...',
                        },
                    },
                    {
                        "type": "step_finish",
                        "sessionID": session,
                        "part": {
                            "id": "p_finish",
                            "sessionID": session,
                            "messageID": message,
                            "reason": "length",
                            "tokens": {"input": 12, "output": 7, "reasoning": 15, "cache": {"read": 2, "write": 0}},
                        },
                    },
                ]
            )
            + "\n"
        )
        record = {
            "role": "tester" if stage == "tester" else "completion",
            "stage": actual_stage,
            "iteration": 1,
            "started_at": "2026-10-01T00:00:00+00:00",
            "finished_at": "2026-10-01T00:00:02+00:00",
            "duration_seconds": 2,
            "exit_code": 0,
            "events": str(events),
            "output": str(base) + ".json",
            "schema": str(self.schema),
            "before_ref": str(before),
            "engine": "opencode",
            "processes": [],
            "supports_sessions": True,
            "source_revision": "source-revision",
            "contract_hash": "contract-hash",
        }
        if report_only:
            record.update(report_only=True, original_stage=stage)
        return record

    def state(self, record):
        return {
            "status": "RUNNING",
            "workspace": str(self.root),
            "next_stage": record.get("original_stage", record["stage"]),
            "iteration": 1,
            "active_seconds": 0,
            "active_stage": record,
            "settings": {"report_repair": {"max_attempts": 2}, "roles": {}},
            "goal_contract": {"hash": "contract-hash"},
            "stages": [],
            "history": [],
            "sessions": {},
        }

    def invoke_recovery(self, state, error=None):
        error = error or support.Paused("PAUSED_PROVIDER_UNCERTAIN", "Output token limit")

        def save(path, value):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))

        with (
            patch.object(support, "snapshot", return_value=self.snapshot) as source,
            patch.object(recovery.interventions, "pending", return_value=[]),
            patch.object(recovery.records, "write_json", side_effect=save),
        ):
            recovered = recovery.automatically_recover_truncated_review(state, self.run, self.root, error)
        if recovered:
            source.assert_called_once_with(self.root)
        return recovered

    def test_recovery_queues_report_only_repair_and_archives_usage_and_events(self):
        state = self.state(self.attempt())
        self.assertTrue(self.invoke_recovery(state))
        self.assertNotIn("active_stage", state)
        self.assertEqual(("RUNNING", "REPORT_REPAIR", "tester"), (state["status"], state["phase"], state["next_stage"]))
        pending = state["pending_report_repair"]
        original = pending["original"]
        self.assertTrue(original["truncated_output"])
        self.assertTrue(Path(original["events"]).is_file())
        self.assertEqual(22, original["metrics"]["provider_tokens"]["output_tokens"])
        self.assertEqual(0, original["metrics"]["completed_turns"])
        source = runner.repair_report_source(original)
        self.assertFalse(source["content"]["complete_report"])
        self.assertEqual('{"verdict":"PASS","checks":[...', source["content"]["partial_text"])

    def test_plan_reviewer_truncation_qualifies_for_report_only_repair(self):
        state = self.state(self.attempt("review_plan"))
        self.assertTrue(self.invoke_recovery(state))
        self.assertEqual(
            ("RUNNING", "REPORT_REPAIR", "review_plan"), (state["status"], state["phase"], state["next_stage"])
        )
        self.assertTrue(state["pending_report_repair"]["original"]["truncated_output"])
        self.assertTrue(Path(state["pending_report_repair"]["original"]["events"]).is_file())

    def test_report_only_retry_keeps_original_and_consumes_existing_bound(self):
        first = self.state(self.attempt())
        self.assertTrue(self.invoke_recovery(first))
        first["pending_report_repair"]["attempts"] = 1
        retry = self.attempt("tester", 1, report_only=True)
        first["active_stage"] = retry
        self.assertTrue(self.invoke_recovery(first))
        self.assertTrue(first["pending_report_repair"]["original"]["stage"] == "tester")
        self.assertTrue(first["pending_report_repair"]["latest_rejected"]["truncated_output"])
        self.assertEqual(1, first["pending_report_repair"]["attempts"])
        latest = runner.repair_report_source(first["pending_report_repair"]["latest_rejected"])
        self.assertEqual("truncated_provider_response", latest["format"])

    def test_exhausted_repair_limit_keeps_active_truncated_attempt_and_original(self):
        state = self.state(self.attempt())
        self.assertTrue(self.invoke_recovery(state))
        original_path = state["pending_report_repair"]["original"]["events"]
        state["pending_report_repair"]["attempts"] = 2
        state["active_stage"] = self.attempt("tester", 2, report_only=True)
        with self.assertRaisesRegex(support.Paused, "attempts exhausted"):
            self.invoke_recovery(state)
        self.assertEqual(original_path, state["pending_report_repair"]["original"]["events"])
        self.assertTrue(Path(original_path).is_file())
        self.assertEqual("tester_report_repair", state["active_stage"]["stage"])

    def test_changed_source_wrong_stage_and_non_truncation_do_not_recover(self):
        record = self.attempt("builder")
        state = self.state(record)
        self.assertFalse(self.invoke_recovery(state))
        self.assertIn("active_stage", state)
        record = self.attempt("tester", ordinal=2)
        state = self.state(record)
        changed = {**self.snapshot, "revision": "changed"}
        with patch.object(support, "snapshot", return_value=changed) as source:
            with patch.object(recovery.interventions, "pending", return_value=[]):
                self.assertFalse(
                    recovery.automatically_recover_truncated_review(
                        state, self.run, self.root, support.Paused("PAUSED_PROVIDER_UNCERTAIN", "Output token limit")
                    )
                )
        source.assert_called_once_with(self.root)
        record = self.attempt("tester", ordinal=3)
        Path(record["events"]).write_text("{}\n")
        state = self.state(record)
        self.assertFalse(self.invoke_recovery(state))

    def timed_out_repair(self):
        state = self.state(self.attempt("review_plan"))
        contract = {"task_id": "fixture", "revision": 1, "body": {}, "approval_status": "draft"}
        contract["hash"] = support.digest({key: contract[key] for key in ("task_id", "revision", "body")})
        state["goal_contract"] = contract
        state["active_stage"]["contract_hash"] = contract["hash"]
        state["sessions"] = {"task_planner": "retained-session"}
        self.assertTrue(self.invoke_recovery(state))
        state["pending_report_repair"]["attempts"] = 1
        repair = self.attempt("review_plan", report_only=True)
        Path(repair["events"]).write_text(json.dumps({"type": "thread.started", "thread_id": "repair"}) + "\n")
        repair.update(
            timed_out=True,
            exit_code=-15,
            contract_hash=contract["hash"],
            processes=[{"pid": 99999999, "birth_time": 1}],
        )
        state["active_stage"] = repair
        return state

    def recover_timeout(self, state, *, snapshot=None):
        with (
            patch.object(support, "snapshot", return_value=snapshot or self.snapshot),
            patch.object(recovery.interventions, "pending", return_value=[]),
            patch.object(recovery.processes, "live_processes", return_value=[]),
        ):
            return recovery.automatically_recover_report_repair_timeout(
                state, self.run, self.root, support.Paused("PAUSED_PROVIDER_TIMEOUT", "Stopped repair stage deadline")
            )

    def timed_out_edits_repair(self):
        """A rejected Requirements report whose bounded-edits repair stopped at its deadline.

        The opus-high-P5 Planner test (2026-11-16): the report was refused ("Assumption A1 supports
        an unknown requirement id"), its repair was offered the edits form and timed out under load.
        """
        import autocode_report_edits as report_edits

        schema = self.run / "schemas/v3-requirements_gather.json"
        schema.write_text(
            json.dumps(
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"summary": {"type": "string"}},
                    "required": ["summary"],
                }
            )
        )
        base = self.run / "iterations/001/requirements-gather-01"
        base.parent.mkdir(parents=True, exist_ok=True)
        files = {suffix: Path(str(base) + suffix) for suffix in (".json", ".jsonl", ".before.json", ".after.json")}
        files[".json"].write_text(json.dumps({"summary": "A1 supports R9"}))
        files[".jsonl"].write_text(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 3}}) + "\n")
        files[".before.json"].write_text(json.dumps(self.snapshot))
        files[".after.json"].write_text(json.dumps(self.snapshot))
        original = {
            "role": "requirements",
            "stage": "requirements_gather",
            "iteration": 1,
            "exit_code": 0,
            "events": str(files[".jsonl"]),
            "output": str(files[".json"]),
            "schema": str(schema),
            "before_ref": str(files[".before.json"]),
            "after_ref": str(files[".after.json"]),
            "supports_sessions": True,
            "source_revision": "source-revision",
            "rejected": True,
            "rejection_reason": "Assumption A1 supports an unknown requirement id",
        }
        source = {
            "path": original["output"],
            "sha256": support.file_hash(original["output"]),
            "format": "json",
            "content": {"summary": "A1 supports R9"},
        }
        offer = report_edits.prepare(schema, source, "requirements_gather")
        self.assertNotEqual(schema, offer, "the repair is offered the edits form")
        repair_base = self.run / "iterations/001/requirements-gather-report-repair-01"
        repair_events = Path(str(repair_base) + ".jsonl")
        repair_events.write_text(json.dumps({"type": "thread.started", "thread_id": "repair"}) + "\n")
        repair_before = Path(str(repair_base) + ".before.json")
        repair_before.write_text(json.dumps(self.snapshot))
        repair = {
            **{key: original[key] for key in ("role", "iteration", "supports_sessions", "source_revision")},
            "stage": "requirements_gather_report_repair",
            "original_stage": "requirements_gather",
            "report_only": True,
            "schema": str(offer),
            "events": str(repair_events),
            "output": str(repair_base) + ".json",
            "before_ref": str(repair_before),
            "started_at": "2026-11-16T00:00:00+00:00",
            "finished_at": "2026-11-16T00:01:32+00:00",
            "exit_code": -15,
            "timed_out": True,
            "timeout_kind": "idle",
            "processes": [{"pid": 99999999, "birth_time": 1}],
        }
        state = self.state(repair)
        state.pop("goal_contract")
        state["stages"] = [original]
        state["pending_report_repair"] = {
            "original": original,
            "attempts": 1,
            "contract_hash": None,
            "error": original["rejection_reason"],
            "pins": {
                path: support.file_hash(path)
                for path in (original[key] for key in ("events", "before_ref", "after_ref", "schema", "output"))
            },
        }
        return state

    def ended_repair(self, *events):
        """A read-only report repair whose provider exited 1 with no confirmed result (#4339)."""
        state = self.timed_out_repair()
        repair = state["active_stage"]
        repair.update(timed_out=False, exit_code=1)
        repair.pop("timeout_kind", None)
        Path(repair["events"]).write_text("".join(json.dumps(event) + "\n" for event in events))
        return state

    def recover_ended(self, state, *, snapshot=None):
        # Through the dispatch the runner uses for every stopped stage (autocode_recovery_dispatch "timeout").
        with (
            patch.object(support, "snapshot", return_value=snapshot or self.snapshot),
            patch.object(recovery.interventions, "pending", return_value=[]),
            patch.object(recovery.processes, "live_processes", return_value=[]),
        ):
            return recovery.automatically_recover_timed_out_stage(
                state,
                self.run,
                self.root,
                support.Paused(
                    "PAUSED_PROVIDER_UNCERTAIN", "its model provider ended the call without a confirmed result"
                ),
            )

    def test_a_read_only_repair_whose_provider_ended_the_call_is_retried_not_stranded(self):
        # Run 20261201-043827-agent-34f96f: the Tester's repair exited 1 on a wrapper bug and the run ended with
        # no action, after its build, proof and mutation check had all passed.
        for events in ([], [{"type": "thread.started", "thread_id": "r"}, {"type": "turn.failed"}]):
            with self.subTest(events=events):
                state = self.ended_repair(*events)
                self.assertTrue(self.recover_ended(state))
                self.assertNotIn("active_stage", state)
                self.assertEqual(("RUNNING", "REPORT_REPAIR"), (state["status"], state["phase"]))
                self.assertEqual("review_plan", state["next_stage"])
                # A repair that never started (no event) is refunded once, as a silent start always is.
                charged = 1 if events else 0
                self.assertEqual(charged, state["pending_report_repair"]["attempts"])

    def test_an_ended_repair_that_may_hold_a_result_or_changed_the_source_keeps_its_own_pause(self):
        started = {"type": "thread.started", "thread_id": "r"}
        cases = {
            "completed turn": ((started, {"type": "turn.completed"}), None),
            "source changed": ((started,), {**self.snapshot, "revision": "changed"}),
        }
        for name, (events, snapshot) in cases.items():
            with self.subTest(name):
                state = self.ended_repair(*events)
                retained = copy.deepcopy(state)
                self.assertFalse(self.recover_ended(state, snapshot=snapshot))
                self.assertEqual(retained, state)
        exhausted = self.ended_repair(started)
        exhausted["pending_report_repair"]["attempts"] = 2
        retained = copy.deepcopy(exhausted)
        self.assertFalse(self.recover_ended(exhausted), "a spent allowance is not retried")
        self.assertEqual(retained, exhausted)

    def test_a_timed_out_edits_repair_is_retried_not_held_for_a_person(self):
        state = self.timed_out_edits_repair()
        self.assertTrue(self.recover_timeout(state))
        self.assertNotIn("active_stage", state)
        self.assertEqual(
            ("RUNNING", "REPORT_REPAIR", "requirements_gather"), (state["status"], state["phase"], state["next_stage"])
        )
        self.assertEqual(1, state["pending_report_repair"]["attempts"], "the timed-out repair stays charged")

    def test_an_edits_schema_not_bound_to_the_rejected_report_is_still_held(self):
        for case in ("tampered", "other_report"):
            with self.subTest(case=case):
                state = self.timed_out_edits_repair()
                offer = Path(state["active_stage"]["schema"])
                if case == "tampered":
                    schema = json.loads(offer.read_text())
                    schema["properties"]["repair_report"]["anyOf"][1]["properties"]["summary"] = {"type": "number"}
                    offer.write_text(json.dumps(schema))
                else:
                    Path(state["pending_report_repair"]["original"]["output"]).write_text("{}")
                    state["pending_report_repair"]["pins"].pop(state["pending_report_repair"]["original"]["output"])
                retained = copy.deepcopy(state)
                with self.assertRaises(support.Paused) as stopped:
                    self.recover_timeout(state)
                self.assertEqual("PAUSED_RESOLVER_OPERATIONAL", stopped.exception.status)
                self.assertIn("stage bindings changed", str(stopped.exception))
                self.assertEqual(retained, state)

    def test_truncated_original_survives_report_repair_timeout_without_replay_or_refund(self):
        state = self.timed_out_repair()
        retained = copy.deepcopy(
            {key: state[key] for key in ("pending_report_repair", "sessions", "settings", "goal_contract")}
        )
        self.assertTrue(self.recover_timeout(state))
        self.assertEqual(retained, {key: state[key] for key in retained})
        self.assertNotIn("active_stage", state)
        self.assertEqual(
            ("RUNNING", "REPORT_REPAIR", "review_plan"), (state["status"], state["phase"], state["next_stage"])
        )
        self.assertEqual(1, sum(row["stage"] == "review_plan" for row in state["stages"]))
        self.assertEqual(1, sum(row["stage"] == "review_plan_report_repair" for row in state["stages"]))
        receipt = next(row for row in state["stages"] if row["stage"] == "resolver")["receipt"]
        self.assertEqual(1, receipt["evidence"]["repair_attempts_used"])
        for path, digest in retained["pending_report_repair"]["pins"].items():
            self.assertEqual(digest, support.file_hash(path))

    def test_truncated_timeout_recovery_retains_all_existing_admission_guards(self):
        for case in (
            "source",
            "pin",
            "stage",
            "role",
            "contract",
            "criteria",
            "exhausted",
            "incomplete",
            "builder",
            "marker",
        ):
            with self.subTest(case=case):
                # Each owned fixture includes the real truncation queue and pins.
                # No production run or retained incident evidence is modified.
                state = self.timed_out_repair()
                original = state["pending_report_repair"]["original"]
                snapshot = self.snapshot
                if case == "source":
                    snapshot = {**snapshot, "revision": "changed"}
                elif case == "pin":
                    state["pending_report_repair"]["pins"][original["events"]] = "changed"
                elif case == "stage":
                    state["active_stage"]["original_stage"] = "tester"
                elif case == "role":
                    state["active_stage"]["role"] = "other"
                elif case == "contract":
                    state["active_stage"]["contract_hash"] = "changed"
                elif case == "criteria":
                    state["active_stage"]["criteria_revision"] = "changed"
                elif case == "exhausted":
                    state["pending_report_repair"]["attempts"] = 2
                elif case == "incomplete":
                    path = Path(original["events"])
                    path.write_text(
                        json.dumps(
                            {
                                "type": "turn.failed",
                                "error": {"code": "incomplete_turn", "message": "Output token limit"},
                            }
                        )
                    )
                    state["pending_report_repair"]["pins"][str(path)] = support.file_hash(path)
                elif case == "builder":
                    original.update(stage="builder", role="builder")
                    state["active_stage"].update(
                        stage="builder_report_repair", original_stage="builder", role="builder"
                    )
                    state["next_stage"] = "builder"
                elif case == "marker":
                    original.pop("truncated_output")
                retained = copy.deepcopy(state)
                with self.assertRaises(support.Paused) as stopped:
                    self.recover_timeout(state, snapshot=snapshot)
                self.assertEqual("PAUSED_RESOLVER_OPERATIONAL", stopped.exception.status)
                self.assertEqual(retained, state)

    def test_silent_start_report_repair_timeout_refunds_once_and_lifts_first_event_budget(self):
        import autocode_role_launch as role_launch

        state = self.timed_out_repair()
        state["settings"]["budget_origins"] = {"idle_timeout_seconds": "runner_default"}
        state["pending_report_repair"]["attempts"] = 2
        Path(state["active_stage"]["events"]).write_text("")
        self.assertTrue(self.recover_timeout(state))
        self.assertEqual(1, state["pending_report_repair"]["attempts"])
        self.assertTrue(state["pending_report_repair"]["silent_start_retried"])
        watch = role_launch.launch_limits(state, "glm-5", "review_plan", "review_plan_report_repair", report_only=True)[
            3
        ]
        self.assertIsNone(watch["first_event_limit"])
        self.assertEqual(600, watch["idle_limit"])

        # A second zero-event timeout on an ordinary repair does not refund again.
        retry = self.attempt("review_plan", ordinal=2, report_only=True)
        Path(retry["events"]).write_text("")
        retry.update(
            timed_out=True,
            exit_code=-15,
            contract_hash=state["goal_contract"]["hash"],
            processes=[{"pid": 99999999, "birth_time": 1}],
        )
        state["pending_report_repair"]["attempts"] = 2
        state["active_stage"] = retry
        with self.assertRaises(support.Paused) as stopped:
            self.recover_timeout(state)
        self.assertEqual("PAUSED_RESOLVER_OPERATIONAL", stopped.exception.status)


class TruncatedReviewCliTests(unittest.TestCase):
    new_run_engine_args = ("--engine", "opencode")

    def setUp(self):
        subprocess_test_support.SubprocessFlow.setUp(self)
        source = Path(__file__).resolve().parents[1] / "tools" / "fake_opencode.py"
        provider = self.root / "fixture-bin" / "opencode"
        shutil.copy2(source, provider)
        provider.chmod(0o755)
        from .opencode_fixture_cli import entrypoint

        self.entry = entrypoint(self.entry)
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"

    launch = subprocess_test_support.SubprocessFlow.launch
    saved = subprocess_test_support.SubprocessFlow.saved

    def test_cli_repairs_truncated_validator_report_without_replaying_checks(self):
        self.env["AUTOCODE_FIXTURE_TRUNCATE_STAGE"] = "tester"
        self.launch(["Build a greeting tool", "--chat"], 0, answers="CLI\nyes\n")
        _, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual(1, sum(row["stage"] == "tester" for row in state["stages"]))
        self.assertEqual(1, sum(row["stage"] == "tester_report_repair" for row in state["stages"]))
        original = next(row for row in state["stages"] if row["stage"] == "tester")
        repair = next(row for row in state["stages"] if row["stage"] == "tester_report_repair")
        self.assertTrue(original["truncated_output"])
        self.assertEqual(0, original["metrics"]["completed_turns"])
        self.assertGreater(original["metrics"]["provider_tokens"]["output_tokens"], 0)
        self.assertEqual(original["events"], repair["applied_original_events"])
        self.assertFalse(any(event.get("type") == "tool_use" for event in support.events(repair["events"])))
        self.assertEqual("accepted", state["report_repair_history"][-1]["result"])

    def test_cli_repairs_truncated_plan_review_instead_of_asking_for_a_model(self):
        self.env["AUTOCODE_FIXTURE_TRUNCATE_STAGE"] = "review_plan"
        self.launch(["Build a greeting tool", "--chat", "--joint-planning"], 0, answers="CLI\nyes\n")
        _, state = self.saved()
        stages = [row["stage"] for row in state["stages"]]
        self.assertIn("review_plan_report_repair", stages, stages)
        original = next(row for row in state["stages"] if row["stage"] == "review_plan")
        self.assertTrue(original["truncated_output"])
        self.assertEqual("accepted", state["report_repair_history"][-1]["result"])
        self.assertFalse(any(str(q.get("id", "")).startswith("route-") for q in state.get("pending_questions", [])))


class TruncatedRepairTimeoutCliTests(unittest.TestCase):
    """Real Linux CLI/process cleanup; only provider output and a stopped deadline are injected."""

    setUp = subprocess_test_support.SubprocessFlow.setUp

    PROVIDER = r"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

report, runtime, delegate, probe, mode, sandbox = map(str, sys.argv[1:])
report, probe = Path(report), Path(probe)
prompt = sys.stdin.read()
data = json.loads(prompt.split('CURRENT HANDOFF DATA\n', 1)[1])
repairing = bool(data.get('report_repair'))
stage = data['original']['stage'] if repairing else data['stage']
rows = [json.loads(line) for line in probe.read_text().splitlines()] if probe.exists() else []
prior_repairs = sum(row.get('stage') == stage and row.get('repairing') for row in rows)
row = {'stage': stage, 'repairing': repairing, 'sandbox': sandbox}
if repairing:
    run_dir = Path(data['state_file']).parent  # Public handoff path; never read state.json.
    response = subprocess.run(
        [sys.executable, runtime, '--status', '--workspace', str(Path.cwd()), '--run-dir', str(run_dir)],
        capture_output=True, text=True, check=True,
    )
    public = json.loads(response.stdout)
    row.update(
        settings_sha256=hashlib.sha256(json.dumps(public['settings'], sort_keys=True).encode()).hexdigest(),
        approved=public['view'].get('approved_contract') is not None,
        source_sha256=data['original']['source_revision'],
        original_events_sha256=data['rejected_report']['sha256'],
        attempts=[{key: attempt.get(key) for key in ('stage', 'timed_out', 'tokens', 'active')}
                  for attempt in public['view']['usage']['accounting']['attempts']],
    )
with probe.open('a') as output:
    output.write(json.dumps(row) + '\n')
if stage == 'review_plan' and repairing and (mode == 'all' or prior_repairs == 0):
    assert sandbox == 'read-only'
    print(json.dumps({'type': 'thread.started', 'thread_id': 'stopped-repair'}), flush=True)
    print(json.dumps({'type': 'usage.partial', 'usage': {'input_tokens': 7, 'output_tokens': 3}}), flush=True)
    print(json.dumps({'type': 'fixture.stopped_repair_deadline'}), flush=True)
    raise SystemExit(0)  # No report or terminal response; the bootstrap injects the stopped timeout.
if stage == 'review_plan' and repairing:
    report.write_bytes(probe.with_suffix('.original-report.json').read_bytes())
    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 11, 'output_tokens': 5}}), flush=True)
    raise SystemExit(0)
result = subprocess.run(
    [sys.executable, delegate, 'exec', '-', '--json', '-o', str(report)],
    input=prompt, capture_output=True, text=True, check=True,
)
if stage == 'review_plan':
    probe.with_suffix('.original-report.json').write_bytes(report.read_bytes())
    report.unlink()
    print(json.dumps({'type': 'thread.started', 'thread_id': 'length-limited-review'}), flush=True)
    print(json.dumps({'type': 'turn.failed', 'error': {
        'code': 'output_token_limit', 'message': 'Fixture output token limit after 32000 output tokens'},
        'usage': {'input_tokens': 100, 'output_tokens': 32000}}), flush=True)
else:
    sys.stdout.write(result.stdout)
"""

    BOOTSTRAP = r"""
import json
import runpy
import sys
from pathlib import Path

runtime = Path(sys.argv.pop(1))
sys.path.insert(0, str(runtime.parent))
import autocode_process as processes
original = processes.wait_for_stage

def stopped_deadline(child, timeout, checkpoint, **kwargs):
    owned = []
    def retain(rows):
        owned[:] = rows
        checkpoint(rows)
    code, timed_out = original(child, timeout, retain, **kwargs)
    activity = kwargs.get('activity')
    rows = [json.loads(line) for line in activity.path.read_text().splitlines()] if activity else []
    if any(row.get('type') == 'fixture.stopped_repair_deadline' for row in rows):
        assert child.poll() is not None and not processes.live_processes(owned), 'Real cleanup must precede fault'
        assert not timed_out, 'Do not hide an unexpected real deadline'
        activity.timeout = {'kind': 'stage', 'reason': 'Injected stopped report-repair stage deadline'}
        return code, True
    return code, timed_out

processes.wait_for_stage = stopped_deadline
sys.argv[0] = str(runtime)
runpy.run_path(str(runtime), run_name='__main__')
"""

    def start_fixture(self, mode):
        from autocode_taskrun import TaskRun

        source = Path(__file__).resolve().parents[1] / "tools"
        provider, bootstrap = self.root / "provider.py", self.root / "stopped-deadline-cli.py"
        provider.write_text(self.PROVIDER)
        bootstrap.write_text(self.BOOTSTRAP)
        self.probe = self.root / "observations.jsonl"
        config_root = self.root / "provider-config"
        config = config_root / "autocode/providers/truncated_timeout_fixture.toml"
        config.parent.mkdir(parents=True)
        command = [
            sys.executable,
            str(provider),
            "{report}",
            str(source / "autocode.py"),
            str(source / "live_fixture_provider.py"),
            str(self.probe),
            mode,
            "{sandbox}",
        ]
        roles = ("task_planner", "builder", "tester", "completion", "planner", "plan_reviewer")
        config.write_text(
            'name = "truncated_timeout_fixture"\noutput = "report_file"\nprompt = "stdin"\ncommand = '
            + json.dumps(command)
            + "\nmodels = "
            + json.dumps(["fixture/" + role for role in roles])
            + "\n[roles]\n"
            + "\n".join(role + ' = { model = "fixture/' + role + '", effort = "medium" }' for role in roles)
            + "\n"
        )
        from .test_taskrun import BRIEF

        return TaskRun.start(
            self.project,
            BRIEF,
            command=[sys.executable, str(bootstrap), str(source / "autocode.py")],
            options=(
                "--provider",
                "truncated_timeout_fixture",
                "--no-auto-select",
                "--joint-planning",
                "--evidence-provenance",
                "fake",
            ),
            env={**self.env, "XDG_CONFIG_HOME": str(config_root)},
            timeout=180,
            cwd=self.root,
        )

    def assert_bound_attempts(self, run):
        view = run.status()
        rows = [json.loads(line) for line in self.probe.read_text().splitlines()]
        originals = [row for row in rows if row["stage"] == "review_plan" and not row["repairing"]]
        repairs = [row for row in rows if row["stage"] == "review_plan" and row["repairing"]]
        self.assertEqual(1, len(originals), rows)
        self.assertEqual(2, len(repairs), (rows, view["status"], view["stop_reason"]))
        self.assertEqual(repairs[0]["settings_sha256"], repairs[1]["settings_sha256"])
        self.assertEqual(repairs[0]["source_sha256"], repairs[1]["source_sha256"])
        self.assertEqual(repairs[0]["original_events_sha256"], repairs[1]["original_events_sha256"])
        self.assertTrue(all(row["sandbox"] == "read-only" and not row["approved"] for row in repairs))
        retained = [
            row for row in repairs[1]["attempts"] if row["stage"] == "review_plan_report_repair" and row["timed_out"]
        ]
        self.assertEqual(1, len(retained), repairs[1])
        self.assertEqual((7, 3), (retained[0]["tokens"]["input_tokens"], retained[0]["tokens"]["output_tokens"]))
        self.assertFalse(retained[0]["active"])
        self.assertFalse(any(row["stage"] == "builder" for row in rows))
        self.assertFalse(view["done"])
        self.assertIsNone(view.get("approved_contract"))
        self.assertEqual([], view["approvals"])
        return view

    def test_cli_retries_only_remaining_repair_after_truncated_review_and_stopped_timeout(self):
        run = self.start_fixture("first")
        view = self.assert_bound_attempts(run)
        self.assertEqual("approve_plan", view["needs"]["kind"], view)
        attempts = view["usage"]["accounting"]["attempts"]
        self.assertEqual(2, sum(row["stage"] == "review_plan_report_repair" for row in attempts))
        self.assertEqual(1, sum(row["stage"] == "review_plan" for row in attempts))

    def test_cli_second_stopped_timeout_exhausts_bound_without_a_third_repair(self):
        run = self.start_fixture("all")
        view = self.assert_bound_attempts(run)
        self.assertEqual("PAUSED_RESOLVER_OPERATIONAL", view["status"], view)
        # The person sees which step stopped and why, never the repair machinery's own account of it.
        self.assertEqual(
            "The Plan Reviewer step stopped: its report could not be accepted, even after repair. "
            + disposition.MESSAGE,
            view["stop_reason"],
        )
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        self.assertIsNone(view["chat"]["input"])
        attempts = view["usage"]["accounting"]["attempts"]
        self.assertEqual(2, sum(row["stage"] == "review_plan_report_repair" for row in attempts))

    def public_call(self, run, *args):
        import subprocess

        return subprocess.run(
            [*run.command, *args, "--workspace", str(self.project), "--run-dir", str(run.run_dir)],
            cwd=run.cwd,
            env=run.env,
            capture_output=True,
            text=True,
            timeout=40,
        )

    def public_body(self, run):
        result = self.public_call(run, "--status")
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    def stopped_planning_hold(self):
        run = self.start_fixture("all")
        held = self.assert_bound_attempts(run)
        self.assertEqual("PAUSED_RESOLVER_OPERATIONAL", held["status"], held["stop_reason"])
        self.assertIsNone(held["needs"])
        self.assertIsNone(held["information_review"])
        # The product offers no machinery question. The explicit operator CLI
        # can still reconcile the exact stopped attempt named in public status.
        active = self.public_body(run)["active_stage"]
        attempts = [row for row in held["usage"]["accounting"]["attempts"] if row["events"] == active["events"]]
        self.assertEqual(1, len(attempts), held)
        attempt = attempts[0]
        self.assertFalse(attempt["active"])
        self.assertTrue(attempt["timed_out"])
        self.assertEqual("review_plan_report_repair", attempt["stage"])
        action = {"attempt_id": attempt["attempt_id"], "args": ["--abandon-stage", attempt["attempt_id"]]}
        return run, action

    def test_cli_explicit_abandon_reconciles_stopped_planning_hold_without_dispatch_or_refund(self):
        run, action = self.stopped_planning_hold()
        before = self.public_body(run)
        active = before["active_stage"]
        events = Path(active["events"]).read_bytes()
        observed = self.probe.read_bytes()
        result = self.public_call(run, *action["args"])
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("No agent launched", result.stdout)
        after = self.public_body(run)
        view = after["view"]
        self.assertEqual("PAUSED_STAGE_ABANDONED", view["status"], view["stop_reason"])
        self.assertIsNone(after["active_stage"])
        self.assertIsNone(view["needs"])
        self.assertIsNone(view["next_command"])
        self.assertIsNone(view["chat"]["input"])
        self.assertEqual(before["settings"], after["settings"])
        self.assertEqual(before["view"]["planning_depth"], view["planning_depth"])
        self.assertEqual(observed, self.probe.read_bytes(), "Abandonment must not dispatch any provider")
        self.assertIsNone(view.get("approved_contract"))
        self.assertEqual([], view["approvals"])
        for key, quantity in before["view"]["usage"]["accounting"]["tokens"].items():
            self.assertEqual(quantity["known"], view["usage"]["accounting"]["tokens"][key]["known"], key)
        repairs = [
            row for row in view["usage"]["accounting"]["attempts"] if row["stage"] == "review_plan_report_repair"
        ]
        self.assertEqual(2, len(repairs), "Both charged report-only attempts must remain retained")
        archived = next(row for row in repairs if row["attempt_id"] == action["attempt_id"])
        self.assertFalse(archived["active"])
        self.assertTrue(archived["interrupted"])
        self.assertEqual(events, Path(archived["events"]).read_bytes())
        # The same selector is stale after successful abandonment: it cannot
        # rearchive evidence, resume work or manufacture a fresh attempt.
        stale = self.public_call(run, *action["args"])
        self.assertEqual(2, stale.returncode)
        self.assertIn(disposition.MESSAGE, stale.stdout + stale.stderr)
        self.assertEqual(observed, self.probe.read_bytes())
        self.assertEqual("PAUSED_STAGE_ABANDONED", run.status()["status"])

    def test_cli_wrong_abandon_selector_keeps_planning_attempt_and_authority(self):
        run, action = self.stopped_planning_hold()
        before = self.public_body(run)
        observed = self.probe.read_bytes()
        for selector in ("001/another-repair", "../plan-challenge-report-repair-02"):
            with self.subTest(selector=selector):
                rejected = self.public_call(run, "--abandon-stage", selector)
                self.assertEqual(2, rejected.returncode)
                self.assertIn("must match the active attempt_id", rejected.stdout + rejected.stderr)
                after = self.public_body(run)
                self.assertEqual(before["active_stage"], after["active_stage"])
                self.assertEqual(before["settings"], after["settings"])
                self.assertEqual(before["view"]["planning_depth"], after["view"]["planning_depth"])
                self.assertEqual("PAUSED_RESOLVER_OPERATIONAL", after["view"]["status"])
                self.assertIsNone(after["view"]["information_review"])
                self.assertEqual(observed, self.probe.read_bytes())
        accepted = self.public_call(run, *action["args"])
        self.assertEqual(0, accepted.returncode, accepted.stdout + accepted.stderr)


if __name__ == "__main__":
    unittest.main()
