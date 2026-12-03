"""Pending-only intervention submission tests with no competing state writer."""

import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autocode_interventions as interventions
import autocode_run_messages as run_messages
import autocode_stop as stop
import autocode_support as support

from tests.test_util_windows import FakeMsvcrt


def submit_in_process(workspace, run_dir, request_id):
    interventions.submit(Path(workspace), Path(run_dir), request_id=request_id, kind="feedback", text=request_id)


class AdmissionPauseIdentityTests(unittest.TestCase):
    def test_only_the_known_inbox_admission_pause_is_transient(self):
        reason = "Queued intervention must be applied before this action; explicitly continue."
        self.assertTrue(interventions.pending_admission_pause("PAUSED_INTERVENTION_PENDING", reason))
        for status, cause in (
            ("PAUSED_COST_LIMIT", reason),
            ("PAUSED_INTERVENTION_PENDING", "Intervention inbox is unreadable"),
            ("PAUSED_INTERVENTION_PENDING", reason + " Another hold remains."),
            ("PAUSED_INTERVENTION_PENDING", None),
            (None, reason),
        ):
            with self.subTest(status=status, cause=cause):
                self.assertFalse(interventions.pending_admission_pause(status, cause))


class InterventionTests(unittest.TestCase):
    def test_bound_coordinated_plan_message_is_admitted_without_changing_explicit_workflow_settings(self):
        state = json.loads(self.state_path.read_text())
        state["intervention_capability"] = {"supports_messages": True, "supports_message_context": True}
        self.state_path.write_text(json.dumps(state))
        before = self.state_path.read_bytes()
        context = {
            "kind": "coordinated_plan",
            "participants": [{"target": "api", "status": "AWAITING_GOAL_APPROVAL", "plan": {"token": "plan-1"}}],
            "approval": {"identity": "a" * 64, "publication": "Draft PR only"},
        }
        reply = interventions.submit(
            self.workspace, self.run, request_id="plan-reply", kind="message", text="yes coplete", context=context
        )
        self.assertTrue(reply["accepted"])
        self.assertEqual(context, reply["receipt"]["context"])
        self.assertEqual(before, self.state_path.read_bytes())
        with self.assertRaisesRegex(interventions.InterventionError, "cannot accept a live conversation"):
            interventions.submit(self.workspace, self.run, request_id="plain", kind="message", text="hello")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd(), prefix=".tmp-")  # git-ignored (#668)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "registry-home"
        self.environment = patch.dict(os.environ, {"AUTOCODE_HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        self.run = self.workspace / ".autocode/runs/fixture"
        self.run.mkdir(parents=True)
        self.state_path = self.run / "state.json"
        self.state_path.write_text(
            json.dumps(
                {
                    "version": 3,
                    "workspace": str(self.workspace),
                    "task": "fixture",
                    "status": "RUNNING",
                    "goal_contract": {"revision": 2, "hash": "goal-hash"},
                }
            )
        )
        self.entry = [sys.executable, str(Path(__file__).resolve().parents[1] / "tools" / "autocode.py")]

    def cli(self, *args):
        return subprocess.run(
            [*self.entry, "intervention", *args],
            cwd=self.root,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_admission_emits_the_identifiable_pending_inbox_boundary(self):
        interventions.submit(self.workspace, self.run, request_id="pause", kind="pause", text="")
        with self.assertRaises(support.Paused) as stopped:
            with interventions.admission(self.run):
                self.fail("an accepted pause must refuse admission")
        self.assertTrue(interventions.pending_admission_pause(stopped.exception.status, str(stopped.exception)))

    def test_busy_workspace_submission_via_cli_preserves_state(self):
        before = self.state_path.read_bytes()
        with support.workspace_lock(self.workspace):
            feedback = self.cli(
                "submit",
                "--workspace",
                str(self.workspace),
                "--run-dir",
                str(self.run),
                "--request-id",
                "feedback-1",
                "--kind",
                "feedback",
                "--text",
                "Keep the draft",
                "--json",
            )
            pause = self.cli(
                "submit",
                "--workspace",
                str(self.workspace),
                "--run-dir",
                str(self.run),
                "--request-id",
                "pause-1",
                "--kind",
                "pause",
                "--json",
            )
        self.assertEqual(0, feedback.returncode, feedback.stdout + feedback.stderr)
        self.assertEqual(0, pause.returncode, pause.stdout + pause.stderr)
        receipt = json.loads(feedback.stdout)["receipt"]
        self.assertEqual("r2:goal-hash", receipt["observed_goal_token"])
        self.assertTrue(receipt["boundary_pause_requested"])
        self.assertEqual(before, self.state_path.read_bytes())
        inspected = self.cli("inspect", "--workspace", str(self.workspace), "--run-dir", str(self.run), "--json")
        self.assertEqual(0, inspected.returncode, inspected.stdout + inspected.stderr)
        payload = json.loads(inspected.stdout)
        self.assertEqual("pending_only", payload["consumer"])
        self.assertEqual(["feedback-1", "pause-1"], [item["id"] for item in payload["requests"]])

    def test_a_pause_that_stops_now_is_queued_seen_by_the_supervisor_and_applied_with_a_plain_reason(self):
        # #3263: Stop used to wait for the running step to finish, up to its hour-long limit.
        self.assertFalse(interventions.stop_now_requested(self.run))
        interventions.submit(self.workspace, self.run, request_id="later", kind="pause", text="")
        self.assertFalse(interventions.stop_now_requested(self.run), "a boundary pause lets the step finish")
        result = self.cli(
            "submit",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
            "--request-id",
            "now",
            "--kind",
            "pause",
            "--now",
            "--json",
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIs(True, json.loads(result.stdout)["receipt"]["now"])
        self.assertTrue(interventions.stop_now_requested(self.run))
        with self.assertRaisesRegex(interventions.InterventionError, "different payload"):
            interventions.submit(self.workspace, self.run, request_id="now", kind="pause", text="")
        with self.assertRaisesRegex(
            interventions.InterventionError, "Only a pause or a message can end the current step now"
        ):
            interventions.submit(self.workspace, self.run, request_id="f", kind="feedback", text="x", now=True)

        state = json.loads(self.state_path.read_text())
        consumed = interventions.consume(
            self.run,
            state,
            write_state=lambda: support.atomic_json(self.state_path, state),
            apply_feedback=lambda *_: None,
        )
        stop.boundary_effects(state, consumed, lambda: "at")
        self.assertEqual("PAUSED_INTERVENTION", state["status"])
        self.assertEqual(stop.STOPPED_NOW_REASON, state["stop_reason"])
        self.assertIn("Stopped by you", state["stop_reason"])
        self.assertFalse(interventions.stop_now_requested(self.run))

    def test_an_unreadable_inbox_holds_no_stop_now(self):
        (self.run / interventions.INBOX_NAME).write_text("{not json")
        self.assertFalse(interventions.stop_now_requested(self.run))
        (self.run / interventions.INBOX_NAME).write_text(
            json.dumps({"version": 1, "requests": [{"id": "s", "kind": "stop", "now": True}]})
        )
        self.assertFalse(interventions.stop_now_requested(self.run), "only a pause or a message carries now")

    def test_a_message_sent_now_ends_the_running_step_and_is_held_by_the_supervisor(self):
        # #3259: "Send now" ends the running step through the same supervisor check as Stop now.
        interventions.submit(self.workspace, self.run, request_id="later", kind="pause", text="")
        self.assertFalse(interventions.stop_now_requested(self.run))
        with self.assertRaisesRegex(interventions.InterventionError, "Only a pause or a message"):
            interventions.submit(self.workspace, self.run, request_id="s", kind="stop", text="", now=True)
        receipt = interventions._payload("m", "message", "Also add a flag", now=True)
        self.assertEqual({"id": "m", "kind": "message", "text": "Also add a flag", "now": True}, receipt)
        inbox = self.run / interventions.INBOX_NAME
        document = json.loads(inbox.read_text())
        document["requests"].append(
            {
                **receipt,
                "order": 2,
                "submitted_at": "at",
                "boundary_pause_requested": True,
                "message_id": "run-message-m",
            }
        )
        inbox.write_text(json.dumps(document))
        self.assertEqual(
            ["later", "m"], [row["id"] for row in interventions.inspect(self.workspace, self.run)["requests"]]
        )
        self.assertTrue(interventions.stop_now_requested(self.run))

    def test_a_message_sent_now_is_answered_at_the_ended_step_without_a_pause(self):
        # #3259: the supervisor ended the step and saved the "Stopped by you" pause; the message sent now
        # turns that boundary straight into the Requirements conversation, returning to the ended step.
        def stopped():
            return {
                "status": "PAUSED_INTERVENTION",
                "phase": "EXECUTING",
                "stop_reason": stop.STOPPED_NOW_REASON,
                "next_stage": "builder",
                "settings": {"spec_first": True},
            }

        receipt = {"id": "m", "kind": "message", "text": "Also add a flag", "now": True, "submitted_at": "at"}
        state = stopped()
        run_messages.receive(state, receipt)
        stop.boundary_effects(state, [receipt], lambda: "at")
        self.assertEqual(("RUNNING", "requirements_gather"), (state["status"], state["next_stage"]))
        event = run_messages.active(state)
        self.assertEqual(("Also add a flag", "builder"), (event["text"], event["return_stage"]))
        self.assertNotIn("pause_intent", state)

        later = {key: value for key, value in receipt.items() if key != "now"}
        state = stopped()
        run_messages.receive(state, later)
        stop.boundary_effects(state, [later], lambda: "at")
        self.assertEqual(("PAUSED_INTERVENTION", stop.STOPPED_NOW_REASON), (state["status"], state["stop_reason"]))
        self.assertIsNone(run_messages.active(state), "a message for the next boundary leaves the person's stop")

        state = stopped()
        run_messages.receive(state, receipt)
        pause = {"id": "p", "kind": "pause", "text": "", "now": True}
        stop.boundary_effects(state, [pause, receipt], lambda: "at")
        self.assertEqual("PAUSED_INTERVENTION", state["status"], "a person's pause in the same batch still holds")

    def test_idempotent_retry_and_conflict_do_not_change_history(self):
        first = interventions.submit(self.workspace, self.run, request_id="same", kind="feedback", text="Original")
        before = (self.run / interventions.INBOX_NAME).read_bytes()
        repeated = interventions.submit(self.workspace, self.run, request_id="same", kind="feedback", text="Original")
        self.assertTrue(repeated["idempotent"])
        self.assertEqual(first["receipt"], repeated["receipt"])
        self.assertEqual(before, (self.run / interventions.INBOX_NAME).read_bytes())
        with self.assertRaisesRegex(interventions.InterventionError, "different payload"):
            interventions.submit(self.workspace, self.run, request_id="same", kind="feedback", text="Changed")
        self.assertEqual(before, (self.run / interventions.INBOX_NAME).read_bytes())

    def test_applied_idempotent_retry_returns_original_receipt_and_rejects_conflict(self):
        first = interventions.submit(self.workspace, self.run, request_id="applied", kind="feedback", text="Original")
        state = json.loads(self.state_path.read_text())

        def write_state():
            support.atomic_json(self.state_path, state)

        interventions.consume(self.run, state, write_state=write_state, apply_feedback=lambda *_: None)
        repeated = interventions.submit(
            self.workspace, self.run, request_id="applied", kind="feedback", text="Original"
        )
        self.assertTrue(repeated["idempotent"])
        self.assertEqual("already_applied", repeated["consumer"])
        self.assertEqual(first["receipt"], repeated["receipt"])
        self.assertEqual([], interventions.inspect(self.workspace, self.run)["requests"])
        with self.assertRaisesRegex(interventions.InterventionError, "different payload"):
            interventions.submit(self.workspace, self.run, request_id="applied", kind="pause", text="")

    def test_empty_inbox_recovery_clears_applied_acknowledgement_marker(self):
        state = json.loads(self.state_path.read_text())
        state["applied_interventions"] = [
            {
                "id": "recovered",
                "kind": "pause",
                "text": "",
                "order": 1,
                "submitted_at": "then",
                "observed_goal_token": None,
                "boundary_pause_requested": True,
                "applied_at": "now",
            }
        ]
        state["intervention_ack_pending"] = ["recovered"]
        writes = []

        def write_state():
            writes.append(True)
            support.atomic_json(self.state_path, state)

        self.assertEqual(
            [], interventions.consume(self.run, state, write_state=write_state, apply_feedback=lambda *_: None)
        )
        self.assertEqual([True], writes)
        self.assertNotIn("intervention_ack_pending", state)
        self.assertNotIn("intervention_ack_pending", json.loads(self.state_path.read_text()))

    def test_multiprocess_submissions_are_all_durable_and_ordered(self):
        workers = [
            multiprocessing.Process(
                target=submit_in_process, args=(str(self.workspace), str(self.run), f"request-{index}")
            )
            for index in range(6)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(10)
            self.assertEqual(0, worker.exitcode)
        requests = interventions.inspect(self.workspace, self.run)["requests"]
        self.assertEqual({f"request-{index}" for index in range(6)}, {item["id"] for item in requests})
        self.assertEqual(list(range(1, 7)), sorted(item["order"] for item in requests))

    def test_symlinked_inbox_and_invalid_target_cannot_write_outside_run(self):
        outside = self.root / "outside.json"
        outside.write_text("outside")
        (self.run / interventions.INBOX_NAME).symlink_to(outside)
        with self.assertRaisesRegex(interventions.InterventionError, "must not be a symlink"):
            interventions.submit(self.workspace, self.run, request_id="bad", kind="pause", text="")
        self.assertEqual("outside", outside.read_text())
        outside_run = self.root / "outside-run"
        outside_run.mkdir()
        with self.assertRaisesRegex(interventions.InterventionError, "contained"):
            interventions.submit(self.workspace, outside_run, request_id="bad", kind="pause", text="")

    def test_write_failure_and_read_only_inspection_are_honest(self):
        before_state = self.state_path.read_bytes()
        before_entries = sorted(path.relative_to(self.run) for path in self.run.iterdir())
        self.assertEqual([], interventions.inspect(self.workspace, self.run)["requests"])
        self.assertEqual(before_entries, sorted(path.relative_to(self.run) for path in self.run.iterdir()))
        self.assertEqual(before_state, self.state_path.read_bytes())
        with patch.object(interventions.util, "atomic_json", side_effect=OSError("full")):
            with self.assertRaisesRegex(interventions.InterventionError, "update failed"):
                interventions.submit(self.workspace, self.run, request_id="failed", kind="pause", text="")
        self.assertFalse((self.run / interventions.INBOX_NAME).exists())

    def test_corrupt_inbox_and_lock_contention_do_not_acknowledge_submission(self):
        inbox = self.run / interventions.INBOX_NAME
        inbox.write_text(json.dumps({"version": 1, "requests": [{}]}))
        with self.assertRaisesRegex(interventions.InterventionError, "invalid or duplicate"):
            interventions.submit(self.workspace, self.run, request_id="bad", kind="pause", text="")
        self.assertEqual(json.dumps({"version": 1, "requests": [{}]}), inbox.read_text())
        inbox.unlink()

        def blocked_lock(_handle, *, blocking=False):
            if not blocking:
                raise BlockingIOError()

        with (
            patch.object(interventions, "LOCK_TIMEOUT_SECONDS", 0),
            patch.object(interventions.util, "lock_file", side_effect=blocked_lock),
        ):
            with self.assertRaisesRegex(interventions.InterventionError, "busy"):
                interventions.submit(self.workspace, self.run, request_id="blocked", kind="pause", text="")
        self.assertFalse(inbox.exists())

    def test_a_busy_inbox_reports_busy_with_the_windows_lock(self):
        # msvcrt refuses to unlock a byte range its handle never locked, so a wait that times out
        # must not try to: that refusal would replace "busy" (#698).
        with (
            patch.object(interventions.util, "_WINDOWS", True),
            patch.dict(sys.modules, {"msvcrt": FakeMsvcrt()}),
            patch.object(interventions, "LOCK_TIMEOUT_SECONDS", 0),
            (self.run / interventions.LOCK_NAME).open("a+") as holder,
        ):
            interventions.util.lock_file(holder)
            with self.assertRaisesRegex(interventions.InterventionError, "busy"):
                interventions.submit(self.workspace, self.run, request_id="blocked", kind="pause", text="")
            interventions.util.unlock_file(holder)
        self.assertFalse((self.run / interventions.INBOX_NAME).exists())

    def test_malformed_optional_goal_contract_returns_a_receipt_without_a_token(self):
        self.state_path.write_text(
            json.dumps(
                {
                    "version": 3,
                    "workspace": str(self.workspace),
                    "task": "fixture",
                    "status": "RUNNING",
                    "goal_contract": {"unexpected": "shape"},
                }
            )
        )
        result = self.cli(
            "submit",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
            "--request-id",
            "malformed-contract",
            "--kind",
            "pause",
            "--json",
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIsNone(json.loads(result.stdout)["receipt"]["observed_goal_token"])

    def test_withdraw_removes_only_unconsumed_pending_request(self):
        submit_res = self.cli(
            "submit",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
            "--request-id",
            "req-1",
            "--kind",
            "feedback",
            "--text",
            "Never mind",
            "--json",
        )
        self.assertEqual(0, submit_res.returncode, submit_res.stdout + submit_res.stderr)
        withdraw_res = self.cli(
            "withdraw",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
            "--request-id",
            "req-1",
            "--json",
        )
        self.assertEqual(0, withdraw_res.returncode, withdraw_res.stdout + withdraw_res.stderr)
        payload = json.loads(withdraw_res.stdout)
        self.assertEqual("withdraw", payload["operation"])
        self.assertTrue(payload["withdrawn"])
        self.assertEqual(0, payload["pending_count"])
        self.assertEqual([], interventions.inspect(self.workspace, self.run)["requests"])
        # Unknown request returns request_not_found.
        missing = self.cli(
            "withdraw",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
            "--request-id",
            "req-1",
            "--json",
        )
        self.assertEqual(2, missing.returncode)
        self.assertEqual("request_not_found", json.loads(missing.stdout)["error"]["code"])
        # Already consumed request returns already_applied.
        state = json.loads(self.state_path.read_text())
        state["applied_interventions"] = [{"id": "req-consumed", "kind": "feedback", "text": "done"}]
        self.state_path.write_text(json.dumps(state))
        consumed = self.cli(
            "withdraw",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run),
            "--request-id",
            "req-consumed",
            "--json",
        )
        self.assertEqual(2, consumed.returncode)
        self.assertEqual("already_applied", json.loads(consumed.stdout)["error"]["code"])


if __name__ == "__main__":
    unittest.main()
