"""The isolated test runner is proven once, before the first Builder spends anything (#4238)."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_runner_readiness as readiness
import autocode_util as util
import autocode_verify as verify

from . import test_subprocess, test_task_preflight


class RunnerReadinessTests(unittest.TestCase):
    setUp = test_task_preflight.PreflightFixture.setUp

    def state(self):
        return {"status": "RUNNING", "settings": {"limits": {"tool_timeout_seconds": 30}}}

    def check(self, state, stage="builder"):
        saved = []
        result = readiness.check(state, self.workspace, self.run_dir, stage, lambda path, value: saved.append(path))
        return result, saved

    def test_the_first_builder_runs_one_nested_command_in_a_source_copy(self):
        state = self.state()
        with patch.object(verify, "scratch_run", wraps=verify.scratch_run) as execute:
            result, saved = self.check(state)
        execute.assert_called_once()
        self.assertEqual("compile", execute.call_args.kwargs["check_kind"])
        self.assertEqual("READY", result["status"])
        self.assertEqual("READY", state["runner_readiness"]["status"])
        self.assertEqual([], state["runner_readiness"]["errors"])
        receipt = json.loads(Path(state["runner_readiness"]["receipt"]).read_text())
        self.assertEqual(0, receipt["check"]["exit_code"])
        self.assertFalse(receipt["provider_sandbox_attested"])
        self.assertEqual(
            util.file_hash(state["runner_readiness"]["receipt"]), state["runner_readiness"]["receipt_sha256"]
        )
        self.assertIn(self.run_dir / "state.json", saved)
        self.assertNotIn("task_preflight", state)  # the configured prerequisite record stays its own
        self.assertNotIn("regression_proof", state)

    def test_later_builder_rounds_and_parallel_builders_reuse_the_result(self):
        state = self.state()
        self.check(state)
        with patch.object(verify, "scratch_run") as execute:
            for stage in ("builder", "orchestrator", "builder"):
                self.assertIsNone(self.check(state, stage)[0])
        execute.assert_not_called()

    def test_another_runner_or_a_changed_receipt_checks_again(self):
        for change in ("identity", "receipt"):
            with self.subTest(change=change):
                state = self.state()
                self.check(state)
                if change == "identity":
                    state["runner_readiness"]["identity"] = {
                        **state["runner_readiness"]["identity"],
                        "controller_python": "/elsewhere/python",
                    }
                else:
                    Path(state["runner_readiness"]["receipt"]).write_text("{}")
                with patch.object(verify, "scratch_run", wraps=verify.scratch_run) as execute:
                    self.assertEqual("READY", self.check(state)[0]["status"])
                execute.assert_called_once()

    def test_a_runner_that_cannot_run_the_nested_command_stops_before_the_builder(self):
        for receipt in (
            {"exit_code": 1, "tail": "nested runner denied", "timed_out": False},
            {"exit_code": 0, "tail": "", "timed_out": False},
            {"exit_code": 0, "tail": "", "timed_out": True},
        ):
            with self.subTest(receipt=receipt):
                state = self.state()
                with patch.object(verify, "scratch_run", return_value=receipt):
                    with self.assertRaises(util.Paused) as stopped:
                        self.check(state)
                self.assertEqual("PAUSED_TASK_PREFLIGHT", stopped.exception.status)
                self.assertEqual("BLOCKED", state["runner_readiness"]["status"])
                saved = json.loads(Path(state["runner_readiness"]["receipt"]).read_text())
                self.assertEqual(receipt, saved["check"])
                # A blocked result is never reused: the resume after a repair checks again.
                with patch.object(verify, "scratch_run", wraps=verify.scratch_run) as execute:
                    self.assertEqual("READY", self.check(state)[0]["status"])
                execute.assert_called_once()

    def test_other_stages_run_no_runner_check(self):
        for stage in ("requirements_gather", "draft_plan", "plan_task", "tester", "review_completion", "resolve"):
            with self.subTest(stage=stage), patch.object(verify, "scratch_run") as execute:
                state = self.state()
                self.assertIsNone(self.check(state, stage)[0])
                execute.assert_not_called()
                self.assertNotIn("runner_readiness", state)

    def test_a_pending_pause_runs_nothing(self):
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "pause-requested").touch()
        with patch.object(verify, "scratch_run") as execute:
            with self.assertRaises(util.Paused) as stopped:
                self.check(self.state())
        self.assertEqual("PAUSED_REQUESTED", stopped.exception.status)
        execute.assert_not_called()

    def test_uncertain_process_ownership_is_not_turned_into_a_result(self):
        error = verify.command_receipt.OwnershipUncertain("keeper still owns a command")
        state = self.state()
        with patch.object(verify, "scratch_run", side_effect=error):
            with self.assertRaises(verify.command_receipt.OwnershipUncertain):
                self.check(state)
        self.assertNotIn("runner_readiness", state)


class RunnerReadinessCliTests(unittest.TestCase):
    setUp = test_subprocess.SubprocessFlow.setUp
    launch = test_subprocess.SubprocessFlow.launch
    saved = test_subprocess.SubprocessFlow.saved
    new_run_engine_args = ("--engine", "codex")

    def test_a_run_checks_its_runner_once_before_the_builder_and_completes(self):
        self.env["AUTOCODE_FIXTURE_MODE"] = "no-human"
        self.launch(["Build greeting", "--chat"], 0, answers="CLI\nyes\n")
        run, state = self.saved()
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertEqual("READY", state["runner_readiness"]["status"])
        self.assertEqual("builder", state["runner_readiness"]["stage"])
        self.assertEqual(1, len(list((run / "runner-readiness").glob("*/receipt.json"))))
        builder = next(row for row in state["stages"] if row["stage"] == "builder")
        self.assertLess(state["runner_readiness"]["checked_at"], builder["started_at"])


if __name__ == "__main__":
    unittest.main()
