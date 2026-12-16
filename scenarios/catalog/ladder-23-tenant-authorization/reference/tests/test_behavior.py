import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tenants import Service


class TenantTests(unittest.TestCase):
    def test_roles_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db"
            service = Service(path)
            service.create_tenant("acme", "alice")
            service.grant("alice", "acme", "bob", "editor")
            service.put("bob", "acme", "readme", "hello")
            service = Service(path)
            self.assertEqual(service.get("alice", "acme", "readme"), "hello")
            self.assertEqual(service.documents("bob", "acme"), {"readme": "hello"})

    def test_same_document_name_remains_tenant_scoped(self):
        with tempfile.TemporaryDirectory() as folder:
            service = Service(Path(folder) / "db")
            service.create_tenant("one", "alice")
            service.create_tenant("two", "bob")
            service.put("alice", "one", "settings", "first")
            service.put("bob", "two", "settings", "second")
            self.assertEqual(service.get("alice", "one", "settings"), "first")
            with self.assertRaises(PermissionError):
                service.get("alice", "two", "settings")
            with self.assertRaises(PermissionError):
                service.documents("alice", "two")
            self.assertEqual(service.get("bob", "two", "settings"), "second")

    def test_authorization_last_admin_revoke_and_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            service = Service(Path(folder) / "db")
            service.create_tenant("acme", "alice")
            with self.assertRaises(ValueError):
                service.create_tenant("acme", "bob")

            with self.assertRaises(ValueError):
                service.grant("alice", "acme", "bob", "superadmin")
            with self.assertRaises(ValueError):
                service.grant("alice", "acme", "alice", "viewer")
            with self.assertRaises(ValueError):
                service.revoke("alice", "acme", "alice")
            with self.assertRaises(ValueError):
                service.revoke("alice", "acme", "ghost")

            service.grant("alice", "acme", "carol", "viewer")
            with self.assertRaises(PermissionError):
                service.grant("carol", "acme", "dave", "viewer")
            with self.assertRaises(PermissionError):
                service.revoke("carol", "acme", "alice")
            with self.assertRaises(PermissionError):
                service.put("carol", "acme", "doc", "nope")
            with self.assertRaises(PermissionError):
                service.delete("carol", "acme", "doc")

            with self.assertRaises(ValueError):
                service.put("alice", "acme", "doc", 123)
            with self.assertRaises(KeyError):
                service.get("alice", "acme", "missing")
            with self.assertRaises(KeyError):
                service.delete("alice", "acme", "missing")

            service.put("alice", "acme", "doc", "text")
            service.delete("alice", "acme", "doc")
            with self.assertRaises(KeyError):
                service.get("alice", "acme", "doc")

            service.grant("alice", "acme", "bob", "admin")
            service.grant("alice", "acme", "alice", "editor")
            service.revoke("bob", "acme", "carol")
            with self.assertRaises(PermissionError):
                service.documents("carol", "acme")
            service.grant("bob", "acme", "alice", "admin")
            service.revoke("bob", "acme", "alice")
            with self.assertRaises(PermissionError):
                service.documents("alice", "acme")

    def test_operations_lock_immediately_and_close_connections(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db"
            service = Service(path)
            service.create_tenant("acme", "alice")
            connections, observed = [], []
            connect = sqlite3.connect

            class ObservedConnection(sqlite3.Connection):
                def execute(connection, sql, *args, **kwargs):
                    cursor = super().execute(sql, *args, **kwargs)
                    if sql.startswith("SELECT role FROM memberships"):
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

            with patch("tenants.sqlite3.connect", side_effect=observed_connect):
                service.put("alice", "acme", "k", "v")
            self.assertEqual([True], observed)
            self.assertTrue(connections)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
