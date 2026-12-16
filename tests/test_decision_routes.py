"""The decision routes Autopilot's _apply_result hands off (#2753)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import autocode_decision_routes as decision_routes


def runtime(*, final_only=False, enabled=False):
    return SimpleNamespace(
        support=SimpleNamespace(snapshot=MagicMock(name="snapshot")),
        goals=MagicMock(name="goals"),
        workflow=SimpleNamespace(
            final_only=lambda state: final_only,
            enabled=lambda state: enabled,
            review_stage=lambda state: "review_checkpoint" if enabled and not final_only else "tester",
            builder_review_stage=lambda state: "review_checkpoint" if enabled and not final_only else "tester",
        ),
    )


def checkpoint_value(**overrides):
    value = {
        "status": "CONTINUE",
        "next_task": {"kind": "none"},
        "acceptance_criteria": [{"id": "AC-1", "status": "verified"}],
    }
    value.update(overrides)
    return value


class ProgressiveCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.enabled = patch.object(decision_routes.progressive_state, "enabled", return_value=True).start()
        self.checkpoint = patch.object(decision_routes.progressive_state, "checkpoint").start()
        self.snapshot = patch.object(decision_routes.source_scope, "snapshot", return_value={"revision": "r1"}).start()
        patch.object(decision_routes.findings_ledger, "blocking_entries", return_value=["F-1"]).start()
        self.addCleanup(patch.stopall)

    def test_a_checkpoint_needs_continue_in_a_progressive_run(self):
        for status, enabled in (("REWORK", True), ("CONTINUE", False)):
            with self.subTest(status=status, enabled=enabled):
                self.enabled.return_value = enabled
                with self.assertRaisesRegex(ValueError, "requires explicit CONTINUE"):
                    decision_routes.progressive_checkpoint(runtime(), {}, checkpoint_value(status=status), {}, "/w")
        self.checkpoint.assert_not_called()

    def test_a_checkpoint_cannot_assign_the_next_task(self):
        value = checkpoint_value(next_task={"kind": "implement"})
        with self.assertRaisesRegex(ValueError, "cannot manufacture a next assignment"):
            decision_routes.progressive_checkpoint(runtime(), {}, value, {}, "/w")
        self.checkpoint.assert_not_called()

    def test_a_verified_criterion_needs_the_validators_pass(self):
        state = {"validation": {"criterion_results": [{"id": "AC-1", "status": "FAIL"}]}}
        with self.assertRaisesRegex(ValueError, "without the Validator's current product proof"):
            decision_routes.progressive_checkpoint(runtime(), state, checkpoint_value(), {}, "/w")
        self.checkpoint.assert_not_called()

    def test_a_proven_checkpoint_is_recorded_with_the_open_findings(self):
        state = {"validation": {"criterion_results": [{"id": "AC-1", "status": "PASS"}]}}
        record = {"output": "review.json"}
        decision_routes.progressive_checkpoint(runtime(), state, checkpoint_value(), record, "/w")
        self.checkpoint.assert_called_once_with(state, {"revision": "r1"}, record, product_findings=["F-1"])


class UserRequestTests(unittest.TestCase):
    def route(self, stage, value, *, final_only=False, enabled=False, record=None):
        self.queue = MagicMock(name="queue_resolution")
        self.within = MagicMock(name="assert_within_assignment")
        state = {}
        handled = decision_routes.user_request(
            runtime(final_only=final_only, enabled=enabled),
            state,
            stage,
            value,
            record or {"output": "out.json", "source_revision": "r1"},
            "/w",
            queue_resolution=self.queue,
            assert_within_assignment=self.within,
        )
        return handled, state

    def test_a_reviewer_asking_the_user_must_choose_blocked(self):
        value = {"status": "CONTINUE", "user_request": {"kind": "decision"}}
        with self.assertRaisesRegex(ValueError, "must choose BLOCKED"):
            self.route("review_completion", value)

    def test_rejected_decision_identifies_the_reporting_stage(self):
        value = {"status": "CONTINUE", "user_request": {"kind": "decision"}}
        for stage, expected in (("review_completion", "Completion Reviewer"), ("resolve", "Resolver")):
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, expected + " must choose BLOCKED"):
                self.route(stage, value)

    def test_a_final_only_builder_question_goes_to_the_resolver(self):
        value = {"status": "DONE", "user_request": {"kind": "blocker"}}
        handled, _ = self.route("builder", value, final_only=True, enabled=True)
        self.assertTrue(handled)
        self.within.assert_called_once()
        self.queue.assert_called_once()
        self.assertEqual({"source_stage": "builder", "source_report": True}, self.queue.call_args.kwargs)

    def test_a_final_only_blocked_decision_keeps_review_completion_resume(self):
        value = {
            "status": "BLOCKED",
            "acceptance_criteria": [],
            "findings": [],
            "user_request": {"kind": "contradiction", "decision_needed": "Choose", "impact": "Affects scope"},
        }
        rt = runtime(final_only=True, enabled=True)
        rt.support.criteria_definition = lambda rows: rows
        state = {"acceptance_criteria": []}
        with (
            patch.object(decision_routes.findings_ledger, "record_decision"),
            patch.object(decision_routes.lifecycle, "wait_for_user") as wait,
        ):
            handled = decision_routes.user_request(
                rt,
                state,
                "review_completion",
                value,
                {"output": "out.json", "source_revision": "r1"},
                "/w",
                queue_resolution=MagicMock(),
                assert_within_assignment=MagicMock(),
            )
        self.assertTrue(handled)
        self.assertEqual("review_completion", wait.call_args.kwargs["next_stage"])

    def test_a_builder_question_keeps_its_report_and_goes_to_review(self):
        value = {"status": "DONE", "user_request": {"kind": "decision"}}
        record = {"source_revision": "r2", "changed_files": ["a.py"], "after_ref": "s2", "diff_ref": "d2"}
        handled, state = self.route("builder", value, record=record)
        self.assertTrue(handled)
        self.within.assert_called_once()
        self.assertEqual({"role": "builder", "request": {"kind": "decision"}}, state["agent_request"])
        self.assertEqual("review_completion", state["next_stage"])
        self.assertEqual(["a.py"], state["changed_files"])
        self.assertEqual(
            ("r2", "/w"), (state["implementation"]["source_revision"], state["implementation"]["workspace"])
        )

    def test_a_builder_question_enforces_assignment_scope_before_mutating_state(self):
        value = {"status": "DONE", "user_request": {"kind": "contradiction"}}
        record = {"source_revision": "r2", "changed_files": ["outside.py"], "after_ref": "s2", "diff_ref": "d2"}
        state = {}
        with self.assertRaisesRegex(RuntimeError, "out of scope"):
            decision_routes.user_request(
                runtime(enabled=True),
                state,
                "builder",
                value,
                record,
                "/w",
                queue_resolution=MagicMock(),
                assert_within_assignment=MagicMock(side_effect=RuntimeError("out of scope")),
            )
        self.assertEqual({}, state)

    def test_a_builder_question_under_combined_review_updates_implementation_before_routing(self):
        value = {"status": "DONE", "user_request": {"kind": "contradiction"}}
        record = {"source_revision": "r2", "changed_files": ["a.py"], "after_ref": "s2", "diff_ref": "d2"}
        observed_revisions = []
        rt = runtime(enabled=True)

        def capture_stage(st):
            observed_revisions.append((st.get("implementation") or {}).get("source_revision"))
            return "review_checkpoint"

        rt.workflow.builder_review_stage = capture_stage
        state = {"implementation": {"source_revision": "r1"}}
        handled = decision_routes.user_request(
            rt,
            state,
            "builder",
            value,
            record,
            "/w",
            queue_resolution=MagicMock(),
            assert_within_assignment=MagicMock(),
        )
        self.assertTrue(handled)
        self.assertEqual(["r2"], observed_revisions)
        self.assertEqual({"role": "builder", "request": {"kind": "contradiction"}}, state["agent_request"])
        self.assertEqual("review_checkpoint", state["next_stage"])
        self.assertEqual(["a.py"], state["changed_files"])

    def test_a_blocked_decision_wait_for_user_under_combined_review_resumes_at_review_checkpoint(self):
        for stage in ("review_completion", "resolve"):
            with self.subTest(stage=stage):
                value = {
                    "status": "BLOCKED",
                    "diagnosis": "Needs user decision",
                    "acceptance_criteria": [],
                    "findings": [],
                    "user_request": {"kind": "contradiction", "decision_needed": "Choose", "impact": "Affects scope"},
                }
                rt = runtime(enabled=True)
                rt.support.criteria_definition = lambda rows: rows
                rt.support.file_hash = lambda p: "h1"
                state = {"acceptance_criteria": [], "resolution_request": {"evidence_hashes": {}}}
                with (
                    patch.object(decision_routes.findings_ledger, "record_decision"),
                    patch.object(decision_routes.resolver_recovery, "retain_diagnosis"),
                    patch.object(decision_routes.verification_config, "settle", return_value=None),
                    patch.object(decision_routes.lifecycle, "wait_for_user") as wait,
                ):
                    handled = decision_routes.user_request(
                        rt,
                        state,
                        stage,
                        value,
                        {"output": "out.json", "source_revision": "r1"},
                        "/w",
                        queue_resolution=MagicMock(),
                        assert_within_assignment=MagicMock(),
                    )
                self.assertTrue(handled)
                self.assertEqual("review_checkpoint", wait.call_args.kwargs["next_stage"])

    def test_another_stage_records_the_request_and_continues(self):
        value = {"status": "PASS", "user_request": {"kind": "decision"}}
        handled, state = self.route("tester", value)
        self.assertFalse(handled)
        self.assertEqual({"role": "tester", "request": {"kind": "decision"}}, state["agent_request"])
        self.assertNotIn("next_stage", state)


if __name__ == "__main__":
    unittest.main()
