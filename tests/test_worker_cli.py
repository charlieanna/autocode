"""Exact durable action admission and retained outcomes; no paid or supervised provider."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import autocode_client_actions as actions
import autocode_util as util
import autocode_worker_binding as binding
import autocode_worker_cli as worker
import autocode_worker_records as records
import autocode_worker_service as service


class WorkerActions(unittest.TestCase):
    def test_only_accepted_durable_human_actions_continue_in_the_same_core_loop(self):
        args = SimpleNamespace(_worker_context={"verified": True}, approve_goal="exact-plan-token", unit=None)
        self.assertTrue(binding.continue_after_action(args, {"status": "RUNNING"}, 0))
        self.assertFalse(binding.continue_after_action(args, {"status": "WAITING_FOR_USER"}, 0))
        self.assertFalse(binding.continue_after_action(args, {"status": "RUNNING"}, 2))
        self.assertFalse(binding.continue_after_action(SimpleNamespace(approve_goal="token"), {"status": "RUNNING"}, 0))
        self.assertFalse(
            binding.continue_after_action(SimpleNamespace(_worker_context={}, show_goal=True), {"status": "RUNNING"}, 0)
        )
        args.unit = "autoplanner"
        self.assertFalse(binding.continue_after_action(args, {"status": "RUNNING"}, 0))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.workspace = self.base / "project"
        self.workspace.mkdir()
        self.run_dir = self.workspace / ".autocode" / "runs" / "one"
        self.root = self.base / "launches"
        for name, value in (
            ("storage", self.root),
            ("boot_id", "boot-one"),
            ("runtime_identity", {"sha256": "runtime"}),
        ):
            held = patch.object(binding, name, return_value=value)
            held.start()
            self.addCleanup(held.stop)
        self.adapter = Mock()
        self.adapter.capability.return_value = {"available": True}
        self.adapter.inspect.return_value = {"checked": True, "present": False}

    def launch(self, argv=None, **kwargs):
        return worker.launch(
            self.workspace,
            self.run_dir,
            argv or ["--brief", "Fix $HOME literally", "--in-place"],
            services=self.adapter,
            **kwargs,
        )

    def test_lost_start_reply_is_reconciled_even_after_the_run_exists_and_unit_was_collected(self):
        self.adapter.start.side_effect = service.ServiceOutcomeUnknown("reply lost")
        first = self.launch(request_id="same-request")
        self.assertEqual(1, first["dispatch_count"])
        self.assertFalse(first["ready"])
        self.run_dir.mkdir(parents=True)
        util.atomic_json(self.run_dir / "state.json", {"workspace": str(self.workspace), "status": "RUNNING"})
        repeated = self.launch(request_id="same-request")
        self.assertEqual(first["launch_id"], repeated["launch_id"])
        self.adapter.start.assert_called_once()
        self.assertFalse(repeated["ready"])
        self.assertNotIn("complete", repeated)
        self.assertEqual(repeated, worker.inspect(first["launch_id"], services=self.adapter))

    def test_a_reused_request_id_cannot_change_task_or_private_authority(self):
        self.launch(request_id="one")
        with self.assertRaisesRegex(ValueError, "different content"):
            self.launch(["--brief", "another task"], request_id="one")
        with patch.dict(os.environ, {"AUTOCODE_APPROVE_GOAL_TOKEN": "new-authority"}):
            with self.assertRaisesRegex(ValueError, "different content"):
                self.launch(request_id="one")
        self.adapter.start.assert_called_once()

    def test_capability_failure_never_dispatches_and_inspection_does_not_create_storage(self):
        with self.assertRaises(OSError):
            worker.inspect("a" * 32, services=self.adapter)
        self.assertFalse(self.root.exists())
        self.adapter.capability.return_value = {"available": False}
        with self.assertRaises(service.ServiceUnavailable):
            self.launch()
        self.adapter.start.assert_not_called()

    def test_saved_action_requires_current_checkpoint_runtime_and_durable_opt_in(self):
        self.run_dir.mkdir(parents=True)
        state = {
            "workspace": str(self.workspace),
            "execution": {"mode": "durable_local", "runtime": {"sha256": "runtime"}},
        }
        util.atomic_json(self.run_dir / "state.json", state)
        for checkpoint, current in (("a" * 64, state), (util.digest(state), {**state, "execution": {}})):
            util.atomic_json(self.run_dir / "state.json", current)
            with self.assertRaises(ValueError):
                self.launch(["--no-chat"], checkpoint=checkpoint)
        self.adapter.start.assert_not_called()

    def test_controller_checks_the_checkpoint_before_configuration_or_a_new_owner(self):
        state = {
            "workspace": str(self.workspace),
            "execution": {"mode": "durable_local", "runtime": {"sha256": "runtime"}},
        }
        wanted = records.request(
            workspace=str(self.workspace),
            run_dir=str(self.run_dir),
            argv=["--no-chat"],
            source={"sha256": "runtime"},
            boot_id="boot-one",
            request_id="one",
            expected_checkpoint=util.digest(state),
        )
        args = SimpleNamespace(run_dir=self.run_dir, _worker_context={"request": wanted})
        binding.guard(args, state, self.run_dir, self.workspace)
        with self.assertRaisesRegex(ValueError, "stale"):
            binding.guard(args, {**state, "status": "RUNNING"}, self.run_dir, self.workspace)
        with self.assertRaisesRegex(ValueError, "named worker action"):
            binding.guard(SimpleNamespace(), state, self.run_dir, self.workspace)

    def test_manager_pid_invocation_boot_and_literal_arguments_are_all_required_at_entry(self):
        first = self.launch()
        record = records.read(self.root, first["launch_id"])
        path = self.root / (record["id"] + ".json")
        observed = {"checked": True, "present": True, "pid": os.getpid(), "invocation_id": "b" * 32}
        with patch.dict(os.environ, {"INVOCATION_ID": "b" * 32}):
            self.adapter.inspect.return_value = observed
            self.assertEqual(record, binding.load_entry(path, record["request"]["argv"], services=self.adapter))
            for changed in ({"checked": False}, {"pid": os.getpid() + 1}, {"invocation_id": "c" * 32}):
                self.adapter.inspect.return_value = {**observed, **changed}
                with self.assertRaises(ValueError):
                    binding.load_entry(path, record["request"]["argv"], services=self.adapter)
            self.adapter.inspect.return_value = observed
            with self.assertRaises(ValueError):
                binding.load_entry(path, ["changed action"], services=self.adapter)
            with patch.object(binding, "boot_id", return_value="rebooted"):
                with self.assertRaises(ValueError):
                    binding.load_entry(path, record["request"]["argv"], services=self.adapter)

    def test_receipt_binding_alone_is_not_readiness_without_the_matching_committed_run(self):
        first = self.launch()
        record = records.read(self.root, first["launch_id"])
        owner = SimpleNamespace(receipt={"id": "owner-one"})
        state = {"workspace": str(self.workspace)}
        binding.bind(
            SimpleNamespace(_worker_context=record), state, self.run_dir, self.workspace, owner, util.atomic_json
        )
        ready = worker.inspect(first["launch_id"], services=self.adapter)
        self.assertTrue(ready["ready"])
        self.assertEqual("owner-one", ready["binding"]["controller_id"])
        (self.run_dir / "state.json").unlink()
        self.assertFalse(worker.inspect(first["launch_id"], services=self.adapter)["ready"])

    def test_uncertain_seal_persistence_holds_instead_of_replaying_dispatch(self):
        write = util.atomic_json

        def lose_reply(path, value):
            write(path, value)
            if value.get("phase") == "dispatching":
                raise util.JSONCommitUncertain(
                    OSError("directory fsync outcome lost"), candidate=value, replaced=True, durable=False
                )

        with patch.object(records.util, "atomic_json", side_effect=lose_reply):
            with self.assertRaises(util.JSONCommitUncertain):
                self.launch(request_id="uncertain-seal")
        self.adapter.start.assert_not_called()
        held = self.launch(request_id="uncertain-seal")
        self.assertEqual("dispatching", held["phase"])
        self.assertFalse(held["ready"])
        self.adapter.start.assert_not_called()
        self.assertEqual(held, worker.inspect(held["launch_id"], services=self.adapter))

    def test_reboot_changed_runtime_missing_workspace_or_run_never_replay(self):
        first = self.launch(request_id="retained")
        for field, value, reason in (
            ("boot_id", "after-reboot", "rebooted"),
            ("runtime_identity", {"sha256": "changed"}, "runtime changed"),
        ):
            with patch.object(binding, field, return_value=value):
                inspected = worker.inspect(first["launch_id"], services=self.adapter)
                self.assertFalse(inspected["ready"])
                self.assertIn(reason, inspected["reason"])
                with self.assertRaisesRegex(ValueError, "different content"):
                    self.launch(request_id="retained")
        self.workspace.rmdir()
        with self.assertRaises(OSError):
            self.launch(request_id="retained")
        self.adapter.start.assert_called_once()

    def test_reboot_observation_is_explicit_and_an_unavailable_boot_read_stays_unknown(self):
        execution = {"launch_id": "a" * 32, "boot_id": "previous-boot"}
        with patch("autocode_worker_service.UserServices", return_value=self.adapter):
            self.assertFalse(binding.observation(execution)["boot_matches"])
            with patch.object(binding, "boot_id", side_effect=OSError("unavailable")):
                self.assertIsNone(binding.observation(execution)["boot_matches"])
        self.adapter.start.assert_not_called()

    def only_receipt_id(self):
        paths = [path for path in self.root.glob("*.json") if records.IDENTITY.fullmatch(path.stem)]
        self.assertEqual(1, len(paths))
        return paths[0].stem

    def concurrent_dispatch(self):
        real_prepare = records.prepare
        real_begin = records.begin_dispatch
        sealed = []

        def race(root, wanted):
            record, created = real_prepare(root, wanted)
            if created:
                retained, dispatched = real_begin(root, record["id"], record["request_hash"])
                self.assertTrue(dispatched)
                sealed.append(retained)
                return retained, False
            return real_prepare(root, wanted)

        def refuse(root, launch_id, request_hash):
            raise AssertionError("the dispatch boundary was re-entered for a dispatched receipt")

        return (
            patch.object(records, "prepare", side_effect=race),
            patch.object(records, "begin_dispatch", side_effect=refuse),
            sealed,
        )

    def test_ac1_unavailable_capability_refusal_names_reason_and_owned_mode_and_writes_no_receipt(self):
        self.adapter.capability.return_value = {
            "available": False,
            "reason": "The existing user service manager is unavailable",
        }
        with self.assertRaises(service.ServiceUnavailable) as caught:
            self.launch(["task", "--fake"])
        message = str(caught.exception)
        self.assertIn("The existing user service manager is unavailable", message)
        self.assertIn("the ordinary owned mode is still available", message)
        self.adapter.start.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_ac2_cli_launch_refusal_exits_two_and_names_the_reason_on_stderr(self):
        self.adapter.capability.return_value = {
            "available": False,
            "reason": "The existing user service manager is unavailable",
        }
        arguments = [
            "launch",
            "--workspace",
            str(self.workspace),
            "--run-dir",
            str(self.run_dir),
            "--checkpoint",
            "-",
            "--",
            "task",
            "--fake",
        ]
        stderr = io.StringIO()
        with patch("autocode_worker_service.UserServices", return_value=self.adapter):
            with contextlib.redirect_stderr(stderr):
                code = worker.cli(arguments)
        self.assertEqual(2, code)
        text = stderr.getvalue()
        self.assertIn("The existing user service manager is unavailable", text)
        self.assertIn("the ordinary owned mode is still available", text)
        self.adapter.start.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_ac3_launches_lists_no_launch_after_a_refused_request(self):
        self.adapter.capability.return_value = {
            "available": False,
            "reason": "The existing user service manager is unavailable",
        }
        with self.assertRaises(service.ServiceUnavailable):
            self.launch(["task", "--fake"])
        out = io.StringIO()
        with patch("autocode_worker_service.UserServices", return_value=self.adapter):
            with contextlib.redirect_stdout(out):
                code = worker.cli(["launches", "--workspace", str(self.workspace)])
        self.assertEqual(0, code)
        self.assertEqual({"version": 1, "launches": []}, json.loads(out.getvalue()))
        self.assertFalse(self.root.exists())

    def test_ac4_stale_checkpoint_refusal_writes_no_receipt(self):
        self.run_dir.mkdir(parents=True)
        state = {
            "workspace": str(self.workspace),
            "execution": {"mode": "durable_local", "runtime": {"sha256": "runtime"}},
        }
        util.atomic_json(self.run_dir / "state.json", state)
        with self.assertRaises(ValueError) as caught:
            self.launch(["--no-chat"], checkpoint="a" * 64)
        self.assertIn("Durable action checkpoint or workspace is stale; refresh the view", str(caught.exception))
        self.adapter.start.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_ac5_non_fresh_destination_refusal_writes_no_receipt(self):
        self.run_dir.mkdir(parents=True)
        with self.assertRaises(ValueError) as caught:
            self.launch(["task", "--fake"])
        message = str(caught.exception)
        self.assertIn("fresh immediate run destination", message)
        self.assertIn("refresh the view", message)
        self.adapter.start.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_ac6_legacy_or_changed_runtime_refusal_writes_no_receipt(self):
        self.run_dir.mkdir(parents=True)
        state = {"workspace": str(self.workspace), "execution": {}}
        util.atomic_json(self.run_dir / "state.json", state)
        with self.assertRaises(ValueError) as caught:
            self.launch(["--no-chat"], checkpoint=util.digest(state))
        message = str(caught.exception)
        self.assertIn("Legacy or changed-runtime runs cannot silently acquire durable execution", message)
        self.assertIn("refresh the view", message)
        self.adapter.start.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_ac7_never_dispatched_prepared_receipt_is_resubmittable_in_inspect_and_launches(self):
        with patch.object(records, "begin_dispatch", side_effect=OSError("the launcher died before dispatch")):
            with self.assertRaises(OSError):
                self.launch(["task", "--fake"], request_id="never-dispatched")
        launch_id = self.only_receipt_id()
        inspected = worker.inspect(launch_id, services=self.adapter)
        self.assertEqual("prepared", inspected["phase"])
        self.assertEqual(0, inspected["dispatch_count"])
        self.assertFalse(inspected["ready"])
        self.assertEqual("It was not dispatched; the current offer may be submitted again", inspected["reason"])
        out = io.StringIO()
        with patch("autocode_worker_service.UserServices", return_value=self.adapter):
            with contextlib.redirect_stdout(out):
                code = worker.cli(["launches", "--workspace", str(self.workspace)])
        self.assertEqual(0, code)
        rows = [row for row in json.loads(out.getvalue())["launches"] if row["launch_id"] == launch_id]
        self.assertEqual(1, len(rows))
        self.assertEqual("It was not dispatched; the current offer may be submitted again", rows[0]["reason"])

    def test_ac8_dispatched_unbound_receipt_keeps_the_do_not_replay_reason(self):
        first = self.launch(request_id="dispatched-unbound")
        inspected = worker.inspect(first["launch_id"], services=self.adapter)
        self.assertEqual("dispatching", inspected["phase"])
        self.assertEqual(1, inspected["dispatch_count"])
        self.assertIsNone(inspected["binding"])
        self.assertFalse(inspected["ready"])
        self.assertEqual("Core binding has not been observed; do not replay this request", inspected["reason"])

    def test_ac9_resubmitting_a_never_dispatched_prepared_receipt_dispatches_exactly_once(self):
        with patch.object(records, "begin_dispatch", side_effect=OSError("the launcher died before dispatch")):
            with self.assertRaises(OSError):
                self.launch(["task", "--fake"], request_id="resubmit")
        launch_id = self.only_receipt_id()
        self.adapter.start.assert_not_called()
        second = self.launch(["task", "--fake"], request_id="resubmit")
        self.assertEqual(launch_id, second["launch_id"])
        self.assertEqual(1, second["dispatch_count"])
        self.adapter.start.assert_called_once()
        third = self.launch(["task", "--fake"], request_id="resubmit")
        self.assertEqual(launch_id, third["launch_id"])
        self.assertEqual(1, third["dispatch_count"])
        self.adapter.start.assert_called_once()
        self.assertEqual(second, worker.inspect(second["launch_id"], services=self.adapter))
        self.assertEqual(third, worker.inspect(third["launch_id"], services=self.adapter))

    def test_ac10_identical_dispatched_request_reconciles_despite_capability_refusal(self):
        first = self.launch(request_id="reconciled")
        self.assertEqual(1, first["dispatch_count"])
        self.adapter.start.assert_called_once()
        self.adapter.capability.return_value = {
            "available": False,
            "reason": "The existing user service manager is unavailable",
        }
        repeated = self.launch(request_id="reconciled")
        self.assertEqual(first["launch_id"], repeated["launch_id"])
        self.assertEqual(1, repeated["dispatch_count"])
        self.adapter.start.assert_called_once()
        self.assertEqual(repeated, worker.inspect(first["launch_id"], services=self.adapter))

    def test_ac11_fresh_worker_transport_refusal_carries_the_offer_reason(self):
        self.adapter.capability.return_value = {
            "available": False,
            "reason": "The existing user service manager is unavailable",
        }
        modes = worker.capabilities(services=self.adapter)["modes"]
        offer = next(row for row in modes if row["id"] == "durable_local")
        with self.assertRaises(actions.ClientGap) as caught:
            actions.worker_transport(offer, ["task", "--fake"], self.workspace, self.run_dir, fresh=True)
        message = str(caught.exception)
        self.assertIn("Durable execution is unavailable on this host", message)
        self.assertIn("The existing user service manager is unavailable", message)
        self.adapter.capability.return_value = {"available": False, "reason": None}
        modes = worker.capabilities(services=self.adapter)["modes"]
        offer = next(row for row in modes if row["id"] == "durable_local")
        with self.assertRaises(actions.ClientGap) as caught:
            actions.worker_transport(offer, ["task", "--fake"], self.workspace, self.run_dir, fresh=True)
        self.assertEqual("Durable execution is unavailable on this host", str(caught.exception))

    def test_concurrent_create_after_a_missed_lookup_hands_back_the_retained_dispatch(self):
        with patch.object(records, "begin_dispatch", side_effect=OSError("the launcher died before dispatch")):
            with self.assertRaises(OSError):
                self.launch(["task", "--fake"], request_id="earlier-request")
        self.adapter.start.assert_not_called()
        prepare_race, dispatch_refusal, sealed = self.concurrent_dispatch()
        with prepare_race, dispatch_refusal as boundary:
            raced = worker.launch(
                self.workspace,
                self.workspace / ".autocode" / "runs" / "two",
                ["task", "--fake"],
                services=self.adapter,
                request_id="concurrent-create",
            )
        boundary.assert_not_called()
        self.assertEqual(1, len(sealed))
        self.assertEqual(sealed[0]["id"], raced["launch_id"])
        self.assertEqual(1, raced["dispatch_count"])
        self.assertEqual("dispatching", raced["phase"])
        self.assertFalse(raced["ready"])
        self.assertEqual(raced, worker.inspect(raced["launch_id"], services=self.adapter))
        self.adapter.start.assert_not_called()
