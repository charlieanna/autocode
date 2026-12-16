import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import ConflictError, JobStore


class JobTests(unittest.TestCase):
    def test_submit_claim_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs.db")
            first = store.submit("request", {"task": "export"})
            self.assertEqual(store.submit("request", {"task": "export"}), first)
            claimed = store.claim()
            self.assertEqual((claimed["id"], claimed["status"]), (first["id"], "running"))
            self.assertEqual(store.complete(first["id"])["status"], "done")
            self.assertEqual(store.list_jobs()[0]["status"], "done")
            self.assertIsNone(store.claim())

    def test_large_missing_id_preserves_pending_job(self):
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs.db")
            first = store.submit("request", {"task": "export"})
            with self.assertRaises(KeyError):
                store.complete(2**80)
            self.assertEqual(store.list_jobs(), [first])

    def test_max_sqlite_job_id_can_be_completed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "jobs.db"
            store = JobStore(path)
            max_id = 2**63 - 1
            with sqlite3.connect(path) as db:
                db.execute(
                    "INSERT INTO jobs(id, key, payload, status) VALUES (?, 'max', '{}', 'running')",
                    (max_id,),
                )
            completed = store.complete(max_id)
            self.assertEqual((completed["id"], completed["status"]), (max_id, "done"))

    def test_validation_conflicts_and_state_guards(self):
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs.db")
            for key, payload in (("", {}), ("k", []), ("k", {"x": float("nan")}), ("k", {"x": object()})):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    store.submit(key, payload)
            first = store.submit("request", {"task": "export"})
            with self.assertRaises(ConflictError):
                store.submit("request", {"task": "other"})
            with self.assertRaises(KeyError):
                store.complete(999)
            with self.assertRaises(ValueError):
                store.complete(first["id"])

    def test_submit_claim_and_complete_lock_immediately(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "jobs.db"
            store = JobStore(path)
            observed = []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT * FROM jobs WHERE"):
                        contender = connect(path, timeout=0)
                        try:
                            with self.assertRaises(sqlite3.OperationalError) as refused:
                                contender.execute("BEGIN IMMEDIATE")
                            self.assertIn("locked", str(refused.exception))
                            observed.append(sql.split("WHERE", 1)[1].strip())
                        finally:
                            contender.close()
                    return cursor

            def observed_connect(*args, **kwargs):
                return connect(*args, **kwargs, factory=ObservedConnection)

            with patch("app.sqlite3.connect", side_effect=observed_connect):
                job = store.submit("k", {"task": "work"})
                self.assertEqual(store.claim()["status"], "running")
                self.assertEqual(store.complete(job["id"])["status"], "done")
            self.assertEqual(len(observed), 3)
