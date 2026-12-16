"""A lost supervised checkpoint has a safe, bound public reconciliation action."""

import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_client_actions as client
import autocode_run_view as run_view

from .test_liveness import inspection, metadata


def checkpoint():
    return {
        "status": "RUNNING",
        "workspace": "/w",
        "run_dir": "/r",
        "settings": {"engine": "opencode", "provider": "kilocode", "limits": {"max_cost_usd": 0.75}},
        "active_stage": {
            "stage": "review_change",
            "role": "tester",
            "iteration": 1,
            "output": "/r/iterations/001/review-change-01.json",
            "events": "/r/iterations/001/review-change-01.jsonl",
            "supervision": metadata(),
        },
    }


class CheckpointReconciliationTests(unittest.TestCase):
    def test_confirmed_dead_supervision_names_a_private_model_free_action(self):
        state = checkpoint()
        before = copy.deepcopy(state)
        fresh = inspection(state["active_stage"]["supervision"], owner=False, keeper=False, provider=False)
        view = run_view.view(state, run_dir=Path("/r"), workspace=Path("/w"), liveness=fresh)
        command = client.named(view, Path("/w"), Path("/r"))
        self.assertEqual(["--reconcile-only", "-"], command.argv)
        self.assertTrue(command.env.get("AUTOCODE_RECONCILE_ONLY_TOKEN"))
        self.assertEqual("continue", view["needs"]["kind"])
        self.assertEqual(before, state, "The status projection must remain read-only")

    def test_the_reconciliation_parses_inside_the_durable_worker_envelope(self):
        # A durable run takes this offer through `worker launch`, whose service runs the action with the
        # envelope's own words appended. The reconcile check refused --worker-receipt, so a run whose worker
        # was lost could never be reconciled (#4380, S5 on the real host).
        import autocode_args
        import autocode_configure

        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / "run"
            run.mkdir()
            envelope = ["--no-chat", "--workspace", directory, "--run-dir", str(run)]
            argv = ["--reconcile-only", "-", *envelope, "--worker-receipt", str(Path(directory) / "r.json")]
            with mock.patch.dict(os.environ, {"AUTOCODE_RECONCILE_ONLY_TOKEN": "checkpoint-v1:" + "0" * 64}):
                args, _ = autocode_args.parse(None, argv, autocode_configure.DEFAULT_ROLE_MODELS)
        self.assertEqual("checkpoint-v1:" + "0" * 64, args.reconcile_only)

    def test_live_unknown_or_finished_supervision_does_not_offer_reconciliation(self):
        for fault in (
            "live_owner",
            "live_keeper",
            "live_provider",
            "unknown",
            "finished",
            "runner_check",
            "visual",
            "durable",
            "malformed_native",
        ):
            with self.subTest(fault=fault):
                state = checkpoint()
                fresh = inspection(state["active_stage"]["supervision"], owner=False, keeper=False, provider=False)
                if fault.startswith("live_"):
                    fresh[fault.removeprefix("live_")]["alive"] = True
                elif fault == "unknown":
                    fresh["owner"] = {"checked": False, "alive": None}
                elif fault == "finished":
                    state["active_stage"]["finished_at"] = "2026-10-27T17:35:00Z"
                elif fault == "malformed_native":
                    state["task"] = "VISUAL_REVIEW_PROFILE={}"
                elif fault == "durable":
                    state["execution"] = {"mode": "durable_local"}
                elif fault == "visual":
                    state["ui_run"] = "/original/native-handoff"
                else:
                    state["active_runner_check"] = {"stage": "check"}
                view = run_view.view(state, run_dir=Path("/r"), workspace=Path("/w"), liveness=fresh)
                self.assertNotIn("--reconcile-only", view.get("next_command") or "")

    def test_controller_liveness_and_changed_checkpoint_reject_stale_authority(self):
        import autocode_checkpoint_reconciliation as reconciliation

        state = checkpoint()
        fresh = inspection(state["active_stage"]["supervision"], owner=False, keeper=False, provider=False)
        for kind in ("running", "busy", "unknown", "ready"):
            self.assertIsNone(reconciliation.offer(state, fresh, controller={"kind": kind}))
        self.assertIsNotNone(reconciliation.offer(state, fresh, controller={"kind": "ended"}))
        expected = reconciliation.token(state)
        for key, value in (
            ("settings", {}),
            ("active_seconds", 1),
            ("source_revision", "changed"),
            ("goal_contract", {"changed": True}),
        ):
            changed = copy.deepcopy(state)
            changed[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "checkpoint changed"):
                reconciliation.decision(changed, expected, fresh)

    def test_durable_local_reconciles_only_when_service_is_confirmed_absent_and_controller_ended(self):
        import autocode_checkpoint_reconciliation as reconciliation

        state = checkpoint()
        prior_execution = {"version": 1, "mode": "durable_local", "adapter": "systemd_user", "launch_id": "old-svc"}
        state["execution"] = copy.deepcopy(prior_execution)
        fresh = inspection(state["active_stage"]["supervision"], owner=False, keeper=False, provider=False)
        # Live, unknown, or uninspected durable service stays refused.
        for exec_obs, ctrl in (
            (None, {"kind": "ended"}),
            ({"checked": False, "present": None}, {"kind": "ended"}),
            ({"checked": True, "present": True}, {"kind": "ended"}),
            ({"checked": True, "present": False}, {"kind": "running"}),
            ({"checked": True, "present": False}, None),
        ):
            with self.subTest(exec_obs=exec_obs, ctrl=ctrl):
                view = run_view.view(
                    state,
                    run_dir=Path("/r"),
                    workspace=Path("/w"),
                    liveness=fresh,
                    controller=ctrl,
                    execution_inspection=exec_obs,
                )
                self.assertNotIn("--reconcile-only", view.get("next_command") or "")
        # Positively absent service + ended controller offers --reconcile-only - and settles against pre-bind execution.
        gone = {"checked": True, "present": False, "boot_matches": True}
        view = run_view.view(
            state,
            run_dir=Path("/r"),
            workspace=Path("/w"),
            liveness=fresh,
            controller={"kind": "ended"},
            execution_inspection=gone,
        )
        command = client.named(view, Path("/w"), Path("/r"))
        self.assertEqual(["--reconcile-only", "-"], command.argv)
        self.assertEqual("Interrupted", view["status_label"])
        self.assertNotIn("Work is in progress", view["explanation"]["explanation"])
        expected_token = reconciliation.token(state)
        # Simulate worker_binding.bind overwriting state["execution"] with a new service id before decision runs.
        rebound = copy.deepcopy(state)
        rebound["execution"] = {**prior_execution, "launch_id": "new-svc"}
        changed = reconciliation.decision(
            rebound, expected_token, fresh, prior_execution=prior_execution, execution_inspection=gone
        )
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", changed["status"])
        # Still refuses if fresh inspection finds the prior service still present or uninspected.
        for bad_obs in (None, {"checked": True, "present": True}, {"checked": False, "present": None}):
            with self.assertRaisesRegex(ValueError, "dead supervision"):
                reconciliation.decision(
                    rebound, expected_token, fresh, prior_execution=prior_execution, execution_inspection=bad_obs
                )


