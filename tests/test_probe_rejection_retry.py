"""Regression tests for routing execution-required Tester rejections to a fresh tester retry."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import autocode_execution_rejection_retry as execution_rejection_retry
import autocode_goals as goals
import autocode_rejection_route as rejection_route
import autocode_repair_triage as repair_triage
import autocode_report_repair_queue as report_repair_queue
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


if __name__ == "__main__":
    unittest.main()
