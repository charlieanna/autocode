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

    def test_worktree_plan_checks_and_run_python_bind_main_checkout_editable_venv_to_worktree(self):
        # #4529: when a run executes in a linked Git worktree (including a second-level `.autocode/worktrees/<slug>`
        # checkout) and the main checkout's `.venv` has an editable install pointing into the main checkout,
        # `resolved_project_python`, `run_python`, `plan_interpreter`, and `toolchain.discover` must bind a
        # worktree-owned venv view whose imports resolve to the worktree's Builder code, never the main checkout's.
        import autocode_plan_interpreter as plan_interpreter
        import autocode_test_environment as test_environment
        import autocode_toolchain as toolchain

        main_checkout = self.home / "main-checkout"
        _init_package_repo(main_checkout, fixed=False)
        main_venv = main_checkout / ".venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(main_venv)], check=True)
        main_site = next((main_venv / "lib").glob("python*/site-packages"))
        dist_info = main_site / "legacy_name-0.9.0.dist-info"
        dist_info.mkdir(exist_ok=True)
        (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: legacy-name\nVersion: 0.9.0\n")
        (dist_info / "direct_url.json").write_text(
            json.dumps({"dir_info": {"editable": True}, "url": main_checkout.resolve().as_uri()})
        )
        finder = "__editable___legacy_name_0_9_0_finder"
        (main_site / "__editable__.legacy_name-0.9.0.pth").write_text(f"import {finder}; {finder}.install()\n")
        pkg_dir = str((main_checkout / "src" / "humanize_demo").resolve())
        (main_site / f"{finder}.py").write_text(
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

        git = ["git", "-C", str(main_checkout)]
        parent_wt = self.home / "parent-worktree"
        subprocess.run([*git, "worktree", "add", "-q", "-b", "parent-branch", str(parent_wt)], check=True)
        self.addCleanup(subprocess.run, [*git, "worktree", "remove", "--force", str(parent_wt)], check=False)
        task_wt = parent_wt / ".autocode" / "worktrees" / "task-4529"
        subprocess.run(
            ["git", "-C", str(parent_wt), "worktree", "add", "-q", "-b", "autocode/task-4529", str(task_wt)],
            check=True,
        )
        self.addCleanup(subprocess.run, [*git, "worktree", "remove", "--force", str(task_wt)], check=False)

        # Builder modifies code only inside `task_wt`, leaving `main_checkout` unfixed.
        (task_wt / "src" / "humanize_demo" / "number.py").write_text(
            "def intcomma(value: int) -> str:\n    return f'{value:,}'\n",
            encoding="utf-8",
        )
        (task_wt / "tests" / "test_number.py").write_text(
            "import unittest\nfrom humanize_demo import intcomma\n\n"
            "class NumberTests(unittest.TestCase):\n"
            "    def test_small(self):\n"
            "        self.assertEqual('42', intcomma(42))\n\n"
            "    def test_large(self):\n"
            "        self.assertEqual('1,000,000', intcomma(1000000))\n",
            encoding="utf-8",
        )

        main_py = str(main_venv / "bin" / "python")
        state = {
            "workspace": str(task_wt),
            "project_workspace": str(parent_wt),
            "task": "Format large numbers with commas.",
            "user_events": [],
            "settings": {
                "protected_tests": {"command": f"{main_py} -m unittest discover -s tests -v"},
            },
        }
        resolved = test_environment.resolved_project_python(state, task_wt)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved, test_environment.run_python(state, task_wt))
        self.assertTrue(Path(resolved).parent.resolve().is_relative_to(task_wt.resolve()), resolved)
        self.assertNotEqual(main_py, resolved)

        body = {
            "acceptance_criteria": [
                {"id": "AC1", "verification_method": "Run `.venv/bin/python -m unittest tests.test_number`."},
                {"id": "AC2", "verification_method": f"Run `{main_py} -m unittest tests.test_number`."},
            ],
            "initial_task": {
                "validation_plan": ["Run `python3 -m unittest tests.test_number`."],
                "requirements": [],
            },
            "milestones": [],
        }
        rewritten = plan_interpreter.apply(state, body, origin="planner_draft")
        check_cmd = rewritten["initial_task"]["validation_plan"][0].strip("Run `").rstrip("`.")
        self.assertTrue(check_cmd.startswith(resolved), check_cmd)
        self.assertIn(
            f"`{resolved} -m unittest tests.test_number`", rewritten["acceptance_criteria"][0]["verification_method"]
        )
        self.assertIn(
            f"`{resolved} -m unittest tests.test_number`", rewritten["acceptance_criteria"][1]["verification_method"]
        )

        # Running the planned check command without PYTHONPATH imports task_wt's code, whereas main_py fails!
        bad_run = subprocess.run(
            [main_py, "-m", "unittest", "tests.test_number"], cwd=task_wt, capture_output=True, text=True
        )
        self.assertNotEqual(0, bad_run.returncode, "main checkout venv imports unfixed main_checkout code")
        good_run = subprocess.run(
            [resolved, "-m", "unittest", "tests.test_number"], cwd=task_wt, capture_output=True, text=True
        )
        self.assertEqual(0, good_run.returncode, good_run.stderr)

        # Contained toolchain discovery admits the worktree-owned venv view and mounts main_venv read-only, not main_checkout.
        discovered = toolchain.discover(
            task_wt, [f"{resolved} -m unittest tests.test_number"], {"PATH": "/usr/bin:/bin"}
        )
        self.assertIn(str(main_venv.resolve()), discovered["read_roots"])
        self.assertNotIn(str(main_checkout.resolve()), discovered["read_roots"])

        # Scratch trees (write_acceptance_tests preflight, non-suite check_in_tree commands, relative _external_venv
        # commands, plan_base_guards, and full regression proof) must materialize their own tree-bound venv view
        # rather than rewriting `<task_wt>/.autocode/dependencies/_external_venv/<key>` to a missing `<tree>/...` path
        # or leaking live `task_wt` source into a base-commit tree.
        import autocode_plan_base_guards as plan_base_guards

        base_rev = subprocess.run(
            ["git", "-C", str(task_wt), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        preflight = verify.scratch_run(
            task_wt,
            self.home / "acceptance-preflight",
            tests=["tests/test_number.py"],
            command=check_cmd,
            acceptance_preflight=True,
        )
        self.assertEqual("", preflight["error"], preflight)
        self.assertIn("tests.test_number.NumberTests.test_large", preflight["results"]["passed"])

        rel_py = str(Path(resolved).relative_to(task_wt))
        for raw_cmd in (
            f"{resolved} -c \"import humanize_demo; assert humanize_demo.intcomma(1000000) == '1,000,000'\"",
            f"{rel_py} -c \"import humanize_demo; assert humanize_demo.intcomma(1000000) == '1,000,000'\"",
        ):
            probe = verify.scratch_run(task_wt, self.home / "non-suite-probe", command=raw_cmd)
            self.assertEqual((0, ""), (probe["exit_code"], probe["error"]), probe)

        # On base commit number.py is unfixed, so a guard asserting comma formatting on base must be observed as
        # failing on base rather than silently returning [] on exit 127 or leaking live `task_wt` source.
        candidate_test = (task_wt / "tests" / "test_number.py").read_text(encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(task_wt), "checkout", "--", "src/humanize_demo/number.py", "tests/test_number.py"],
            check=True,
        )
        (task_wt / "tests" / "test_guard_fail.py").write_text(
            "import unittest\nfrom humanize_demo import intcomma\n\n"
            "class GuardFailTests(unittest.TestCase):\n"
            "    def test_already_formatted(self):\n"
            "        self.assertEqual('1,000,000', intcomma(1000000))\n",
            encoding="utf-8",
        )
        subprocess.run(
            ["git", "-C", str(task_wt), "-c", "user.name=t", "-c", "user.email=t@e", "add", "tests/test_guard_fail.py"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(task_wt), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "base-guard"],
            check=True,
        )
        base_with_guard = subprocess.run(
            ["git", "-C", str(task_wt), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        (task_wt / "src" / "humanize_demo" / "number.py").write_text(
            "def intcomma(value: int) -> str:\n    return f'{value:,}'\n",
            encoding="utf-8",
        )
        (task_wt / "tests" / "test_number.py").write_text(candidate_test, encoding="utf-8")
        observed = plan_base_guards.observe(
            {**state, "base_commit": base_with_guard},
            {"acceptance_criteria": [{"id": "G1", "verification_method": "guard: test_already_formatted"}]},
        )
        self.assertEqual(["G1"], [row["id"] for row in observed], observed)

        proof = verify.verify(
            task_wt,
            base_rev,
            self.home / "full-proof-4529",
            framework=verify.command_framework(check_cmd),
            suite_command=check_cmd,
        )
        self.assertEqual("PASS", proof["verdict"], proof)
        self.assertIn("tests.test_number.NumberTests.test_large", proof["fail_to_pass"])


if __name__ == "__main__":
    unittest.main()
