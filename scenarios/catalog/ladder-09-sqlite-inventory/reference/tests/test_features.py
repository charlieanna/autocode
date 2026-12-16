import contextlib
import io
import json
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class InventoryTests(unittest.TestCase):
    def setUp(self):
        if hasattr(signal, "SIGALRM"):
            previous = signal.signal(signal.SIGALRM, self._on_timeout)
            signal.alarm(10)
            self.addCleanup(signal.signal, signal.SIGALRM, previous)
            self.addCleanup(signal.alarm, 0)

    @staticmethod
    def _on_timeout(_signum, _frame):
        raise AssertionError("operation timed out")

    def run_cli(self, db_path, *args):
        return subprocess.run(
            [sys.executable, "-m", "app", "--db", str(db_path), *args],
            capture_output=True,
            text=True,
            timeout=3,
        )

    def test_00_inventory_survives_another_process(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "stock.db"
            added = self.run_cli(db_path, "add", "apple", "5")
            self.assertEqual(added.returncode, 0, added.stderr)
            listed = self.run_cli(db_path, "list")
            self.assertEqual(json.loads(listed.stdout), [{"sku": "apple", "quantity": 5}])

    def test_integer_boundary_adjustment_is_exact(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "stock.db"
            for args in (["add", "part", str(2**63 - 1)], ["adjust", "part", "2"]):
                result = self.run_cli(db_path, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
            result = self.run_cli(db_path, "list")
            self.assertEqual(json.loads(result.stdout), [{"sku": "part", "quantity": 2**63 + 1}])

    def test_zero_negative_adjust_delete_and_error_refusals(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "stock.db"
            self.assertEqual(self.run_cli(db_path, "add", "zero", "0").returncode, 0)
            self.assertEqual(self.run_cli(db_path, "add", "apple", "5").returncode, 0)
            self.assertEqual(self.run_cli(db_path, "adjust", "apple", "-2").returncode, 0)
            self.assertEqual(
                json.loads(self.run_cli(db_path, "list").stdout),
                [{"sku": "apple", "quantity": 3}, {"sku": "zero", "quantity": 0}],
            )
            self.assertEqual(self.run_cli(db_path, "adjust", "apple", "-3").returncode, 0)
            self.assertEqual(
                json.loads(self.run_cli(db_path, "list").stdout),
                [{"sku": "apple", "quantity": 0}, {"sku": "zero", "quantity": 0}],
            )
            self.assertEqual(self.run_cli(db_path, "delete", "zero").returncode, 0)
            self.assertEqual(
                json.loads(self.run_cli(db_path, "list").stdout),
                [{"sku": "apple", "quantity": 0}],
            )
            for bad_args in (
                ["add", "", "1"],
                ["add", "bad", "-1"],
                ["add", "bad", "not-int"],
                ["add", "bad", "1__2"],
                ["add", "apple", "1"],
                ["adjust", "missing", "1"],
                ["adjust", "apple", "-1"],
                ["delete", "missing"],
            ):
                with self.subTest(bad_args=bad_args):
                    res = self.run_cli(db_path, *bad_args)
                    self.assertEqual((res.returncode, res.stdout), (2, ""))
                    self.assertTrue(res.stderr)

    def test_command_locks_immediately_before_reading_quantity(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "stock.db"
            self.assertEqual(app.main(["--db", str(db_path), "add", "apple", "5"]), 0)
            observed = []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT quantity FROM inventory"):
                        contender = connect(db_path, timeout=0)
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
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = app.main(["--db", str(db_path), "adjust", "apple", "1"])
            self.assertEqual((code, observed), (0, [True]))
