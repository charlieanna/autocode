"""Regression tests for routing execution-required Tester rejections to a fresh tester retry."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import autocode_agent_context as agent_context
import autocode_execution_rejection_retry as execution_rejection_retry
import autocode_goals as goals
import autocode_receipt_auth as receipt_auth
import autocode_rejection_route as rejection_route
import autocode_repair_triage as repair_triage
import autocode_report_repair_queue as report_repair_queue
import autocode_run_records as run_records
import autocode_tester_probes as tester_probes
import autocode_util as util
from goal_fixtures import body as fixture_body

PROBE_ERROR_TEXT = "Tester PASS without a probe: C1. Each cites only approved required commands..."


def _approved_contract() -> tuple[dict, dict]:
    plan_body = fixture_body(questions=False)
    contract = {
        "task_id": "task-1",
        "revision": 1,
        "body": plan_body,
    }
    contract["hash"] = util.digest({k: contract[k] for k in ("task_id", "revision", "body")})
    tok = goals.token(contract)
    approval_ev = {"kind": "goal_approval", "token": tok, "actor": "user_cli", "at": "2026-11-14T09:59:00Z"}
    contract.update(
        approval_status="approved",
        approval_event=approval_ev,
        origin="planner",
        created_at="2026-11-14T09:58:00Z",
    )
    return contract, approval_ev


class ProbeRejectionRetryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.run_dir = self.root / ".autocode" / "runs" / "run-1"
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def _state(self, *, next_stage: str = "tester") -> dict:
        contract, approval_ev = _approved_contract()
        state = {
            "version": 3,
            "task_id": "task-1",
            "workspace": str(self.root),
            "run_dir": str(self.run_dir),
            "status": "RUNNING",
            "phase": "EXECUTING",
            "next_stage": next_stage,
            "iteration": 1,
            "source_revision": "r1",
            "goal_contract": contract,
            "current_task": {
                "id": "T1",
                "contract_hash": contract["hash"],
                "contract_revision": 1,
                "kind": "implement",
            },
            "settings": {
                "engine": "opencode",
                "report_repair": {"max_attempts": 2},
                "roles": {
                    "tester": {"model": "claude-sonnet-4-6", "reasoning_effort": "high"},
                    "resolver": {"model": "claude-sonnet-4-6", "reasoning_effort": "high"},
                },
            },
            "stages": [],
            "history": [],
            "user_events": [approval_ev],
            "sessions": {},
        }
        self.assertTrue(goals.approved(state))
        return state

    def _record(self, *, stage: str = "tester") -> dict:
        events_path = self.run_dir / f"{stage}.events.jsonl"
        lines = [
            {"type": "thread.started", "thread_id": f"sess-{stage}"},
            {
                "type": "item.completed",
                "item": {
                    "id": "item_1",
                    "type": "command_execution",
                    "command": "pytest -q",
                    "exit_code": 0,
                },
            },
            {"type": "turn.completed"},
        ]
        events_path.write_text("\n".join(json.dumps(row) for row in lines) + "\n")
        output_path = self.run_dir / f"{stage}.json"
        output_path.write_text("{}")
        schema_path = self.run_dir / f"{stage}.schema.json"
        schema_path.write_text('{"type": "object"}')
        return {
            "role": "tester",
            "stage": stage,
            "iteration": 1,
            "exit_code": 0,
            "source_revision": "r1",
            "events": str(events_path),
            "output": str(output_path),
            "schema": str(schema_path),
        }

    def test_ac1_probe_rejection_routes_to_fresh_tester_retry(self):
        for stage in ("tester", "review_checkpoint"):
            with self.subTest(stage=stage):
                state = self._state(next_stage=stage)
                contract_hash = state["goal_contract"]["hash"]
                record = self._record(stage=stage)
                error = tester_probes.ProbeEvidenceRequired(PROBE_ERROR_TEXT)
                asked: list = []

                routed = rejection_route.reroute(state, record, error, asked.append)

                self.assertTrue(routed)
                self.assertEqual([], asked)
                self.assertEqual("RUNNING", state["status"])
                self.assertEqual("EXECUTING", state["phase"])
                self.assertEqual(stage, state["next_stage"])
                self.assertIn("Tester PASS without a probe: C1", state.get("next_action", ""))
                self.assertIn(PROBE_ERROR_TEXT, state.get("next_action", ""))
                self.assertNotIn("resolve_repair_request", state)
                self.assertNotIn("pending_report_repair", state)
                history = state.get("resolve_repair_history") or []
                self.assertEqual(1, len(history))
                entry = history[0]
                self.assertEqual("missing_execution", entry.get("kind"))
                self.assertEqual(stage, entry.get("stage"))
                self.assertEqual("r1", entry.get("source_revision"))
                self.assertEqual(contract_hash, entry.get("contract_hash"))

    def test_ac2_schema_rejection_keeps_report_repair(self):
        state = self._state(next_stage="tester")
        record = self._record(stage="tester")
        error = ValueError("Criterion evidence references a missing executed event: item_9")
        asked: list = []

        self.assertEqual("report_defect", repair_triage.classify_rejection(state, record, error))
        routed = rejection_route.reroute(state, record, error, asked.append)
        queued = report_repair_queue.queue(state, record, error, completed=lambda: True)

        self.assertFalse(routed)
        self.assertEqual([], asked)
        self.assertTrue(queued)
        self.assertEqual("tester", state["next_stage"])
        self.assertNotIn("resolve_repair_request", state)
        pending = state.get("pending_report_repair")
        self.assertIsInstance(pending, dict)
        self.assertEqual("tester", pending["original"]["stage"])
        self.assertIn("missing executed event: item_9", pending["original_error"])

    def test_ac3_retry_refused_when_rerun_already_used(self):
        state = self._state(next_stage="tester")
        contract_hash = state["goal_contract"]["hash"]
        prior_entry = {
            "kind": "missing_execution",
            "stage": "tester",
            "source_revision": "r1",
            "contract_hash": contract_hash,
        }
        state["resolve_repair_history"] = [copy.deepcopy(prior_entry)]
        before = copy.deepcopy(state)
        record = self._record(stage="tester")
        error = tester_probes.ProbeEvidenceRequired(PROBE_ERROR_TEXT)
        asked: list = []

        routed = rejection_route.reroute(state, record, error, asked.append)

        self.assertFalse(routed)
        self.assertEqual([], asked)
        self.assertEqual("tester", state["next_stage"])
        self.assertNotIn("resolve_repair_request", state)
        self.assertNotIn("pending_report_repair", state)
        self.assertEqual([prior_entry], state["resolve_repair_history"])
        self.assertEqual(before, state)

    def test_queue_tester_rerun_guards_leave_state_unchanged(self):
        cases = []
        base_record = self._record(stage="tester")
        cases.append(("applied stop", {"applied_interventions": [{"kind": "stop"}]}, {}))
        cases.append(("old state version", {"version": 2}, {}))
        cases.append(("no current task", {"current_task": {}}, {}))
        record_variants = {
            "report_only": dict(base_record, report_only=True),
            "failed exit": dict(base_record, exit_code=1),
            "timed out": dict(base_record, timed_out=True),
            "interrupted": dict(base_record, interrupted=True),
            "no revision": dict(base_record, source_revision=None),
            "builder stage": dict(base_record, stage="builder"),
        }
        for label in ("report_only", "failed exit", "timed out", "interrupted", "no revision", "builder stage"):
            cases.append((label, {}, record_variants[label]))
        operator_state = {
            "stages": [{"stage": "tester", "failure_key": "fk-1"}],
            "failure_retry_authorizations": [{"failure_key": "fk-1"}],
        }
        cases.append(("operator retried", operator_state, {}))
        for label, state_extra, record_extra in cases:
            with self.subTest(case=label):
                state = self._state()
                state.update(copy.deepcopy(state_extra))
                record = copy.deepcopy(self._record(stage=record_extra.get("stage", "tester")))
                record.update(copy.deepcopy(record_extra))
                before = copy.deepcopy(state)
                error = tester_probes.ProbeEvidenceRequired(PROBE_ERROR_TEXT)

                self.assertFalse(execution_rejection_retry.queue_tester_rerun(state, record, error))
                self.assertEqual(before, state)
                self.assertNotIn("resolve_repair_history", state)

    def test_agent_help_before_one_independent_evidence_retry(self):
        from tests.test_agent_context import _init_git

        _init_git(self.root)
        for stage in ("tester", "review_checkpoint"):
            with self.subTest(stage=stage):
                state = self._state(next_stage=stage)
                state["settings"]["agent_integration"] = True
                self.assertFalse(agent_context.offer_assistance(state, "m", self.root))
                record = self._record(stage=stage)
                record["source_revision"] = util.snapshot(self.root)["revision"]
                error = receipt_auth.CaptureExecutionRequired("Run capture as its own Bash command")
                self.assertTrue(execution_rejection_retry.queue_tester_rerun(state, record, error))
                self.assertTrue(agent_context.offer_assistance(state, "m", self.root))
                need = agent_context.assistance_need(state)
                self.assertEqual("outer_agent", need["audience"])
                self.assertEqual(stage, need["stage"])
                self.assertEqual(str(error), need["reason"])
                advice = "Use a separate call for each capture."
                token, revision = need["resolver_token"], need["source_revision"]
                with self.assertRaises(ValueError):
                    agent_context.answer_assistance(state, ["assist=ask-human: Should I retry?"], token, revision)
                agent_context.answer_assistance(state, ["assist=" + advice], token, revision)
                self.assertEqual("RUNNING", state["status"])
                self.assertEqual(stage, state["next_stage"])
                self.assertEqual(advice, agent_context.for_stage(state, stage))
                self.assertIsNone(agent_context.for_stage(state, "builder"))
                self.assertFalse(agent_context.offer_assistance(state, "m", self.root))
                self.assertFalse(execution_rejection_retry.queue_tester_rerun(state, record, error))
                self.assertEqual(1, len(state["resolve_repair_history"]))

    def test_capture_execution_required_routes_to_fresh_tester_retry_despite_exploratory_failure(self):
        # Compound/filtered capture rejections cannot be fixed by tools-off report repair, and an
        # unrelated nonzero exploratory command in the same attempt must not send the Builder back.
        for stage in ("tester", "review_checkpoint"):
            with self.subTest(stage=stage):
                state = self._state(next_stage=stage)
                record = self._record(stage=stage)
                events = [
                    {"type": "thread.started", "thread_id": f"sess-{stage}"},
                    {
                        "type": "item.completed",
                        "item": {
                            "id": "item_1",
                            "type": "command_execution",
                            "command": "python3 -c 'raise ValueError()'",
                            "exit_code": 1,
                        },
                    },
                    {"type": "turn.completed"},
                ]
                Path(record["events"]).write_text("\n".join(json.dumps(row) for row in events) + "\n")
                error = receipt_auth.CaptureExecutionRequired(
                    "No independently executed Validator tool event matches receipt; Run capture as its own Bash command"
                )
                asked: list = []

                self.assertEqual("missing_execution", repair_triage.classify_rejection(state, record, error))
                self.assertFalse(report_repair_queue.queue(state, record, error, completed=lambda: True))
                self.assertTrue(rejection_route.reroute(state, record, error, asked.append))
                self.assertEqual([], asked)
                self.assertEqual("RUNNING", state["status"])
                self.assertEqual("EXECUTING", state["phase"])
                self.assertEqual(stage, state["next_stage"])
                self.assertNotIn("pending_report_repair", state)
                self.assertIn("Run capture as its own Bash command", state.get("next_action", ""))

    def test_deferred_review_checkpoint_blocker_unwraps_inner_report_for_queue_resolution(self):
        from unittest import mock

        for repair in (False, True):
            for origin_stage, inner_key, expected_source_report in (
                ("review_completion", "decision", False),
                ("tester", "validation", True),
            ):
                with self.subTest(repair=repair, origin_stage=origin_stage):
                    state = self._state(next_stage="review_checkpoint")
                    state["task"] = "Fix pager bug"
                    contract = state["goal_contract"]
                    output = self.run_dir / f"checkpoint-{origin_stage}-{repair}.json"
                    inner = {
                        "contract_revision": contract["revision"],
                        "contract_hash": contract["hash"],
                        "task_id": state["current_task"]["id"],
                        "status": "BLOCKED",
                        "acceptance_criteria": [],
                    }
                    wrapped = {
                        "consult_sol": {"requested": False, "question": "", "reason": ""},
                        "validation": inner if inner_key == "validation" else {"verdict": "BLOCKED"},
                        "decision": inner if inner_key == "decision" else {"status": "BLOCKED"},
                    }
                    output.write_text(json.dumps(wrapped))
                    stage_row = {
                        "stage": "review_checkpoint_report_repair" if repair else "review_checkpoint",
                        **({"original_stage": "review_checkpoint", "report_only": True} if repair else {}),
                        "output": str(output),
                        "source_revision": "r1",
                        "exit_code": 0,
                        "rejected": False,
                    }
                    state["stages"] = [stage_row]
                    state["status"] = "RESOLVER_PENDING"
                    state[run_records.resolver_human.PRIVATE] = {
                        "version": 1,
                        "scope": "blocker",
                        "origin": {"stage": origin_stage, "output": str(output)},
                        "request": {"kind": "contradiction", "decision_needed": "x", "impact": "y"},
                    }
                    captured = {}

                    def fake_queue(st, value, source, *, source_stage, source_report):
                        captured.update(
                            value=value, source=source, source_stage=source_stage, source_report=source_report
                        )
                        st["next_stage"] = "resolve"
                        st["resolution_request"] = {"id": "res-1"}

                    def fake_evaluate(st):
                        st.setdefault("resolver", {})["human_disposition"] = {
                            "disposition": "defer",
                            "reason": "needs diagnosis",
                        }
                        return "defer"

                    with (
                        mock.patch.object(run_records.resolver_human, "evaluate", side_effect=fake_evaluate),
                        mock.patch.object(run_records.autopilot, "queue_resolution", side_effect=fake_queue),
                    ):
                        run_records.normalize_human_boundary(state, self.run_dir)

                    self.assertEqual(inner, captured["value"])
                    self.assertEqual(origin_stage, captured["source_stage"])
                    self.assertEqual(expected_source_report, captured["source_report"])
                    self.assertEqual("RUNNING", state["status"])
                    self.assertEqual("RESOLVING", state["phase"])

    def test_cited_failed_check_routes_to_tester_rerun_never_builder_and_redundant_failure_uses_report_repair(self):
        # Part A: An unestablished failed check cited by a Tester PASS report must route to Tester rerun, NEVER Builder.
        for stage in ("tester", "review_checkpoint"):
            with self.subTest(stage=stage):
                state = self._state(next_stage=stage)
                record = self._record(stage=stage)
                events = [
                    {"type": "thread.started", "thread_id": f"sess-{stage}"},
                    {
                        "type": "item.completed",
                        "item": {"id": "item_1", "type": "command_execution", "command": "false", "exit_code": 1},
                    },
                    {"type": "turn.completed"},
                ]
                Path(record["events"]).write_text("\n".join(json.dumps(row) for row in events) + "\n")
                sole_failed_report = {
                    "checks": [{"command": "false", "exit_code": 1, "evidence_ref": "event:item_1"}],
                    "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": ["event:item_1"]}],
                }
                with self.assertRaises(util.ExecutionEvidenceRequired) as caught:
                    report_repair_queue.require_executed_passes(sole_failed_report, passing_claim=True)
                self.assertEqual("missing_execution", repair_triage.classify_rejection(state, record, caught.exception))
                self.assertTrue(rejection_route.reroute(state, record, caught.exception, lambda _x: None))
                self.assertEqual(stage, state["next_stage"])
                self.assertNotEqual("builder", state["next_stage"])

        # Part B: When every non-FAIL row citing a failed check ALSO cites a passing check, raise plain ValueError
        # so bounded report-only repair drops the redundant failed check without re-running a 45-min Tester stage.
        redundant_report = {
            "checks": [
                {"command": "false", "exit_code": 1, "evidence_ref": "event:item_1"},
                {"command": "pytest -q", "exit_code": 0, "evidence_ref": "event:item_2"},
            ],
            "criterion_results": [
                {"id": "C1", "status": "PASS", "evidence_refs": ["event:item_1", "event:item_2"]},
            ],
            "milestone_results": [
                {"milestone_id": "M1", "status": "PASS", "evidence_refs": ["event:item_1", "event:item_2"]},
            ],
        }
        with self.assertRaises(ValueError) as repairable:
            report_repair_queue.require_executed_passes(redundant_report, passing_claim=True)
        self.assertIs(ValueError, type(repairable.exception))
        state = self._state(next_stage="tester")
        record = self._record(stage="tester")
        self.assertEqual("report_defect", repair_triage.classify_rejection(state, record, repairable.exception))
        self.assertFalse(rejection_route.reroute(state, record, repairable.exception, lambda _x: None))
        self.assertTrue(report_repair_queue.queue(state, record, repairable.exception, completed=lambda: True))


if __name__ == "__main__":
    unittest.main()
