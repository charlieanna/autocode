import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from journal import Journal


class JournalTests(unittest.TestCase):
    def setUp(self):
        if hasattr(signal, "SIGALRM"):
            previous = signal.signal(signal.SIGALRM, self._on_timeout)
            signal.alarm(5)
            self.addCleanup(signal.signal, signal.SIGALRM, previous)
            self.addCleanup(signal.alarm, 0)

    @staticmethod
    def _on_timeout(_signum, _frame):
        raise AssertionError("operation timed out")

    def test_00_bounded_snapshot_terminates_for_zero_and_large_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            code = (
                "import json, sys; from pathlib import Path; from journal import Journal; "
                "root = Path(sys.argv[1]); j = Journal(root / 'db'); snap = root / 'snap.json'; "
                "j.append('e1', 'score', 5); j.append('e2', 'score', -5); j.append('e3', 'big', 10**12 + 7); "
                "j.snapshot(snap); print(json.dumps(j.state(snap), sort_keys=True))"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code, folder],
                capture_output=True,
                text=True,
                timeout=3,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"big": 10**12 + 7, "score": 0})

    def test_replay_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.db"
            journal = Journal(path)
            self.assertTrue(journal.append("e1", "visits", 4))
            self.assertFalse(journal.append("e1", "visits", 4))
            journal.append("e2", "visits", -1)
            self.assertEqual(Journal(path).state(), {"visits": 3})
            with self.assertRaises(ValueError):
                journal.append("e3", "visits", True)
            with self.assertRaises(ValueError):
                journal.append("e1", "visits", 99)

    def test_snapshot_tail_and_corruption_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "events"
            journal = Journal(path)
            snapshot = root / "snapshot"
            large = 10**4500
            journal.append("one", "score", -large)
            journal.append("two", "zero", 5)
            journal.append("three", "zero", -5)
            journal.snapshot(snapshot)
            raw = snapshot.read_text()
            digits = "1" + "0" * 4500
            canonical = '{"sequence":3,"totals":{"score":-' + digits + ',"zero":0}}'
            expected_checksum = hashlib.sha256(canonical.encode()).hexdigest()
            self.assertIn('"checksum":"' + expected_checksum + '"', raw)
            self.assertIn('"sequence":3', raw)

            journal.append("four", "score", large + 3)
            queried_starts = []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, parameters=(), *args, **kwargs):
                    if sql.startswith("SELECT seq,key,delta FROM events WHERE seq>?"):
                        queried_starts.append(parameters[0])
                    return super().execute(sql, parameters, *args, **kwargs)

            with patch(
                "journal.sqlite3.connect", side_effect=lambda *a, **kw: connect(*a, **kw, factory=ObservedConnection)
            ):
                self.assertEqual(journal.state(snapshot), {"score": 3, "zero": 0})
            journal.snapshot(snapshot)
            with patch(
                "journal.sqlite3.connect", side_effect=lambda *a, **kw: connect(*a, **kw, factory=ObservedConnection)
            ):
                self.assertEqual(journal.state(snapshot), {"score": 3, "zero": 0})
            self.assertEqual(queried_starts, [3, 4])

            # Sequence 0 boundary with valid checksum is accepted; negative or future sequences are ignored.
            zero_body = {"sequence": 0, "totals": {"seed": 1}}
            zero_enc = json.dumps(zero_body, sort_keys=True, separators=(",", ":")).encode()
            zero_body["checksum"] = hashlib.sha256(zero_enc).hexdigest()
            snapshot.write_text(json.dumps(zero_body))
            self.assertEqual(journal.state(snapshot), {"score": 3, "seed": 1, "zero": 0})

            for bad_seq in (-1, 99):
                bad_body = {"sequence": bad_seq, "totals": {"score": 999}}
                bad_enc = json.dumps(bad_body, sort_keys=True, separators=(",", ":")).encode()
                bad_body["checksum"] = hashlib.sha256(bad_enc).hexdigest()
                snapshot.write_text(json.dumps(bad_body))
                self.assertEqual(journal.state(snapshot), {"score": 3, "zero": 0})

            snapshot.write_text("{corrupt")
            self.assertEqual(journal.state(snapshot), {"score": 3, "zero": 0})
            self.assertEqual(snapshot.read_text(), "{corrupt")

    def test_db_locking_connection_cleanup_and_atomic_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "events.db"
            snapshot = root / "snap.json"
            journal = Journal(path)
            connections, observed = [], []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT key,delta FROM events"):
                        contender = connect(path, timeout=0)
                        try:
                            with self.assertRaises(sqlite3.OperationalError) as refused:
                                contender.execute("BEGIN IMMEDIATE")
                            self.assertIn("locked", str(refused.exception))
                            observed.append(True)
                        finally:
                            contender.close()
                    return cursor

            def observed_connect(*args, **kwargs):
                connection = connect(*args, **kwargs, factory=ObservedConnection)
                connections.append(connection)
                return connection

            with patch("journal.sqlite3.connect", side_effect=observed_connect):
                self.assertTrue(journal.append("e1", "k", 2))
            self.assertEqual([True], observed)
            self.assertTrue(connections)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")

            fsynced_sizes = []
            real_fsync = os.fsync

            def observed_fsync(fd):
                fsynced_sizes.append(os.fstat(fd).st_size)
                return real_fsync(fd)

            with patch("journal.os.fsync", side_effect=observed_fsync):
                journal.snapshot(snapshot)
            self.assertTrue(fsynced_sizes and all(size > 0 for size in fsynced_sizes))
            self.assertTrue(snapshot.is_file())

            with patch("journal.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    journal.snapshot(snapshot)
            self.assertEqual(list(root.glob(".snapshot-*")), [])
