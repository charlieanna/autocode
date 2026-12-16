import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import ConflictError, DocumentStore


class DocumentTests(unittest.TestCase):
    def test_create_update_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "docs.db"
            store = DocumentStore(path)
            self.assertEqual(store.create("a", "first")["version"], 1)
            changed = store.update("a", "second", 1)
            self.assertEqual(changed, {"key": "a", "body": "second", "version": 2})
            self.assertEqual(DocumentStore(path).read("a"), changed)

    def test_large_stale_version_is_a_conflict(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DocumentStore(Path(folder) / "docs.db")
            original = store.create("a", "first")
            with self.assertRaises(ConflictError):
                store.update("a", "replacement", 2**80)
            with self.assertRaises(KeyError):
                store.update("missing", "replacement", 2**80)
            self.assertEqual(store.read("a"), original)

    def test_validation_duplicates_and_missing_read(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DocumentStore(Path(folder) / "docs.db")
            for bad_key, bad_body in (("", "ok"), ("k", 123), ("k", None)):
                with self.subTest(bad_key=bad_key, bad_body=bad_body):
                    with self.assertRaises(ValueError) as err:
                        store.create(bad_key, bad_body)
                    self.assertIs(type(err.exception), ValueError)
            store.create("a", "first")
            with self.assertRaises(ConflictError):
                store.create("a", "duplicate")
            with self.assertRaises(ValueError):
                store.read("")
            with self.assertRaises(KeyError):
                store.read("missing")
            with self.assertRaises(ValueError) as bad_body_err:
                store.update("a", 123, 1)
            self.assertIn("body", str(bad_body_err.exception))
            for args in (("", "x", 1), ("a", None, 1), ("a", "x", 0), ("a", "x", True)):
                with self.subTest(args=args):
                    with self.assertRaises(ValueError) as err:
                        store.update(*args)
                    self.assertIs(type(err.exception), ValueError)

    def test_update_locks_immediately_before_reading_version(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "docs.db"
            store = DocumentStore(path)
            store.create("a", "first")
            observed = []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT body, version FROM documents"):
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
                return connect(*args, **kwargs, factory=ObservedConnection)

            with patch("app.sqlite3.connect", side_effect=observed_connect):
                updated = store.update("a", "second", 1)
            self.assertEqual(updated["version"], 2)
            self.assertEqual([True, True], observed)
