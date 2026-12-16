import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from buildgraph import Builder, topology


class BuildTests(unittest.TestCase):
    def test_build_and_reuse(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cache.json"
            graph = {"app": ["lib"], "lib": []}
            calls = []

            def compiler(node, source, deps):
                calls.append(node)
                return source + "".join(deps.values())

            self.assertEqual(topology(graph), ["lib", "app"])
            self.assertEqual(topology({"z": [], "a": []}), ["a", "z"])
            self.assertEqual(Builder(graph, path).build({"lib": "L", "app": "A"}, compiler), {"lib": "L", "app": "AL"})
            calls.clear()
            Builder(graph, path).build({"lib": "L", "app": "A"}, compiler)
            self.assertEqual(calls, [])

    def test_diamond_invalidation_and_failed_build_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cache"
            graph = {"root": [], "a": ["root"], "b": ["root"], "app": ["a", "b"]}
            sources = {key: key for key in graph}
            calls = []

            def compiler(node, source, deps):
                calls.append(node)
                return source + "".join(deps.values())

            Builder(graph, path).build(sources, compiler)
            before = path.read_bytes()
            sources["root"] = "changed"
            calls.clear()

            def fail(node, source, deps):
                if node == "b":
                    raise RuntimeError("broken compiler")
                return compiler(node, source, deps)

            with self.assertRaises(RuntimeError):
                Builder(graph, path).build(sources, fail)
            self.assertEqual(path.read_bytes(), before)
            calls.clear()
            Builder(graph, path).build(sources, compiler)
            self.assertEqual(calls, ["root", "a", "b", "app"])

    def test_validation_corrupt_cache_and_atomic_persistence(self):
        with self.assertRaises(ValueError):
            topology({"a": ["missing"]})
        with self.assertRaises(ValueError):
            topology({"a": ["b"], "b": ["a"]})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "cache.json"
            builder = Builder({"a": []}, path)
            with self.assertRaises(ValueError):
                builder.build({"a": 1}, lambda n, s, d: str(s))
            with self.assertRaises(ValueError):
                builder.build({"a": "ok"}, lambda n, s, d: 123)
            for bad_cache in ("{corrupt", '["not-dict"]', '{"a": {"fingerprint": "x"}}'):
                path.write_text(bad_cache)
                with self.subTest(bad_cache=bad_cache):
                    with self.assertRaises(ValueError) as err:
                        builder.build({"a": "ok"}, lambda n, s, d: s)
                    self.assertIs(type(err.exception), ValueError)
            path.unlink()

            fsynced_sizes = []
            real_fsync = os.fsync

            def observed_fsync(fd):
                fsynced_sizes.append(os.fstat(fd).st_size)
                return real_fsync(fd)

            with patch("buildgraph.os.fsync", side_effect=observed_fsync):
                self.assertEqual(builder.build({"a": "ok"}, lambda n, s, d: s), {"a": "ok"})
            self.assertTrue(fsynced_sizes and all(size > 0 for size in fsynced_sizes))

            with patch("buildgraph.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    builder.build({"a": "next"}, lambda n, s, d: s)
            self.assertEqual(list(root.glob(".build-*")), [])
