import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import migrate


class MigrationTests(unittest.TestCase):
    def _seed_v1(self, path, rows):
        with sqlite3.connect(path) as db:
            db.executescript(
                "CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT); PRAGMA user_version=1;"
            )
            for row in rows:
                db.execute("INSERT INTO people VALUES (?, ?, ?)", row)

    def test_version_and_rows_survive_upgrade(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "people.db"
            self._seed_v1(path, [(9, "Ada", "ada@example.org")])
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE "None" (x INTEGER)')
                db.execute('INSERT INTO "None" VALUES (42)')
            self.assertEqual(migrate(path), 2)
            self.assertEqual(migrate(path), 2)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT * FROM people").fetchall(), [(9, "Ada", "ada@example.org")])
                self.assertEqual(db.execute('SELECT x FROM "None"').fetchall(), [(42,)])
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_migration_locks_immediately_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "people.db"
            self._seed_v1(path, [(1, "Ada", " Ada@Example.ORG ")])
            connections, observed = [], []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT id, name, email FROM people"):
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

            with patch("app.sqlite3.connect", side_effect=observed_connect):
                self.assertEqual(migrate(path), 2)
            self.assertEqual([True], observed)
            self.assertTrue(connections)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")

    def test_invalid_version_missing_email_and_duplicates_roll_back(self):
        with tempfile.TemporaryDirectory() as folder:
            bad_ver = Path(folder) / "bad_ver.db"
            self._seed_v1(bad_ver, [(1, "Ada", "ada@example.org")])
            with sqlite3.connect(bad_ver) as db:
                db.execute("PRAGMA user_version=3")
            with self.assertRaises(ValueError):
                migrate(bad_ver)

            blank = Path(folder) / "blank.db"
            self._seed_v1(blank, [(1, "Ada", "  ")])
            with self.assertRaises(ValueError):
                migrate(blank)
            with sqlite3.connect(blank) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

            dup = Path(folder) / "dup.db"
            self._seed_v1(dup, [(1, "Ada", "Ada@example.org"), (2, "Grace", "ada@example.org")])
            with self.assertRaises(ValueError):
                migrate(dup)
            with sqlite3.connect(dup) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(len(db.execute("SELECT * FROM people").fetchall()), 2)
