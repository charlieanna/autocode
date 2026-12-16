import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deployment import __main__ as cli
from deployment import plan, write_plan


class DeploymentTests(unittest.TestCase):
    def test_database_precedes_service_and_resolves_env(self):
        manifest = {
            "services": {
                "api": {
                    "depends_on": ["db"],
                    "ports": [8080, 1],
                    "env": {"URL": "http://${HOST}:80", "MODE": "${MODE:-prod}"},
                },
                "db": {"ports": [65535]},
                "alpha": {"ports": []},
            }
        }
        result = plan(manifest, {"HOST": "localhost"})
        self.assertEqual([row["name"] for row in result], ["alpha", "db", "api"])
        self.assertEqual(result[2]["depends_on"], ["db"])
        self.assertEqual(result[2]["ports"], [1, 8080])
        self.assertEqual(result[2]["env"], {"MODE": "prod", "URL": "http://localhost:80"})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "plan.json"
            fsynced_sizes = []
            real_fsync = os.fsync

            def observed_fsync(fd):
                fsynced_sizes.append(os.fstat(fd).st_size)
                return real_fsync(fd)

            with patch("deployment.os.fsync", side_effect=observed_fsync):
                self.assertEqual(write_plan(manifest, {"HOST": "localhost"}, output), result)
            self.assertTrue(fsynced_sizes and all(size > 0 for size in fsynced_sizes))
            text = output.read_text()
            self.assertTrue(text.endswith("\n"))
            self.assertEqual(json.loads(text), result)

            with patch("deployment.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    write_plan(manifest, {"HOST": "localhost"}, output)
            self.assertEqual(list(root.glob(".deployment-*")), [])

    def test_validation_ports_cycles_and_templates(self):
        for bad_manifest, bad_env in (
            ({"services": {}}, "not-dict"),
            ({"services": {}}, {"K": 1}),
            ({"wrong": {}}, {}),
            ({"services": {"": {}}}, {}),
            ({"services": {"a": {"unknown": 1}}}, {}),
            ({"services": {"a": {"depends_on": ["missing"]}}}, {}),
            ({"services": {"a": {"ports": [0]}}}, {}),
            ({"services": {"a": {"ports": [65536]}}}, {}),
            ({"services": {"a": {"ports": [True]}}}, {}),
            ({"services": {"a": {"ports": [80]}, "b": {"ports": [80]}}}, {}),
            ({"services": {"a": {"env": {1: "v"}}}}, {}),
            ({"services": {"a": {"env": {"K": 1}}}}, {}),
            ({"services": {"a": {"env": {"K": "${MISSING}"}}}}, {}),
            ({"services": {"a": {"env": {"K": "${UNCLOSED"}}}}, {}),
            ({"services": {"a": {"depends_on": ["b"]}, "b": {"depends_on": ["a"]}}}, {}),
        ):
            with self.subTest(bad_manifest=bad_manifest, bad_env=bad_env), self.assertRaises(ValueError):
                plan(bad_manifest, bad_env)

    def test_cli_writes_plan_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            env_file = root / "env.json"
            output = root / "out.json"
            manifest.write_text(json.dumps({"services": {"web": {"ports": [80], "env": {"H": "${H}"}}}}))
            env_file.write_text(json.dumps({"H": "example"}))

            with patch.object(
                sys, "argv", ["deployment", str(manifest), "--env", str(env_file), "--output", str(output)]
            ):
                self.assertEqual(cli.main(), 0)
            self.assertEqual(json.loads(output.read_text())[0]["env"], {"H": "example"})

            bad_env = root / "bad_env.json"
            bad_env.write_text("{}")
            stderr = io.StringIO()
            with (
                patch.object(
                    sys, "argv", ["deployment", str(manifest), "--env", str(bad_env), "--output", str(output)]
                ),
                contextlib.redirect_stderr(stderr),
            ):
                self.assertEqual(cli.main(), 2)
            self.assertTrue(stderr.getvalue().startswith("error: "))

            proc = subprocess.run(
                [sys.executable, "-m", "deployment", str(manifest), "--env", str(env_file), "--output", str(output)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
