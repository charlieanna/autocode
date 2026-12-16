"""ProcessTree.stop keeps a reap timeout typed and still forces the recorded workers down (#553)."""

import signal
import subprocess
import unittest
from unittest import mock

import autocode_process as processes


class ReapTimeoutTests(unittest.TestCase):
    def stop(self, wait_error):
        """Stop a tree whose workers are gone but whose direct child is not reaped; (error, signals sent)."""
        tree = processes.ProcessTree(4242, lambda _rows: None)
        worker = {"pid": 4243, "started": "Mon Oct 12 07:00:00 2026"}
        tree.known = {4243: worker}  # a recorded, birth-verified worker
        child = mock.Mock(pid=4242)
        child.poll.return_value = None
        child.wait.side_effect = wait_error
        sent = []
        with (
            mock.patch.object(tree, "sample", return_value=[]),
            mock.patch.object(
                tree, "signal", side_effect=lambda rows, sig: sent.append((sig, [r["pid"] for r in rows]))
            ),
            self.assertRaises(processes.ProcessError) as caught,
        ):
            tree.stop(child)
        return caught.exception, sent

    def test_a_child_not_reaped_in_time_is_typed_and_runs_the_kill_fallback(self):
        error, sent = self.stop(subprocess.TimeoutExpired(["provider"], 1))
        self.assertIn("not reaped after cleanup", str(error))
        self.assertIsInstance(error.__cause__, subprocess.TimeoutExpired)
        self.assertIn((signal.SIGKILL, [4243]), sent)

    def test_a_typed_cleanup_failure_is_unchanged(self):
        error, sent = self.stop(processes.ProcessError("Cannot signal owned process 4243: permission denied"))
        self.assertEqual("Cannot signal owned process 4243: permission denied", str(error))
        self.assertIn((signal.SIGKILL, [4243]), sent)

    def test_stop_kills_detached_worker_discovered_during_sigkill_wait(self):
        """A late detached worker appearing during cleanup is SIGKILLed within the bounded window (#4620)."""
        tree = processes.ProcessTree(4242, lambda _rows: None)
        worker = {"pid": 4243, "started": "Mon Oct 12 07:00:00 2026", "birth_identity": 100.0}
        late = {"pid": 4244, "started": "Mon Oct 12 07:00:01 2026", "birth_identity": 101.0}
        tree.known = {4243: worker}
        child = mock.Mock(pid=4242)
        child.poll.return_value = 0
        killed = set()
        sent = []
        now = [0.0]

        def fake_monotonic():
            return now[0]

        def fake_sleep(seconds):
            now[0] += seconds

        def fake_sample(*, initial=False, notify=True):
            # Before SIGTERM finishes, worker stays alive; after SIGKILL of worker, late appears until SIGKILLed.
            if signal.SIGKILL not in {sig for sig, _ in sent}:
                return [worker]
            if 4244 not in killed:
                tree.known[4244] = late
                return [late]
            return []

        def fake_signal(rows, sig):
            pids = [r["pid"] for r in rows]
            sent.append((sig, pids))
            if sig == signal.SIGKILL:
                killed.update(pids)

        with (
            mock.patch.object(processes.util, "monotonic", fake_monotonic),
            mock.patch.object(processes.util, "sleep", fake_sleep),
            mock.patch.object(tree, "sample", side_effect=fake_sample),
            mock.patch.object(tree, "signal", side_effect=fake_signal),
        ):
            tree.stop(child)

        self.assertIn((signal.SIGKILL, [4244]), sent)

    def test_recorded_worker_state_and_stop_refusal_inspect_supervision_workers_and_fail_closed(self):
        """Non-empty processes=[owner] must not hide a live or uninspectable supervision worker (#4620)."""
        dead_owner = {"pid": 900001, "birth_identity": 10.0, "started": "saved"}
        live_worker = {"pid": 900002, "birth_identity": 20.0, "started": "saved"}
        dead_keeper = {"pid": 900003, "birth_identity": 30.0, "started": "saved"}
        record = {
            "pid": 900002,
            "exit_code": 0,
            "processes": [dead_owner],
            "supervision": {"owner": dead_owner, "keeper": dead_keeper, "provider": live_worker},
        }
        table = {
            900002: {"pid": 900002, "birth_identity": 20.0, "started": "saved", "state": "S"},
        }
        with mock.patch.object(processes, "process_table", return_value=table):
            observed = processes.recorded_worker_state(record)
            refusal = processes.stage_stop_refusal(record)
        self.assertEqual({"checked": True, "alive": True, "live_pids": [900002]}, observed)
        self.assertEqual("Recorded provider commands are still alive", refusal)

        # Uninspectable worker fails closed instead of crashing or claiming absent.
        with mock.patch.object(processes, "process_table", side_effect=processes.ProcessError("access denied")):
            unknown = processes.recorded_worker_state(record)
            refusal = processes.stage_stop_refusal(record)
        self.assertEqual({"checked": False, "alive": None, "live_pids": []}, unknown)
        self.assertIsNotNone(refusal)
        self.assertIn("Cannot verify", refusal)

        # Unrelated process at reused PID (different birth_identity) is never treated as the matching worker.
        reused = {900002: {"pid": 900002, "birth_identity": 999.0, "started": "later", "state": "S"}}
        with mock.patch.object(processes, "process_table", return_value=reused):
            gone = processes.recorded_worker_state(record)
            refusal = processes.stage_stop_refusal(record)
        self.assertEqual({"checked": True, "alive": False, "live_pids": []}, gone)
        self.assertIsNone(refusal)

    def test_stop_succeeds_when_detached_worker_exits_before_cleanup_and_bounds_live_worker(self):
        """Worker exit before cleanup finishes cleanly; still-live worker fails bounded; sentinel stays live (#4620)."""
        import sys

        sentinel = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )
        worker = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )

        def cleanup(proc):
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

        self.addCleanup(cleanup, sentinel)
        self.addCleanup(cleanup, worker)
        worker_id = processes.identity(processes.process_table({worker.pid})[worker.pid])

        # 1. Worker exits before cleanup begins: stop() completes cleanly without touching sentinel.
        worker.stdin.close()
        worker.wait(timeout=5)
        tree = processes.ProcessTree(worker.pid, lambda _rows: None)
        tree.known = {worker.pid: worker_id}
        tree.stop(worker)
        self.assertIsNone(sentinel.poll())

        # 2. Worker remains unkillably live throughout the bounded SIGKILL window: raises ProcessError.
        stubborn = {"pid": 4245, "started": "Mon Oct 12 07:00:02 2026", "birth_identity": 102.0}
        bounded = processes.ProcessTree(4245, lambda _rows: None)
        bounded.known = {4245: stubborn}
        child = mock.Mock(pid=4245)
        child.poll.return_value = 0
        now = [0.0]

        def advance(seconds):
            now[0] += seconds

        with (
            mock.patch.object(processes.util, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(processes.util, "sleep", side_effect=advance),
            mock.patch.object(bounded, "sample", return_value=[stubborn]),
            mock.patch.object(bounded, "signal"),
            self.assertRaisesRegex(processes.ProcessError, "remain alive after cleanup"),
        ):
            bounded.stop(child)
        self.assertLessEqual(now[0], 10.0)
        self.assertIsNone(sentinel.poll())

    def test_recorded_worker_state_and_marker_cleanup_fail_closed_on_missing_or_corrupt_process_identity(self):
        """Malformed or identity-less process entries fail closed and never allow deleting active-processes.json (#4620)."""
        import json
        import sys
        import tempfile
        from pathlib import Path

        import autocode_controller_owner as controller_owner

        worker = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )

        def cleanup():
            if worker.stdin and not worker.stdin.closed:
                worker.stdin.close()
            if worker.poll() is None:
                worker.kill()
            worker.wait(timeout=5)

        self.addCleanup(cleanup)

        bad_rows = (
            ("null_birth", {"pid": worker.pid, "birth_identity": None}),
            ("string_birth", {"pid": worker.pid, "birth_identity": "bad"}),
            ("zero_birth", {"pid": worker.pid, "birth_identity": 0}),
            ("negative_birth", {"pid": worker.pid, "birth_identity": -5.0}),
            ("nan_birth", {"pid": worker.pid, "birth_identity": float("nan")}),
            ("bool_birth", {"pid": worker.pid, "birth_identity": True}),
            ("empty_started", {"pid": worker.pid, "started": ""}),
            ("missing_identity", {"pid": worker.pid}),
            ("negative_pid", {"pid": -1, "birth_identity": 10.0}),
            ("string_pid", {"pid": "not_an_int", "birth_identity": 10.0}),
            ("bool_pid", {"pid": True, "birth_identity": 10.0}),
            ("bad_legacy_birth_time", {"pid": worker.pid, "started": "Mon Oct 12 07:00:00 2026", "birth_time": -1}),
            ("zero_legacy_birth_time", {"pid": worker.pid, "started": "Mon Oct 12 07:00:00 2026", "birth_time": 0.0}),
            ("zero_birth_time_no_started", {"pid": worker.pid, "birth_time": 0}),
            ("negative_birth_time_no_started", {"pid": worker.pid, "birth_time": -1}),
            ("nan_birth_time_no_started", {"pid": worker.pid, "birth_time": float("nan")}),
            ("bool_birth_time_no_started", {"pid": worker.pid, "birth_time": True}),
            ("null_birth_time_no_started", {"pid": worker.pid, "birth_time": None}),
            ("string_birth_time_no_started", {"pid": worker.pid, "birth_time": "1"}),
        )
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            marker = run_dir / "active-processes.json"
            for label, row in bad_rows:
                with self.subTest(case=label):
                    observed = processes.recorded_worker_state({"processes": [row]})
                    self.assertEqual({"checked": False, "alive": None, "live_pids": []}, observed)
                    refusal = processes.stage_stop_refusal({"processes": [row]})
                    self.assertIsNotNone(refusal)
                    self.assertIn("Cannot verify", refusal)
                    if "nan" in label:
                        continue
                    marker.write_text(json.dumps({"processes": [row]}))
                    ws = controller_owner.workers_state({"status": "PAUSED_PROCESS_CLEANUP"}, run_dir)
                    self.assertEqual("unknown", ws["kind"])
                    self.assertFalse(controller_owner.clear_dead_worker_marker(run_dir))
                    self.assertTrue(marker.is_file(), "Corrupt active-processes.json must never be deleted")

    def test_recorded_worker_state_matches_positive_birth_time_without_started(self):
        """Legacy/synthetic rows with positive finite birth_time (no started) match live/reused/dead accurately (#4620)."""
        import sys

        worker = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )

        def cleanup():
            if worker.stdin and not worker.stdin.closed:
                worker.stdin.close()
            if worker.poll() is None:
                worker.kill()
            worker.wait(timeout=5)

        self.addCleanup(cleanup)
        live_row = processes.process_table({worker.pid})[worker.pid]

        # 1. Live worker matching by positive birth_time alone (no started, no birth_identity).
        same = {"pid": worker.pid, "birth_time": live_row["birth_time"]}
        self.assertEqual(
            {"checked": True, "alive": True, "live_pids": [worker.pid]},
            processes.recorded_worker_state({"processes": [same]}),
        )
        self.assertEqual(
            "Recorded provider commands are still alive", processes.stage_stop_refusal({"processes": [same]})
        )

        # 2. Live PID with mismatched positive birth_time (PID reuse) is recognized as not the matching worker.
        reused = {"pid": worker.pid, "birth_time": live_row["birth_time"] + 100.0}
        self.assertEqual(
            {"checked": True, "alive": False, "live_pids": []},
            processes.recorded_worker_state({"processes": [reused]}),
        )
        self.assertIsNone(processes.stage_stop_refusal({"processes": [reused]}))

        # 3. Dead PID with positive finite birth_time (e.g. {"pid": 99999999, "birth_time": 1}) is confirmed dead.
        dead = {"pid": 2**22 - 1, "birth_time": 1}
        self.assertEqual(
            {"checked": True, "alive": False, "live_pids": []},
            processes.recorded_worker_state({"processes": [dead]}),
        )
        self.assertIsNone(processes.stage_stop_refusal({"processes": [dead]}))


if __name__ == "__main__":
    unittest.main()
