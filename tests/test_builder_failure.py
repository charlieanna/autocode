"""A Builder failure's classification has its own budget per milestone (#686).

Since #660 each Builder failure of unknown cause goes to the Investigator before it is retried.
Those calls counted against the run's three stuck investigations, so a multi-turn conversation
paused at PAUSED_BUILDER_CLASSIFICATION after about three Builder failures over its whole life,
each of them classified and acted on. Now a milestone may have as many failures classified as its
retry lane takes, and classifications and stuck investigations no longer spend each other's budget.
"""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_builder_failure as builder_failure
import autocode_builder_policy as policy
import autocode_decision_routes as decision_routes
import autocode_resolver_recovery as resolver_recovery
import autocode_stuck_job as stuck
import autocode_support as support
import autocode_util as util
import autopilot


def run_state(workspace, *, contract="C1", milestone="M1", **settings):
    return {
        "version": 3,
        "workspace": str(workspace),
        "status": "RUNNING",
        "phase": "EXECUTING",
        "next_stage": "builder",
        "stages": [],
        "current_task": {"id": "T1", "milestone_id": milestone},
        "goal_contract": {"hash": contract, "revision": 1},
        "settings": settings,
    }


class BudgetTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        (self.root / "workspace").mkdir()
        self.failures = 0

    def failure(self, state):
        """A new Builder failure: its own output file, so its own failure identity."""
        self.failures += 1
        output = self.root / f"builder-{self.failures}.json"
        output.write_text(f'{{"attempt": {self.failures}}}\n')
        return builder_failure.evidence(state, {"output": str(output), "source_revision": "source-1"})

    def classify(self, state):
        queued = builder_failure.queue(state, self.failure(state), "Unknown failure", enabled=True)
        if queued:
            state["stuck_investigations"][-1]["outcome"] = "classified"
            state.update(status="RUNNING", phase="EXECUTING", next_stage="builder")
            state.pop("stuck_investigation")
        return queued

    def test_failure_classification_rechecks_source_with_the_injected_reader(self):
        workspace = self.root / "workspace"
        state = run_state(workspace)
        request = {"failure_evidence": self.failure(state)}
        with patch.object(builder_failure.util, "snapshot", return_value={"revision": "source-1"}) as reader:
            builder_failure.guard(state, request, workspace)
            reader.assert_called_with(workspace)
            reader.reset_mock()
            reader.return_value = {"revision": "source-2"}
            with self.assertRaises(builder_failure.util.Paused) as caught:
                builder_failure.guard(state, request, workspace)
            self.assertEqual("PAUSED_STALE_HANDOFF", caught.exception.status)
            reader.assert_called_with(workspace)

    def test_a_milestone_classifies_as_many_failures_as_its_retry_lane_takes(self):
        for retries in (0, 1, 3):
            with self.subTest(ordinary_retries=retries):
                state = run_state(self.root / "workspace", builder_retry={"ordinary_retries": retries})
                limit = policy.classification_limit(state)
                self.assertEqual(retries + 2, limit, "the retries, the stronger attempt, then the pause")
                self.assertEqual([True] * limit, [self.classify(state) for _ in range(limit)])
                self.assertFalse(self.classify(state))
                self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", state["status"])

    def test_a_run_saved_without_a_retry_policy_uses_the_default(self):
        self.assertEqual(policy.DEFAULTS["ordinary_retries"] + 2, policy.classification_limit({}))
        self.assertEqual(3, policy.classification_limit({"settings": {"builder_retry": {"ordinary_retries": "x"}}}))

    def test_the_next_milestone_and_a_later_turns_contract_start_their_own(self):
        state = run_state(self.root / "workspace")
        for _ in range(policy.classification_limit(state)):
            self.assertTrue(self.classify(state))
        state["current_task"] = {"id": "T2", "milestone_id": "M2"}
        self.assertTrue(self.classify(state), "the next milestone")
        # The live case: a build turn after a design turn installs a fresh contract.
        state.update(current_task={"id": "T1", "milestone_id": "M1"}, goal_contract={"hash": "C2", "revision": 1})
        self.assertTrue(self.classify(state), "the build turn's contract")
        self.assertEqual(5, len(state["stuck_investigations"]))

    def test_classifications_and_stuck_investigations_spend_separate_budgets(self):
        state = run_state(self.root / "workspace")
        state["stuck_investigations"] = [
            {"identity": f"plan_task:PAUSED_{n}", "trigger": "non_convergence"} for n in range(stuck.MAX_CALLS)
        ]
        self.assertTrue(self.classify(state), "three stuck investigations leave classification its budget")
        self.assertTrue(self.classify(state))
        state["stuck_investigations"] = [
            {"identity": f"builder-failure:{n}", "trigger": "builder_failure", "milestone_key": policy.key(state)}
            for n in range(5)
        ]
        state.update(next_stage="tester")
        self.assertTrue(
            stuck.intercept(state, "PAUSED_REPEATED_FAILURE", "The Tester keeps failing"),
            "five classifications leave the stuck investigation its budget",
        )

    def test_a_classification_saved_before_this_budget_counts_toward_neither(self):
        state = run_state(self.root / "workspace")
        legacy = [
            {"identity": f"builder-failure:{n}", "trigger": "builder_failure", "outcome": "classified"}
            for n in range(3)
        ]
        state["stuck_investigations"] = list(legacy)
        self.assertTrue(self.classify(state))
        state["stuck_investigations"] = list(legacy)
        state.update(next_stage="tester")
        self.assertTrue(stuck.intercept(state, "PAUSED_REPEATED_FAILURE", "The Tester keeps failing"))

    def test_the_same_failure_is_still_classified_once(self):
        state = run_state(self.root / "workspace")
        evidence = self.failure(state)
        self.assertTrue(builder_failure.queue(state, evidence, "Unknown failure", enabled=True))
        state.update(status="RUNNING", phase="EXECUTING", next_stage="builder")
        self.assertFalse(builder_failure.queue(state, evidence, "Unknown failure", enabled=True))
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", state["status"])
        self.assertEqual(1, len(state["stuck_investigations"]))

    def test_turning_investigations_off_still_turns_classification_off(self):
        state = run_state(self.root / "workspace", stuck_investigation={"max_calls_per_run": 0})
        self.assertFalse(
            builder_failure.queue(state, self.failure(state), "Unknown failure", enabled=stuck.enabled(state))
        )
        self.assertEqual("PAUSED_BUILDER_CLASSIFICATION", state["status"])
        self.assertNotIn("stuck_investigations", state)


