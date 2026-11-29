"""Proof and diff-coverage custody when the test command runs an external Python virtualenv.

Reproduces both failures in ``docs/bugs/2026-11-29-real-repo-sweep.md`` without a model:
1. Run 1: an external virtualenv has an editable ``.pth`` / PEP 660 finder pointing into the live workspace.
2. Run 2: the shared external virtualenv still holds Run 1's editable install pointing into Run 1's checkout.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_verify as verify


def _init_package_repo(root: Path, *, fixed: bool) -> str:
    root.mkdir(parents=True, exist_ok=True)
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@e"]
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "humanize-demo"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (root / "src" / "humanize_demo").mkdir(parents=True)
    (root / "src" / "humanize_demo" / "__init__.py").write_text(
        "from .number import intcomma\n__all__ = ['intcomma']\n",
        encoding="utf-8",
    )
    (root / "src" / "humanize_demo" / "number.py").write_text(
        "def intcomma(value: int) -> str:\n    return str(value)\n",
        encoding="utf-8",
    )
    (root / "tests").mkdir()
    (root / "tests" / "test_number.py").write_text(
        "import unittest\nfrom humanize_demo import intcomma\n\n"
        "class NumberTests(unittest.TestCase):\n"
        "    def test_small(self):\n"
        "        self.assertEqual('42', intcomma(42))\n",
        encoding="utf-8",
    )
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    base = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    if fixed:
        (root / "src" / "humanize_demo" / "number.py").write_text(
            "def intcomma(value: int) -> str:\n    return f'{value:,}'\n",
            encoding="utf-8",
        )
        (root / "tests" / "test_number.py").write_text(
            "import unittest\nfrom humanize_demo import intcomma\n\n"
            "class NumberTests(unittest.TestCase):\n"
            "    def test_small(self):\n"
            "        self.assertEqual('42', intcomma(42))\n\n"
            "    def test_large(self):\n"
            "        self.assertEqual('1,000,000', intcomma(1000000))\n",
            encoding="utf-8",
        )
    return base


class ExternalVenvCustodyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="external-venv-proof-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.external = self.home / "shared-runner-venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.external)], check=True)
        self.site = next((self.external / "lib").glob("python*/site-packages"))

    def _install_editable_pth(self, target_checkout: Path, *, pep660_finder: bool = False) -> None:
        dist_info = self.site / "humanize_demo-0.1.0.dist-info"
        dist_info.mkdir(exist_ok=True)
        (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: humanize-demo\nVersion: 0.1.0\n")
        (dist_info / "direct_url.json").write_text(
            json.dumps({"dir_info": {"editable": True}, "url": target_checkout.resolve().as_uri()})
        )
        if pep660_finder:
            # Setuptools/Hatchling PEP 660 style MetaPathFinder installed ahead of sys.path (PYTHONPATH).
            finder = "__editable___humanize_demo_0_1_0_finder"
            (self.site / "__editable__.humanize_demo-0.1.0.pth").write_text(f"import {finder}; {finder}.install()\n")
            pkg_dir = str((target_checkout / "src" / "humanize_demo").resolve())
            (self.site / f"{finder}.py").write_text(
                "import sys\n"
                "from importlib.machinery import PathFinder\n"
                f"MAPPING = {{'humanize_demo': {pkg_dir!r}}}\n"
                "class _Finder:\n"
                "    @classmethod\n"
                "    def find_spec(cls, fullname, path=None, target=None):\n"
                "        if fullname == 'humanize_demo':\n"
                "            return PathFinder.find_spec(fullname, [str(__import__('pathlib').Path(MAPPING['humanize_demo']).parent)])\n"
                "        return None\n"
                "def install():\n"
                "    if _Finder not in sys.meta_path:\n"
                "        sys.meta_path.insert(0, _Finder)\n"
            )
        else:
            (self.site / "_editable_impl_humanize_demo.pth").write_text(str((target_checkout / "src").resolve()) + "\n")

    def test_external_venv_editable_pointing_into_live_workspace_proves_cleanly(self):
        workspace = self.home / "run-1-workspace"
        base = _init_package_repo(workspace, fixed=True)
        for pep660 in (False, True):
            with self.subTest(pep660_finder=pep660):
                for item in list(self.site.iterdir()):
                    if "humanize_demo" in item.name or "editable" in item.name:
                        if item.is_dir():
                            for child in item.iterdir():
                                child.unlink()
                            item.rmdir()
                        else:
                            item.unlink()
                self._install_editable_pth(workspace, pep660_finder=pep660)
                before_bytes = {p: p.read_bytes() for p in self.site.rglob("*") if p.is_file() and not p.is_symlink()}
                evidence_dir = self.home / f"proof-run1-{int(pep660)}"
                command = f"{self.external / 'bin/python'} -m unittest discover -s tests -v"
                result = verify.verify(
                    workspace,
                    base,
                    evidence_dir,
                    framework=verify.command_framework(command),
                    suite_command=command,
                )
                self.assertEqual("PASS", result["verdict"], result)
                self.assertEqual([], result["unverified"])
                self.assertEqual(["tests.test_number.NumberTests.test_large"], result["fail_to_pass"])
                for check_name in ("regression_on_base", "regression_on_candidate"):
                    binding = result["checks"][check_name]["source_binding"]
                    self.assertEqual("established", binding["status"], binding)
                after_bytes = {p: p.read_bytes() for p in self.site.rglob("*") if p.is_file() and not p.is_symlink()}
                self.assertEqual(before_bytes, after_bytes, "the external virtualenv on disk is never modified")

    def test_external_venv_editable_from_another_runs_checkout_proves_cleanly(self):
        run1_workspace = self.home / "run-1-workspace"
        _init_package_repo(run1_workspace, fixed=True)
        self._install_editable_pth(run1_workspace, pep660_finder=True)

        run2_workspace = self.home / "run-2-workspace"
        base = _init_package_repo(run2_workspace, fixed=True)
        command = f"{self.external / 'bin/python'} -m unittest discover -s tests -v"
        result = verify.verify(
            run2_workspace,
            base,
            self.home / "proof-run2",
            framework=verify.command_framework(command),
            suite_command=command,
        )
        self.assertEqual("PASS", result["verdict"], result)
        self.assertEqual([], result["unverified"])
        self.assertEqual(["tests.test_number.NumberTests.test_large"], result["fail_to_pass"])
        for check_name in ("regression_on_base", "regression_on_candidate"):
            binding = result["checks"][check_name]["source_binding"]
            self.assertEqual("established", binding["status"], binding)


if __name__ == "__main__":
    unittest.main()
