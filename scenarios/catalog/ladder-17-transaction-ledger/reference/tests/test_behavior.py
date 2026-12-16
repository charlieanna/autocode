import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger import Ledger


class LedgerTests(unittest.TestCase):
    def test_transfer_survives_reopening_and_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.db"
            ledger = Ledger(path)
            ledger.create("a", 40)
            ledger.create("b")
            self.assertTrue(ledger.transfer("tx", "a", "b", 7))
            ledger = Ledger(path)
            self.assertFalse(ledger.transfer("tx", "a", "b", 7))
            self.assertEqual((ledger.balance("a"), ledger.balance("b")), (33, 7))

    def test_validation_conflicts_boundaries_and_missing_accounts(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = Ledger(Path(folder) / "ledger.db")
            for bad_balance in (-1, True, "5"):
                with self.subTest(bad_balance=bad_balance), self.assertRaises(ValueError):
                    ledger.create("bad", bad_balance)
            ledger.create("a", 10)
            ledger.create("b", 0)
            with self.assertRaises(ValueError):
                ledger.create("a", 5)
            with self.assertRaises(KeyError):
                ledger.balance("missing")
            for args in (
                ("k1", "a", "b", 0),
                ("k2", "a", "b", -1),
                ("k3", "a", "b", True),
                ("k4", "a", "a", 1),
            ):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    ledger.transfer(*args)
            self.assertTrue(ledger.transfer("one", "a", "b", 1))
            with self.assertRaises(ValueError):
                ledger.transfer("one", "a", "b", 2)
            with self.assertRaises(KeyError):
                ledger.transfer("miss", "a", "ghost", 1)
            with self.assertRaises(ValueError):
                ledger.transfer("over", "a", "b", 10)
            self.assertTrue(ledger.transfer("exact", "a", "b", 9))
            self.assertEqual((ledger.balance("a"), ledger.balance("b")), (0, 10))

    def test_transfer_locks_before_reading_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.db"
            ledger = Ledger(path)
            ledger.create("a", 10)
            ledger.create("b", 0)
            connections, observed = [], []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT source,target,amount FROM transfers"):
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

            with patch("ledger.sqlite3.connect", side_effect=observed_connect):
                self.assertTrue(ledger.transfer("locked", "a", "b", 4))
            self.assertEqual([True], observed)
            self.assertTrue(connections)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
