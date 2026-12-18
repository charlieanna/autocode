"""A paraphrase/usage change cannot renew the material-permission handoff allowance."""

import copy
import unittest

import autocode_milestone_scope as milestones
import autocode_permission_progress as progress
import autocode_resolver_human as human
from autocode_util import digest


class PermissionProgressTests(unittest.TestCase):
    def setUp(self):
        self.binding = {
            "task_id": "task",
            "task": "Fix listing",
            "current_task": "task-hash",
            "contract": {"hash": "contract"},
            "observed_source": {"revision": "source"},
            "validation": "failed-observation",
            "accounting": {"active_seconds": 10},
        }
        self.record([self.binding] * 3)

    def record(self, bindings):
        self.resolver = {"human_escalations": {}}
        for i, original in enumerate(bindings):
            binding = {**copy.deepcopy(original), "answers": str(i), "accounting": {"active_seconds": i * 60}}
            identity = {
                "issuer": "resolver",
                "action": "escalate",
                "binding": binding,
                "proposal": {
                    "scope": "permission",
                    "request": {"decision_needed": f"Paraphrase {i}"},
                    "origin": {"stage": "review_completion", "output": f"review-{i}"},
                },
            }
            key = digest(identity)
            self.resolver["human_escalations"][key] = {
                "identity": identity,
                "receipt_hash": key,
                "status": "consumed",
                "response": {
                    "actor": "user_cli",
                    "action": "material_decision",
                    "request_id": key,
                    "request_token": digest({"request_id": key, "binding": binding}),
                },
            }

    def test_three_answered_permissions_stop_even_with_new_wording_usage_or_answers(self):
        self.assertEqual(3, progress.exhausted(self.resolver, self.binding)["count"])
        for key in ("answers", "user_events", "accounting", "failure_history", "settings"):
            self.assertIsNotNone(progress.exhausted(self.resolver, {**self.binding, key: "changed"}))

    def test_real_work_progress_allows_new_decisions(self):
        for key in progress.FIELDS:
            self.assertIsNone(progress.exhausted(self.resolver, {**self.binding, key: "changed"}))

    def test_pending_forged_or_nonmaterial_receipts_do_not_spend_this_allowance(self):
        for change in (
            {"status": "pending"},
            {"receipt_hash": "forged"},
            {"response": {"action": "provide_information"}},
        ):
            rows = copy.deepcopy(self.resolver)
            next(iter(rows["human_escalations"].values())).update(change)
            self.assertIsNone(progress.exhausted(rows, self.binding))

    def test_unchanged_milestone_progress_survives_reissued_tasks_and_validation_receipts(self):
        state = {"task_id": "run", "current_task": {"milestone_id": "delivery"}}
        row = {"best_passed": ["AC1"]}
        state["milestone_progress"] = {milestones.key(state): row}
        bindings = []
        for i in range(4):
            state["current_task"]["id"] = f"task-{i}"
            state["validation"] = {"output": f"report-{i}", "task_id": f"task-{i}"}
            bindings.append(human._binding(state))
        self.assertEqual(4, len({b["validation"] for b in bindings}))
        self.assertEqual(4, len({b["current_task"] for b in bindings}))
        self.record(bindings[:3])
        current = bindings[-1]
        self.assertIsNotNone(progress.exhausted(self.resolver, current))
        for key in ("observed_source", "contract", "task_id", "task"):
            self.assertIsNone(progress.exhausted(self.resolver, {**current, key: "changed"}))
        row["best_passed"].append("AC2")
        self.assertIsNone(progress.exhausted(self.resolver, human._binding(state)))
        state["current_task"]["milestone_id"] = "next"
        state["milestone_progress"][milestones.key(state)] = {"best_passed": ["AC1"]}
        self.assertIsNone(progress.exhausted(self.resolver, human._binding(state)))
        entry = next(iter(self.resolver["human_escalations"].values()))
        entry["identity"]["binding"]["validation"] = current["validation"]
        self.assertIsNone(progress.exhausted(self.resolver, current))

    def test_milestone_progress_is_bound_even_if_the_validation_receipt_does_not_change(self):
        state = {"current_task": {"milestone_ids": ["api", "cli"]}}
        before = human._binding_core(state)
        state["milestone_progress"] = {milestones.key(state): {"seconds": 7}}
        self.assertEqual(before, human._binding_core(state), "a timing row alone is not validation progress")
        state["milestone_progress"][milestones.key(state)]["best_passed"] = ["AC1"]
        after = human._binding_core(state)
        self.assertNotEqual(before, after)
        self.record([before] * 3)
        self.assertIsNotNone(progress.exhausted(self.resolver, after), "old receipts retain their exact limit")
        self.record([after] * 3)
        state["current_task"]["milestone_ids"].reverse()
        self.assertIsNotNone(progress.exhausted(self.resolver, human._binding_core(state)))