class ScopeExclusionReworkRoutingTests(unittest.TestCase):
    """#4628: accepted blocking scope-exclusion REWORK on passing checks classifies as execution."""

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.workspace = self.root / "workspace"
        self.run = self.workspace / ".autocode" / "runs" / "r1"
        self.iter_dir = self.run / "iterations" / "001"
        self.iter_dir.mkdir(parents=True)

    def fixture(self, *, review_status="REWORK", user_request_kind="none", provenance="completion_review_decision"):
        tester_out = self.iter_dir / "validator-01.json"
        tester_events = self.iter_dir / "validator-01.jsonl"
        review_out = self.iter_dir / "completion-review-01.json"
        review_events = self.iter_dir / "completion-review-01.jsonl"
        resolve_out = self.iter_dir / "resolver-01.json"
        checks = []
        event_rows = []
        for idx in range(1, 5):
            cmd = f"go test ./... -run TestCase{idx}"
            checks.append({"command": cmd, "exit_code": 0, "evidence_ref": f"event:c{idx}"})
            event_rows.append(
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {
                            "id": f"c{idx}",
                            "type": "command_execution",
                            "command": cmd,
                            "exit_code": 0,
                            "aggregated_output": "PASS\n",
                        },
                    }
                )
            )
        tester_events.write_text("\n".join(event_rows) + "\n")
        validation = {
            "verdict": "PASS",
            "checks": checks,
            "findings": [],
            "criterion_results": [{"id": "C1", "status": "PASS", "evidence_refs": ["event:c1"]}],
            "output": str(tester_out),
            "task_id": "T1",
            "contract_hash": "C1",
            "contract_revision": 1,
            "source_revision": "rev-1",
            "evidence_hashes": {str(tester_events): util.file_hash(tester_events)},
        }
        tester_out.write_text(json.dumps(validation))
        finding = {
            "id": "F-scope-1",
            "severity": "high",
            "blocking": True,
            "finding": "tree_test.go:25 adds 5 package-level test helpers violating scope_exclusions",
            "evidence": "git diff tree_test.go",
        }
        review = {
            "status": review_status,
            "user_request": {"kind": user_request_kind},
            "evidence": ["tree_test.go adds five package-level helpers excluded by scope_exclusions"],
            "findings": [finding] if review_status == "REWORK" else [],
            "next_objective": "Remove disallowed package-level test helpers from tree_test.go and keep tree.go",
            "next_task": {
                "kind": "implement",
                "milestone_id": "M1",
                "requirements": ["Inline the 5 helpers in tree_test.go while keeping tree.go intact"],
                "acceptance_criteria": ["C1"],
                "validation_plan": ["go test ./..."],
                "findings": ["F-scope-1"],
            },
        }
        review_out.write_text(json.dumps(review))
        review_events.write_text('{"type":"turn.completed"}\n')
        resolver_value = {
            "status": "REWORK",
            "diagnosis": "tree_test.go adds 5 package-level helpers violating scope_exclusions; inline them while keeping tree.go.",
            "evidence": [str(review_out)],
            "next_objective": review["next_objective"],
            "next_task": copy.deepcopy(review["next_task"]),
        }
        resolve_out.write_text(json.dumps(resolver_value))
        tester_rec = {
            "stage": "tester",
            "role": "tester",
            "output": str(tester_out),
            "events": str(tester_events),
            "source_revision": "rev-1",
            "task_id": "T1",
            "exit_code": 0,
            "changed_files": [],
        }
        review_rec = {
            "stage": "review_completion",
            "role": "completion",
            "output": str(review_out),
            "events": str(review_events),
            "source_revision": "rev-1",
            "task_id": "T1",
            "exit_code": 0,
            "changed_files": [],
        }
        resolve_rec = {
            "stage": "resolve",
            "role": "resolver",
            "output": str(resolve_out),
            "source_revision": "rev-1",
            "task_id": "T1",
            "exit_code": 0,
            "changed_files": [],
        }
        state = {
            "version": 3,
            "workspace": str(self.workspace),
            "run_dir": str(self.run),
            "status": "RUNNING",
            "phase": "RESOLVING",
            "next_stage": "resolve",
            "changed_files": ["tree.go", "tree_test.go"],
            "stages": [
                {
                    "stage": "builder",
                    "role": "builder",
                    "output": str(self.iter_dir / "builder-01.json"),
                    "source_revision": "rev-1",
                    "task_id": "T1",
                    "exit_code": 0,
                    "changed_files": ["tree.go", "tree_test.go"],
                },
                tester_rec,
                review_rec,
            ],
            "current_task": {"id": "T1", "milestone_id": "M1", "kind": "implement"},
            "goal_contract": {
                "hash": "C1",
                "revision": 1,
                "body": {"scope_exclusions": ["No new package-level test helper functions"]},
            },
            "validation": validation,
            "findings_ledger": [{**finding, "status": "open", "source": "task_planner"}],
            "resolution_request": {
                "provenance": provenance,
                "source_stage": "review_completion",
                "source_output": str(review_out),
                "review_output": str(review_out),
                "source_revision": "rev-1",
                "task_id": "T1",
                "contract_hash": "C1",
                "review": review,
                "evidence_hashes": {
                    str(review_out): util.file_hash(review_out),
                    str(review_events): util.file_hash(review_events),
                    str(tester_events): util.file_hash(tester_events),
                },
            },
            "settings": {
                "builder_retry": {
                    "enabled": True,
                    "ordinary_retries": 1,
                    "strong_model": None,
                    "strong_reasoning_effort": "high",
                    "checker_model": "checker",
                },
                "roles": {"builder": {"model": "worker", "reasoning_effort": "medium"}},
            },
        }
        runtime = SimpleNamespace(
            support=SimpleNamespace(verify_checks=support.verify_checks, events=support.events),
            check_evidence_options=lambda record: {},
        )
        return state, runtime, resolver_value, resolve_rec, tester_events

    def test_resolver_builder_failure_routes_scope_exclusion_rework_to_retry_not_classification(self):
        state, runtime, resolver_value, resolve_rec, _ = self.fixture()
        action = decision_routes.resolver_builder_failure(
            runtime, state, resolver_value, resolve_rec, self.workspace, route=autopilot.route_builder_failure
        )
        self.assertEqual("retry", action)
        self.assertNotIn("stuck_investigation", state)
        self.assertNotIn("pending_builder_failure", state)
        self.assertNotIn("builder_failure_hold", state)
        self.assertEqual("execution", state["builder_retry_decisions"][-1]["failure_class"])

    def test_resolver_builder_failure_does_not_classify_blocked_or_unaccepted_review_as_execution(self):
        for kwargs in (
            {"review_status": "BLOCKED", "user_request_kind": "blocker"},
            {"provenance": "source_report_not_accepted_review"},
        ):
            with self.subTest(**kwargs):
                state, runtime, resolver_value, resolve_rec, _ = self.fixture(**kwargs)
                action = decision_routes.resolver_builder_failure(
                    runtime, state, resolver_value, resolve_rec, self.workspace, route=autopilot.route_builder_failure
                )
                self.assertEqual("investigate", action)
                self.assertIn("stuck_investigation", state)

    def test_exhausted_builder_stops_repeated_scope_exclusion_rework_without_classification_pause(self):
        state, _, _, _, tester_events = self.fixture()
        # Pin the Builder after 1 ordinary retry so the repeated bad repair exhausts the lane.
        state["settings"]["roles"]["builder"]["model_pinned"] = True
        state["settings"]["builder_retry"]["strong_model"] = "strong"
        first_action = policy.failure(state, str(self.iter_dir / "earlier-review.json"), "First violation")
        self.assertEqual("retry", first_action)
        # Round 2: review_completion kept the open blocking finding without re-emitting it in review.findings.
        request = state["resolution_request"]
        request["review"]["findings"] = []
        packet = {
            "binding": {"task_id": "T1", "source_revision": "rev-1", "contract_hash": "C1"},
            "current_error": copy.deepcopy(request["review"]),
            "validation": copy.deepcopy(state["validation"]),
            "findings": copy.deepcopy(state["findings_ledger"]),
            "prior_attempts": [row for row in state["stages"] if row["stage"] != "review_completion"],
            "originals": [
                {"original_path": str(tester_events), "sha256": util.file_hash(tester_events)},
            ],
        }
        with self.assertRaises(util.Paused) as caught:
            resolver_recovery._exhausted_builder(state, request, packet)
        self.assertEqual("PAUSED_INTERVENTION", caught.exception.status)
        self.assertNotEqual("PAUSED_BUILDER_CLASSIFICATION", state["status"])
        self.assertNotIn("stuck_investigation", state)
        self.assertNotIn("builder_failure_hold", state)

    def _exhausted_packet(self, state, tester_events, *, packet_findings=None):
        state["settings"]["roles"]["builder"]["model_pinned"] = True
        state["settings"]["builder_retry"]["strong_model"] = "strong"
        first_action = policy.failure(state, str(self.iter_dir / "earlier-review.json"), "First violation")
        self.assertEqual("retry", first_action)
        request = state["resolution_request"]
        return request, {
            "binding": {"task_id": "T1", "source_revision": "rev-1", "contract_hash": "C1"},
            "current_error": copy.deepcopy(request["review"]),
            "validation": copy.deepcopy(state["validation"]),
            "findings": copy.deepcopy(state["findings_ledger"]) if packet_findings is None else packet_findings,
            "prior_attempts": [row for row in state["stages"] if row["stage"] != "review_completion"],
            "originals": [
                {"original_path": str(tester_events), "sha256": util.file_hash(tester_events)},
            ],
        }

    def test_exhausted_builder_does_not_pause_pass_validation_with_expected_nonzero_check_and_blocked_review(self):
        # Defect 1: PASS validation with an expected-nonzero check (exit_code == 2) and BLOCKED
        # clarification review (no blocking REWORK findings) must not falsely raise PAUSED_INTERVENTION.
        state, _, _, _, tester_events = self.fixture(review_status="BLOCKED", user_request_kind="clarification")
        state["validation"]["checks"][0]["exit_code"] = 2
        lines = [json.loads(line) for line in tester_events.read_text().splitlines()]
        lines[0]["item"]["exit_code"] = 2
        tester_events.write_text("\n".join(json.dumps(row) for row in lines) + "\n")
        state["validation"]["evidence_hashes"][str(tester_events)] = util.file_hash(tester_events)
        request, packet = self._exhausted_packet(state, tester_events)
        before = copy.deepcopy(state)
        self.assertIsNone(resolver_recovery._exhausted_builder(state, request, packet))
        self.assertEqual(before, state)

    def test_exhausted_builder_respects_sealed_empty_packet_findings_over_mutable_state_ledger(self):
        # Defect 3: explicit sealed packet["findings"] == [] must not fall back to mutable state["findings_ledger"].
        state, _, _, _, tester_events = self.fixture()
        state["resolution_request"]["review"]["findings"] = []
        request, packet = self._exhausted_packet(state, tester_events, packet_findings=[])
        before = copy.deepcopy(state)
        self.assertIsNone(resolver_recovery._exhausted_builder(state, request, packet))
        self.assertEqual(before, state)

    def test_exhausted_builder_rejects_mismatched_source_revision_on_review_record(self):
        # Defect 4: source_record.source_revision must match binding.source_revision.
        state, _, _, _, tester_events = self.fixture()
        for row in state["stages"]:
            if row.get("stage") == "review_completion":
                row["source_revision"] = "stale-rev"
        request, packet = self._exhausted_packet(state, tester_events)
        before = copy.deepcopy(state)
        self.assertIsNone(resolver_recovery._exhausted_builder(state, request, packet))
        self.assertEqual(before, state)


if __name__ == "__main__":
    unittest.main()
