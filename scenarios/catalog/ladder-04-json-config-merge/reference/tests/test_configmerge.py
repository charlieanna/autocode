import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from configmerge import main, merge


class ConfigMergeTests(unittest.TestCase):
    def test_nested(self):
        self.assertEqual(
            merge({"db": {"host": "local", "port": 10}}, {"db": {"port": 20}}), {"db": {"host": "local", "port": 20}}
        )

    def test_arrays_replace(self):
        self.assertEqual(merge({"a": [1, 2]}, {"a": [3]}), {"a": [3]})

    def test_inputs_preserved(self):
        base = {"a": {"x": 1}}
        override = {"a": {"y": 2}}
        merge(base, override)
        self.assertEqual(base, {"a": {"x": 1}})
        self.assertEqual(override, {"a": {"y": 2}})

    def test_non_object_inputs_rejected(self):
        with self.assertRaises(ValueError):
            merge([1], {})
        with self.assertRaises(ValueError):
            merge({}, [1])

    def test_cli_merges_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / "base.json"
            override = root / "override.json"
            bad = root / "bad.json"
            base.write_text('{"b": 1, "a": {"x": 1, "y": 2}}', encoding="utf-8")
            override.write_text('{"a": {"y": null}}', encoding="utf-8")
            bad.write_text("[1, 2]", encoding="utf-8")

            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main([str(base), str(override)])
            self.assertEqual(
                (code, stdout.getvalue(), stderr.getvalue()), (0, '{"a": {"x": 1, "y": null}, "b": 1}\n', "")
            )

            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main([str(base), str(bad)])
            self.assertEqual((code, stdout.getvalue()), (2, ""))
            self.assertTrue(stderr.getvalue())

            proc = subprocess.run(
                [sys.executable, "-m", "configmerge", str(base), str(override)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(json.loads(proc.stdout), {"a": {"x": 1, "y": None}, "b": 1})