class CheckpointCliTests(unittest.TestCase):
    """Real CLI control calls, with no installed provider required or model launched."""

    def setUp(self):
        import json
        import subprocess
        import tempfile

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        self.run = self.workspace / ".autocode/runs/interrupted"
        self.run.mkdir(parents=True)
        self.path = self.run / "state.json"
        self.state = checkpoint()
        self.state.update(
            version=3,
            task="Review the existing patch",
            workspace=str(self.workspace),
            run_dir=str(self.run),
            iteration=1,
            sessions={},
            stages=[],
            active_seconds=123.0,
            automatic_recoveries_since_resume=2,
            automatic_timeout_recoveries=[{"attempt": "retained", "seconds": 30}],
            recovery_grants=[{"count": 1, "reason": "prior owner grant"}],
        )
        self.state["settings"]["provider"] = "provider-that-is-not-installed"
        self.state["active_stage"]["output"] = str(self.run / "iterations/001/review-change-01.json")
        self.state["active_stage"]["events"] = str(self.run / "iterations/001/review-change-01.jsonl")
        saved = self.state["active_stage"]["supervision"]
        saved["receipt"] = str(self.run / "missing-receipt.json")
        for role in ("owner", "keeper", "provider"):
            saved[role]["pid"] = 2**22 - 1
        self.path.write_text(json.dumps(self.state))
        # Real interrupted Kilo launches retain command metadata larger than a controller receipt.
        (self.run / "active-processes.json").write_text(
            json.dumps(
                {
                    "command": ["provider", "x" * 32768],
                    "processes": [saved["provider"]],
                }
            )
        )
        self.source = self.workspace / "source.txt"
        self.source.write_text("retained partial work\n")

    def invoke(self, *args, env=None):
        import os
        import subprocess
        import sys

        return subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "tools/autocode.py"),
                "--workspace",
                str(self.workspace),
                "--run-dir",
                str(self.run),
                *args,
            ],
            env={**os.environ, **(env or {})},
            text=True,
            capture_output=True,
            timeout=30,
        )

    def test_named_control_pauses_without_provider_configuration_or_usage_reset(self):
        import json

        status = self.invoke("--status", "--json")
        self.assertEqual(0, status.returncode, status.stderr)
        data = json.loads(status.stdout)
        view = data["view"]
        command = client.named(view, self.workspace, self.run)
        self.assertEqual(["--reconcile-only", "-"], command.argv)
        result = self.invoke(*command.argv, "--json", env=command.env)
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["result"]["saved"])
        self.assertFalse(payload["view"]["done"])
        # Unconfirmed cleanup is an internal block, not a request to discard or retry the attempt.
        self.assertIsNone(payload["view"]["needs"])
        self.assertIsNone(payload["view"]["next_command"])
        self.assertEqual("blocked", payload["view"]["recovery"]["category"])
        self.assertNotIn("retries", payload["view"]["recovery"]["what_happened"])
        current = json.loads(self.path.read_text())
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", current["status"], result.stdout + result.stderr)
        for key in (
            "settings",
            "active_stage",
            "active_seconds",
            "automatic_recoveries_since_resume",
            "automatic_timeout_recoveries",
            "recovery_grants",
        ):
            self.assertEqual(self.state[key], current[key], key)
        self.assertEqual("retained partial work\n", self.source.read_text())
        self.assertFalse((self.run / "iterations").exists(), "No provider or report artifact may be created")

    def test_terminal_client_takes_the_named_metadata_control_without_retry(self):
        import json
        import sys

        from autocode_chat_client import ChatClient

        view = json.loads(self.invoke("--status", "--json").stdout)["view"]
        chat = ChatClient(
            self.workspace,
            self.run,
            command=[sys.executable, str(Path(__file__).resolve().parents[1] / "tools/autocode.py")],
        )
        self.addCleanup(chat.close)
        chat.take(client.named(view, self.workspace, self.run))
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", json.loads(self.path.read_text())["status"])
        self.assertFalse((self.run / "iterations").exists())

    def test_stale_token_and_combined_settings_refuse_without_saving(self):
        import autocode_checkpoint_reconciliation as reconciliation

        token = reconciliation.token(self.state)
        original = self.path.read_bytes()
        for args in (
            ("--reconcile-only", "stale"),
            ("--reconcile-only", token, "--max-cost-usd", "100"),
            ("--reconcile-only", token, "--resume-paused"),
        ):
            with self.subTest(args=args[:1]):
                result = self.invoke(*args)
                self.assertEqual(2, result.returncode)
                self.assertEqual(original, self.path.read_bytes(), result.stderr + result.stdout)

    def test_process_revived_since_view_refuses_without_replay(self):
        import json
        import os

        import autocode_checkpoint_reconciliation as reconciliation
        import autocode_process as processes

        # A stale view cannot authorize classification if a role is live now.
        live = processes.identity(processes.process_table({os.getpid()})[os.getpid()])
        self.state["active_stage"]["supervision"]["provider"] = live
        self.path.write_text(json.dumps(self.state))
        original = self.path.read_bytes()
        result = self.invoke("--reconcile-only", reconciliation.token(self.state))
        self.assertEqual(2, result.returncode)
        current = json.loads(self.path.read_text())
        self.assertEqual("RUNNING", current["status"], result.stderr + result.stdout)
        self.assertEqual(original, self.path.read_bytes())

    def test_pending_stop_is_preserved_and_refuses_reconciliation(self):
        import autocode_checkpoint_reconciliation as reconciliation
        import autocode_interventions as interventions

        interventions.submit(self.workspace, self.run, request_id="owner-stop", kind="stop", text="")
        original = self.path.read_bytes()
        result = self.invoke("--reconcile-only", reconciliation.token(self.state))
        self.assertEqual(2, result.returncode)
        self.assertIn("stop is pending", result.stderr.lower())
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual("owner-stop", interventions.pending(self.run)[0]["id"])

    def _spawn_detached(self):
        import subprocess
        import sys

        proc = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )

        def cleanup():
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

        self.addCleanup(cleanup)
        return proc

    def test_verification_timeout_running_runner_check_reconciles_only_when_detached_worker_exits(self):
        """A verification check left RUNNING reconciles to PAUSED_VERIFICATION_UNCERTAIN only after worker exit (#4620)."""
        import json

        import autocode_checkpoint_reconciliation as reconciliation
        import autocode_process as processes

        worker = self._spawn_detached()
        sentinel = self._spawn_detached()
        worker_id = processes.identity(processes.process_table({worker.pid})[worker.pid])
        dead_owner = {"pid": 2**22 - 2, "birth_identity": 100.0, "started": "saved"}
        dead_keeper = {"pid": 2**22 - 3, "birth_identity": 101.0, "started": "saved"}
        self.state.pop("active_stage", None)
        self.state["status"] = "RUNNING"
        self.state["active_runner_check"] = {
            "stage": "regression_proof",
            "summary": "Running regression proof",
            "started_at": "2026-12-16T00:00:00Z",
            "processes": [dead_owner],
            "supervision": {
                "schema": 1,
                "nonce": "b" * 32,
                "receipt": str(self.run / "missing-check-receipt.json"),
                "owner": dead_owner,
                "keeper": dead_keeper,
                "provider": worker_id,
                "started_at": "2026-12-16T00:00:00Z",
            },
        }
        (self.run / "active-processes.json").unlink(missing_ok=True)
        self.path.write_text(json.dumps(self.state))

        # While the detached verification worker is still alive, status must NOT offer reconciliation and CLI refuses.
        live_status = self.invoke("--status", "--json")
        self.assertEqual(0, live_status.returncode, live_status.stderr)
        live_view = json.loads(live_status.stdout)["view"]
        self.assertNotIn("--reconcile-only", live_view.get("next_command") or "")
        refused = self.invoke("--reconcile-only", reconciliation.token(self.state))
        self.assertEqual(2, refused.returncode)
        self.assertEqual("RUNNING", json.loads(self.path.read_text())["status"])
        self.assertIsNone(sentinel.poll())

        # Once the detached worker exits (sentinel stays alive), status offers --reconcile-only without mutating state.
        worker.stdin.close()
        worker.wait(timeout=5)
        before = self.path.read_bytes()
        status = self.invoke("--status", "--json")
        self.assertEqual(0, status.returncode, status.stderr)
        self.assertEqual(before, self.path.read_bytes(), "Status read must stay read-only")
        view = json.loads(status.stdout)["view"]
        command = client.named(view, self.workspace, self.run)
        self.assertEqual(["--reconcile-only", "-"], command.argv)

        reconciled = self.invoke(*command.argv, "--json", env=command.env)
        self.assertEqual(0, reconciled.returncode, reconciled.stderr + reconciled.stdout)
        payload = json.loads(reconciled.stdout)
        self.assertEqual("PAUSED_VERIFICATION_UNCERTAIN", payload["view"]["status"])
        self.assertFalse(payload["view"]["done"])
        current = json.loads(self.path.read_text())
        self.assertEqual("PAUSED_VERIFICATION_UNCERTAIN", current["status"])
        self.assertEqual(self.state["active_runner_check"], current["active_runner_check"])
        self.assertEqual(self.state["active_seconds"], current["active_seconds"])
        self.assertEqual("retained partial work\n", self.source.read_text())
        self.assertFalse((self.run / "iterations").exists())
        self.assertIsNone(sentinel.poll())

    def test_paused_process_cleanup_reconciles_only_after_matching_detached_worker_exits(self):
        """PAUSED_PROCESS_CLEANUP reconciles only when every matching worker is confirmed dead (#4620)."""
        import json

        import autocode_checkpoint_reconciliation as reconciliation
        import autocode_process as processes
        import autocode_stop_explanations as stop_explanations

        worker = self._spawn_detached()
        sentinel = self._spawn_detached()
        worker_id = processes.identity(processes.process_table({worker.pid})[worker.pid])
        cleanup_reason = "Provider commands remain alive after cleanup; the workspace remains blocked"
        self.state["status"] = "PAUSED_PROCESS_CLEANUP"
        self.state["stop_reason"] = cleanup_reason
        self.state["active_stage"].update(
            finished_at="2026-12-16T00:05:00Z",
            exit_code=0,
            cleanup_error=cleanup_reason,
            processes=[worker_id],
        )
        self.state["active_stage"]["supervision"]["provider"] = worker_id
        self.path.write_text(json.dumps(self.state))
        marker = self.run / "active-processes.json"
        marker.write_text(json.dumps({"processes": [worker_id], "cleanup_error": cleanup_reason}))

        # 1. Still-live detached worker: stays PAUSED_PROCESS_CLEANUP, no reconciliation offered, CLI refuses.
        live_status = self.invoke("--status", "--json")
        self.assertEqual(0, live_status.returncode, live_status.stderr)
        live_view = json.loads(live_status.stdout)["view"]
        self.assertEqual("PAUSED_PROCESS_CLEANUP", live_view["status"])
        self.assertNotIn("--reconcile-only", live_view.get("next_command") or "")
        self.assertIsNone(live_view.get("next_command"))
        refused = self.invoke("--reconcile-only", reconciliation.token(self.state))
        self.assertEqual(2, refused.returncode)
        self.assertTrue(marker.is_file())
        self.assertIsNone(sentinel.poll())

        # Stop the detached worker (exit after cleanup); sentinel stays live.
        worker.stdin.close()
        worker.wait(timeout=5)

        # 2. Unconfirmable empty active-processes.json: must NOT reconcile.
        marker.write_text(json.dumps({"processes": []}))
        empty_status = self.invoke("--status", "--json")
        self.assertEqual(0, empty_status.returncode, empty_status.stderr)
        self.assertNotIn("--reconcile-only", json.loads(empty_status.stdout)["view"].get("next_command") or "")
        self.assertEqual(2, self.invoke("--reconcile-only", reconciliation.token(self.state)).returncode)

        # 3. Host admission refusal (HOST_CAUSES): must NOT reconcile even with dead workers.
        marker.write_text(json.dumps({"processes": [worker_id], "cleanup_error": cleanup_reason}))
        host_state = copy.deepcopy(self.state)
        host_state["stop_reason"] = f"Provider session {stop_explanations.HOST_CAUSES[0][0]} here"
        self.path.write_text(json.dumps(host_state))
        host_status = self.invoke("--status", "--json")
        self.assertEqual(0, host_status.returncode, host_status.stderr)
        self.assertNotIn("--reconcile-only", json.loads(host_status.stdout)["view"].get("next_command") or "")
        self.assertEqual(2, self.invoke("--reconcile-only", reconciliation.token(host_state)).returncode)

        # 4. Confirmed dead matching worker: status stays read-only and offers --reconcile-only;
        # reconciling settles to PAUSED_UNCERTAIN_STAGE, removes stale active-processes.json, preserves work/reason.
        self.path.write_text(json.dumps(self.state))
        before = self.path.read_bytes()
        status = self.invoke("--status", "--json")
        self.assertEqual(0, status.returncode, status.stderr)
        self.assertEqual(before, self.path.read_bytes(), "Status read must stay read-only")
        view = json.loads(status.stdout)["view"]
        self.assertEqual("PAUSED_PROCESS_CLEANUP", view["status"])
        self.assertEqual("autocode", view["pause_category"])
        self.assertEqual("AutoCode", view["pause_category_label"])
        command = client.named(view, self.workspace, self.run)
        self.assertEqual(["--reconcile-only", "-"], command.argv)

        reconciled = self.invoke(*command.argv, "--json", env=command.env)
        self.assertEqual(0, reconciled.returncode, reconciled.stderr + reconciled.stdout)
        payload = json.loads(reconciled.stdout)
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", payload["view"]["status"])
        self.assertEqual("autocode", payload["view"]["pause_category"])
        self.assertFalse(payload["view"]["done"])
        self.assertIn(cleanup_reason, payload["view"]["stop_reason"])
        self.assertEqual("resume", (payload["view"].get("needs") or {}).get("kind"))
        current = json.loads(self.path.read_text())
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", current["status"])
        self.assertIn(cleanup_reason, current["stop_reason"])
        self.assertEqual(cleanup_reason, current["active_stage"]["cleanup_error"])
        self.assertFalse(marker.exists(), "Stale active-processes.json must be removed after confirming exit")
        self.assertEqual(self.state["active_stage"], current["active_stage"])
        self.assertEqual(self.state["active_seconds"], current["active_seconds"])
        self.assertEqual("retained partial work\n", self.source.read_text())
        self.assertFalse((self.run / "iterations").exists(), "No provider or duplicate attempt may run")
        self.assertIsNone(sentinel.poll(), "Unrelated live process must never be touched")

    def test_unreadable_corrupt_or_tampered_supervision_receipt_fails_closed(self):
        """Unreadable (chmod 000), corrupt, tampered, or empty-processes receipts must never reconcile (#4620)."""
        import json

        import autocode_checkpoint_reconciliation as reconciliation
        import autocode_controller_owner as controller_owner
        import autocode_process as processes
        import autocode_supervision as supervision

        worker = self._spawn_detached()
        worker_id = processes.identity(processes.process_table({worker.pid})[worker.pid])
        receipt_path = self.run / "attempt.supervision.json"
        self.state["active_stage"]["supervision"]["receipt"] = str(receipt_path)
        (self.run / "active-processes.json").unlink(missing_ok=True)
        self.path.write_text(json.dumps(self.state))

        valid_receipt = {
            **self.state["active_stage"]["supervision"],
            "phase": "stopping",
            "cause": "owner_lost",
            "cleanup_error": None,
            "observed_at": "2026-12-16T00:05:00Z",
            "processes": [worker_id],
        }
        cases = [
            ("corrupt_json", "{not valid json", 0o600),
            ("tampered_nonce", json.dumps({**valid_receipt, "nonce": "f" * 32}), 0o600),
            ("empty_processes", json.dumps({**valid_receipt, "processes": []}), 0o600),
        ]
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            cases.insert(0, ("unreadable_chmod_000", json.dumps(valid_receipt), 0o000))

        self.addCleanup(lambda: receipt_path.exists() and receipt_path.chmod(0o600))
        for label, content, mode in cases:
            with self.subTest(case=label):
                if receipt_path.exists():
                    receipt_path.chmod(0o600)
                receipt_path.write_text(content)
                receipt_path.chmod(mode)
                try:
                    obs = supervision.observe(self.state["active_stage"]["supervision"])
                    self.assertEqual({"checked": False, "alive": None}, obs.get("processes"))
                    ws = controller_owner.workers_state(self.state, self.run)
                    self.assertEqual("unknown", ws["kind"])
                    before = self.path.read_bytes()
                    status = self.invoke("--status", "--json")
                    self.assertEqual(0, status.returncode, status.stderr)
                    view = json.loads(status.stdout)["view"]
                    self.assertNotIn("--reconcile-only", view.get("next_command") or "")
                    refused = self.invoke("--reconcile-only", reconciliation.token(self.state))
                    self.assertEqual(2, refused.returncode)
                    self.assertEqual(before, self.path.read_bytes())
                finally:
                    receipt_path.chmod(0o600)

    def test_native_visual_cleanup_pause_keeps_native_cleanup_need_when_workers_busy_or_unknown(self):
        """Busy/unknown worker observation must not clobber native_cleanup_need on visual PAUSED_PROCESS_CLEANUP (#4620)."""
        state = checkpoint()
        state["task"] = "VISUAL_REVIEW_PROFILE=web\nInspect the landing page"
        state["status"] = "PAUSED_PROCESS_CLEANUP"
        state["stop_reason"] = "Provider commands remain alive after cleanup"
        for obs in (
            {"kind": "busy", "reason": "Birth-bound provider workers are still alive", "checked_workers": True},
            {"kind": "unknown", "reason": "Provider ownership cannot be verified absent", "checked_workers": False},
        ):
            with self.subTest(workers_kind=obs["kind"]):
                view = run_view.view(
                    state,
                    run_dir=Path("/r"),
                    workspace=Path("/w"),
                    workers_observation=obs,
                )
                need = view["needs"]
                self.assertEqual("recover_source", need["kind"])
                self.assertTrue(need.get("native_cleanup"))
                self.assertTrue(need.get("recovery_hint"))

    def test_operational_block_receipt_prevents_cleanup_reconciliation_offer(self):
        """PAUSED_PROCESS_CLEANUP owned by an operational block receipt must never be hijacked by --reconcile-only (#4620)."""
        import autocode_checkpoint_reconciliation as reconciliation
        import autocode_metadata_custody as custody
        import autocode_operational_block as block

        dead_workers = {"kind": "absent", "reason": None, "checked_workers": True}
        controller = {"kind": "boundary"}

        # Ordinary PAUSED_PROCESS_CLEANUP without an operational block receipt still offers --reconcile-only.
        plain = checkpoint()
        plain["status"] = "PAUSED_PROCESS_CLEANUP"
        plain["stop_reason"] = "Provider commands remain alive after cleanup"
        plain_fresh = inspection(plain["active_stage"]["supervision"], owner=False, keeper=False, provider=False)
        self.assertIsNotNone(
            reconciliation.offer(plain, plain_fresh, workers_observation=dead_workers, controller=controller)
        )

        # Any active operational block receipt (METADATA, WORKER_EVIDENCE, ADMISSION) prevents --reconcile-only.
        for label, error in (
            ("metadata_custody", custody.CustodyUncertain()),
            ("worker_evidence", block.WorkerEvidenceUncertain({"member": "M1"})),
            ("metadata_admission", custody.MetadataAdmissionBusy()),
        ):
            with self.subTest(scope=label):
                held = copy.deepcopy(plain)
                held["iteration"] = 1
                self.assertTrue(block.record(held, error, run_dir=self.run, workspace=self.workspace))
                held["status"] = "PAUSED_PROCESS_CLEANUP"
                self.assertIsNone(
                    reconciliation.offer(held, plain_fresh, workers_observation=dead_workers, controller=controller)
                )

        # Crucially, once metadata custody cleanup is proven (resume_recovers=True), run_view must offer
        # --resume-paused (so operational_block.guard recovers), NEVER --reconcile-only.
        recoverable = copy.deepcopy(plain)
        recoverable["iteration"] = 1
        self.assertTrue(
            block.record(recoverable, custody.CustodyUncertain(), run_dir=self.run, workspace=self.workspace)
        )
        with mock.patch.object(custody, "recover", return_value=True):
            view = run_view.view(
                recoverable,
                run_dir=self.run,
                workspace=self.workspace,
                liveness=plain_fresh,
                controller=controller,
                workers_observation=dead_workers,
            )
        self.assertEqual({"kind": "continue", "action": "--resume-paused"}, view["needs"])
        self.assertNotIn("--reconcile-only", view.get("next_command") or "")

    def test_reconciliation_preserves_pause_category_and_allows_unfinished_cleanup_to_continue(self):
        """Reconciling PAUSED_PROCESS_CLEANUP keeps pause_category='autocode' (None for RUNNING) and lets unfinished stages continue (#4620)."""
        import json

        dead_workers = {"kind": "absent", "reason": None, "checked_workers": True}

        # 1. Stale RUNNING reconciliation keeps pause_category=None / pause_category_label=None.
        running = checkpoint()
        running_fresh = inspection(running["active_stage"]["supervision"], owner=False, keeper=False, provider=False)
        running_view = run_view.view(
            running,
            run_dir=Path("/r"),
            workspace=Path("/w"),
            liveness=running_fresh,
            controller={"kind": "ended"},
            workers_observation=dead_workers,
        )
        self.assertIn("--reconcile-only", running_view.get("next_command") or "")
        self.assertIsNone(running_view["pause_category"])
        self.assertIsNone(running_view["pause_category_label"])

        # 2. Reconcilable PAUSED_PROCESS_CLEANUP keeps pause_category='autocode' / 'AutoCode'.
        paused = copy.deepcopy(running)
        paused["status"] = "PAUSED_PROCESS_CLEANUP"
        paused["stop_reason"] = "Independent keeper stopped without verified cleanup"
        paused_view = run_view.view(
            paused,
            run_dir=Path("/r"),
            workspace=Path("/w"),
            liveness=running_fresh,
            controller={"kind": "boundary"},
            workers_observation=dead_workers,
        )
        self.assertIn("--reconcile-only", paused_view.get("next_command") or "")
        self.assertEqual("autocode", paused_view["pause_category"])
        self.assertEqual("AutoCode", paused_view["pause_category_label"])

        # 3. End-to-end CLI reconciliation of an unfinished PAUSED_PROCESS_CLEANUP preserves stop_reason
        # and leaves needs={'kind': 'continue', 'abandon_stage': ...} so agent-step continue can advance to completion.
        self.state["status"] = "PAUSED_PROCESS_CLEANUP"
        self.state["stop_reason"] = "Independent keeper stopped without verified cleanup"
        self.state["active_stage"].pop("finished_at", None)
        self.state["active_stage"].pop("exit_code", None)
        self.path.write_text(json.dumps(self.state))

        status = self.invoke("--status", "--json")
        self.assertEqual(0, status.returncode, status.stderr)
        before_view = json.loads(status.stdout)["view"]
        self.assertEqual("autocode", before_view["pause_category"])
        self.assertEqual("AutoCode", before_view["pause_category_label"])
        command = client.named(before_view, self.workspace, self.run)
        self.assertEqual(["--reconcile-only", "-"], command.argv)

        reconciled = self.invoke(*command.argv, "--json", env=command.env)
        self.assertEqual(0, reconciled.returncode, reconciled.stderr + reconciled.stdout)
        after_view = json.loads(reconciled.stdout)["view"]
        self.assertEqual("PAUSED_UNCERTAIN_STAGE", after_view["status"])
        self.assertEqual("autocode", after_view["pause_category"])
        self.assertIn("Independent keeper stopped without verified cleanup", after_view["stop_reason"])
        self.assertIsNotNone(after_view["needs"])
        self.assertEqual("continue", after_view["needs"]["kind"])
        self.assertEqual("001/review-change-01", after_view["needs"].get("abandon_stage"))
        self.assertIn("--abandon-stage", after_view.get("next_command") or "")
