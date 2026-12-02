"""Stopped provider rate limits are AutoResolver work, never human cleanup."""

import copy
import json
import unittest

import autocode as runner
import autocode_support as support

from . import test_autocode


class RateLimitReconciliationTests(unittest.TestCase):
    setUp = test_autocode.RetrofitTest.setUp
    tearDown = test_autocode.RetrofitTest.tearDown

    def attempt(self, *, changed=False, completed=False):
        base = self.run / "iterations/001/draft_plan-01"
        base.parent.mkdir(parents=True)
        support.atomic_json(base.with_suffix(".before.json"), support.snapshot(self.root))
        rows = [{"type": "turn.started"}]
        rows.append(
            {"type": "turn.completed", "usage": {}}
            if completed
            else {"type": "error", "error": {"message": "rate limit 429"}}
        )
        base.with_suffix(".jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
        base.with_suffix(".opencode.json").write_text("{}")
        if changed:
            (self.root / "unexpected.py").write_text("changed")
        record = {
            "stage": "draft_plan",
            "role": "planner",
            "route_role": "planner",
            "iteration": 1,
            "output": str(base.with_suffix(".json")),
            "events": str(base.with_suffix(".jsonl")),
            "before_ref": str(base.with_suffix(".before.json")),
            "permission_config": str(base.with_suffix(".opencode.json")),
            "finished_at": support.now(),
            "exit_code": 1,
            "duration_seconds": 1,
            "accounted": False,
            "processes": [{"pid": 2**22 - 1, "birth_time": 0.0, "started": "missing", "group": 2**22 - 1}],
        }
        self.state.update(active_stage=record, next_stage="draft_plan", status="RUNNING", sessions={"planner": "old"})
        return record

    def test_rate_limit_is_archived_and_resumable_without_terminal_block(self):
        import autocode_operational_disposition as disposition
        import autocode_run_view as run_view

        self.attempt()
        self.assertTrue(runner.reconcile_rate_limited_stage(self.state, self.run, self.root))
        self.assertNotIn("active_stage", self.state)
        self.assertNotIn("planner", self.state["sessions"])
        self.assertEqual("PAUSED_RATE_LIMIT", self.state["status"])
        self.assertTrue(self.state["stages"][-1]["abandoned"])
        self.assertEqual([], self.state["stages"][-1]["changed_files"])
        error = support.Paused("PAUSED_RATE_LIMIT", self.state["stop_reason"])
        # Persistent rate limits pause resumably instead of becoming a terminal machinery block (#4391).
        self.assertFalse(runner.resolver_runtime.record_operational_exhaustion(runner, self.state, self.run, error))
        runner.write_json(self.run / "state.json", self.state)
        self.assertIsNone(disposition.held(self.state))
        view = run_view.view(self.state, run_dir=str(self.run), workspace=str(self.root))
        self.assertEqual("PAUSED_RATE_LIMIT", view["status"])
        self.assertEqual("resume", (view.get("needs") or {}).get("kind"))
        self.assertIn("--resume-paused", str(view.get("next_command")))
        self.assertTrue(
            any(action["id"] == "resume" for action in (view.get("recovery") or {}).get("actions", ())),
            view.get("recovery"),
        )

    def test_single_429_retries_automatically_with_backoff_and_persistent_429_pauses_resumably(self):
        import autocode_rate_limit_recovery as rate_limit_recovery
        import autocode_run_view as run_view

        slept = []
        # First 429 with Retry-After hint sleeps the parsed Retry-After duration.
        self.attempt()
        err_hint = support.Paused("PAUSED_RATE_LIMIT", "HTTP 429 Too Many Requests; Retry-After: 7")
        self.assertTrue(
            rate_limit_recovery.recover(runner, self.state, self.run, self.root, err_hint, sleep=slept.append)
        )
        self.assertEqual([7], slept)
        self.assertEqual("RUNNING", self.state["status"])
        self.assertNotIn("active_stage", self.state)
        self.assertEqual(1, len(self.state["automatic_rate_limit_recoveries"]))
        self.assertEqual("automatic_rate_limit_recovery", self.state["user_events"][-1]["kind"])
        self.assertEqual(7, self.state["automatic_rate_limit_recoveries"][-1]["delay_seconds"])

        # Retries 2 and 3 without Retry-After use bounded default backoff (30s, 60s).
        for expected_delay in (30, 60):
            base = self.run / f"iterations/001/draft_plan-{len(slept) + 1:02d}"
            base.parent.mkdir(parents=True, exist_ok=True)
            support.atomic_json(base.with_suffix(".before.json"), support.snapshot(self.root))
            base.with_suffix(".jsonl").write_text(
                json.dumps({"type": "error", "error": {"message": "429 rate limit"}}) + "\n"
            )
            self.state["active_stage"] = {
                "stage": "draft_plan",
                "role": "planner",
                "route_role": "planner",
                "iteration": 1,
                "output": str(base.with_suffix(".json")),
                "events": str(base.with_suffix(".jsonl")),
                "before_ref": str(base.with_suffix(".before.json")),
                "finished_at": support.now(),
                "exit_code": 1,
                "duration_seconds": 1,
                "accounted": False,
                "processes": [{"pid": 2**22 - 1, "birth_time": 0.0, "started": "missing", "group": 2**22 - 1}],
            }
            self.assertTrue(
                rate_limit_recovery.recover(
                    runner,
                    self.state,
                    self.run,
                    self.root,
                    support.Paused("PAUSED_RATE_LIMIT", "HTTP 429"),
                    sleep=slept.append,
                )
            )
            self.assertEqual(expected_delay, slept[-1])
        self.assertEqual([7, 30, 60], slept)

        # 4th consecutive 429 exhausts automatic retries and pauses resumably in PAUSED_RATE_LIMIT.
        base = self.run / "iterations/001/draft_plan-04"
        support.atomic_json(base.with_suffix(".before.json"), support.snapshot(self.root))
        base.with_suffix(".jsonl").write_text(
            json.dumps({"type": "error", "error": {"message": "429 rate limit"}}) + "\n"
        )
        self.state["active_stage"] = {
            "stage": "draft_plan",
            "role": "planner",
            "route_role": "planner",
            "iteration": 1,
            "output": str(base.with_suffix(".json")),
            "events": str(base.with_suffix(".jsonl")),
            "before_ref": str(base.with_suffix(".before.json")),
            "finished_at": support.now(),
            "exit_code": 1,
            "duration_seconds": 1,
            "accounted": False,
            "processes": [{"pid": 2**22 - 1, "birth_time": 0.0, "started": "missing", "group": 2**22 - 1}],
        }
        with self.assertRaises(support.Paused) as caught:
            rate_limit_recovery.recover(
                runner,
                self.state,
                self.run,
                self.root,
                support.Paused("PAUSED_RATE_LIMIT", "HTTP 429"),
                sleep=slept.append,
            )
        self.assertEqual("PAUSED_RATE_LIMIT", caught.exception.status)
        self.assertEqual("PAUSED_RATE_LIMIT", self.state["status"])
        self.assertNotIn("active_stage", self.state)
        view = run_view.view(self.state, run_dir=str(self.run), workspace=str(self.root))
        self.assertEqual("resume", (view.get("needs") or {}).get("kind"))
        self.assertIn("--resume-paused", str(view.get("next_command")))

    def test_rate_limit_recovery_refuses_mutated_workspace_or_completed_turn(self):
        import autocode_rate_limit_recovery as rate_limit_recovery

        self.attempt(changed=True)
        self.assertFalse(
            rate_limit_recovery.recover(
                runner,
                self.state,
                self.run,
                self.root,
                support.Paused("PAUSED_RATE_LIMIT", "HTTP 429"),
                sleep=lambda _: None,
            )
        )
        self.assertIn("active_stage", self.state)

        self.tearDown()
        self.setUp()
        self.attempt(completed=True)
        self.assertFalse(
            rate_limit_recovery.recover(
                runner,
                self.state,
                self.run,
                self.root,
                support.Paused("PAUSED_RATE_LIMIT", "HTTP 429"),
                sleep=lambda _: None,
            )
        )
        self.assertIn("active_stage", self.state)

    def test_changed_source_never_autoarchives(self):
        self.attempt(changed=True)
        before = copy.deepcopy(self.state)
        with self.assertRaises(support.Paused):
            runner.reconcile_rate_limited_stage(self.state, self.run, self.root)
        self.assertEqual(before, self.state)

    def test_terminal_turn_never_autoarchives(self):
        self.attempt(completed=True)
        before = copy.deepcopy(self.state)
        self.assertFalse(runner.reconcile_rate_limited_stage(self.state, self.run, self.root))
        self.assertEqual(before, self.state)
