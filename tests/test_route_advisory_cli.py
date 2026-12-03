"""Saved route advisories through real CLI processes with the offline provider."""

import json
import unittest

from . import test_subprocess


class RouteAdvisoryCliTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    new_run_engine_args = ("--engine", "codex")

    def test_saved_flag_change_warns_once_and_keeps_status_json_readable(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        initial = self.launch(["Build greeting", "--no-chat"], 2)
        self.assertNotIn("Model-route advisory", initial.stderr)
        run = next((self.project / ".autocode/runs").iterdir())
        waiting = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        attempts = waiting["usage"]["accounting"]["attempts"]
        args = ["--run-dir", str(run), "--no-chat"]
        result = self.launch([*args, "--task-planner-model", "gpt-5.6-terra"], 2)
        self.assertIn("Model-route advisory: selected Planner -> Builder", result.stderr)
        self.assertIn("gpt-5.6-terra / gpt-5.6-terra", result.stderr)
        changed = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertEqual(attempts, changed["usage"]["accounting"]["attempts"])
        unchanged = self.launch(
            [*args, "--task-planner-model", "gpt-5.6-terra", "--task-planner-reasoning-effort", "high"], 2
        )
        self.assertNotIn("Model-route advisory", unchanged.stderr)
        shown = self.launch(["--run-dir", str(run), "--status"], 0)
        view = json.loads(shown.stdout)["view"]
        self.assertEqual("gpt-5.6-terra", view["routes"]["task_planner"]["model"])
        self.assertNotIn("Model-route advisory", shown.stderr)

    def test_quota_model_answer_warns_after_save_and_rejected_answer_does_not(self):
        self.env.update(
            AUTOCODE_FIXTURE_MODE="no-human",
            AUTOCODE_FIXTURE_QUOTA_STAGE="plan_task",
            AUTOCODE_FIXTURE_QUOTA_MODEL="gpt-5.6-sol",
        )
        self.launch(["Build greeting", "--chat"], 2, answers="CLI\nyes\n")
        run = next((self.project / ".autocode/runs").iterdir())
        shown = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertEqual("route-task_planner", shown["needs"]["route"]["question_id"])
        self.assertEqual("quota", shown["needs"]["route"]["cause"])
        state_path = run / "state.json"
        before = state_path.read_bytes()
        args = ["--run-dir", str(run), "--answer", "route-task_planner=gpt-5.6-terra"]
        refused = self.launch([*args, "--resolver-token", "stale"], 2)
        self.assertNotIn("Model-route advisory", refused.stderr)
        self.assertEqual(before, state_path.read_bytes())
        result = self.launch(args, 0)
        self.assertIn("Model-route advisory: selected Planner -> Builder", result.stderr)
        self.assertIn("Saved; no agent launched", result.stdout)
        view = json.loads(self.launch(["--run-dir", str(run), "--status"], 0).stdout)["view"]
        self.assertEqual("gpt-5.6-terra", view["routes"]["task_planner"]["model"])
        # The quota stop's attempt was set aside, so resuming it is AutoCode's own step, not the person's (#4358).
        self.assertEqual(("continue", "--resume-paused"), (view["needs"]["kind"], view["needs"].get("action")))


if __name__ == "__main__":
    unittest.main()
