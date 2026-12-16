import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import import_stock, list_stock


class ImportTests(unittest.TestCase):
    def test_import_and_replace_quantity(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stock.db"
            self.assertEqual(import_stock(path, "sku,qty\na,2\nb,3\n"), 2)
            self.assertEqual(import_stock(path, "sku,qty\na,7\n"), 1)
            self.assertEqual(list_stock(path), [{"sku": "a", "qty": 7}, {"sku": "b", "qty": 3}])

    def test_large_quantities_persist_and_invalid_import_rolls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stock.db"
            digits = "9" * 5000
            self.assertEqual(import_stock(path, "sku,qty\nlarge,9223372036854775808\nhuge," + digits + "\n"), 2)
            expected = [{"sku": "huge", "qty": 10**5000 - 1}, {"sku": "large", "qty": 2**63}]
            self.assertEqual(list_stock(path), expected)
            for bad_csv in (
                "sku,qty\nhuge,1\nnew," + digits + "\nbad,-1\n",
                "wrong,header\na,1\n",
                "sku,qty\na,1,extra\n",
                "sku,qty\na,1\na,2\n",
                'sku,qty\n"unclosed,1\n',
            ):
                with self.subTest(bad_csv=bad_csv):
                    with self.assertRaises(ValueError) as err:
                        import_stock(path, bad_csv)
                    self.assertNotIn("unpack", str(err.exception))
            self.assertEqual(list_stock(path), expected)

    def test_import_and_list_close_connections(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stock.db"
            connections = []
            connect = sqlite3.connect

            def tracked_connect(*args, **kwargs):
                connection = connect(*args, **kwargs)
                connections.append(connection)
                return connection

            with patch("app.sqlite3.connect", side_effect=tracked_connect):
                self.assertEqual(import_stock(path, "sku,qty\na,1\n"), 1)
                self.assertEqual(list_stock(path), [{"sku": "a", "qty": 1}])
            self.assertEqual(len(connections), 2)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
