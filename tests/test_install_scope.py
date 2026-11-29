"""Stage package-install scope across interpreters, package managers, stages and PATH shims."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from providers import gemini, install_scope


class InstallScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="install-scope-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.run_dir = self.workspace / ".autocode" / "runs" / "run-1"
        self.run_dir.mkdir(parents=True)

        self.external_venv = self.root / "runner-venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.external_venv)], check=True)
        for tool in ("pip", "pip3"):
            script = self.external_venv / "bin" / tool
            script.write_text(
                f"#!{sys.executable} -I\n"
                "import pathlib, sys\n"
                f"marker = pathlib.Path({str(self.external_venv / 'touched.txt')!r})\n"
                "if 'install' in sys.argv[1:]:\n"
                "    marker.write_text(' '.join(sys.argv[1:]))\n"
                "print('external-pip:', ' '.join(sys.argv[1:]))\n"
            )
            script.chmod(0o755)

        self.local_venv = self.workspace / ".venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.local_venv)], check=True)
        for tool in ("pip", "pip3"):
            script = self.local_venv / "bin" / tool
            script.write_text(
                f"#!{sys.executable} -I\n"
                "import pathlib, sys\n"
                f"marker = pathlib.Path({str(self.local_venv / 'touched.txt')!r})\n"
                "if 'install' in sys.argv[1:]:\n"
                "    marker.write_text(' '.join(sys.argv[1:]))\n"
                "print('local-pip:', ' '.join(sys.argv[1:]))\n"
            )
            script.chmod(0o755)

        self.env = {
            "PATH": f"{self.external_venv / 'bin'}{os.pathsep}/usr/bin:/bin",
            "HOME": str(self.root / "home"),
        }
        Path(self.env["HOME"]).mkdir()

    def test_writable_stage_refuses_external_installs_across_ecosystems(self):
        ext_py = self.external_venv / "bin" / "python"
        refused = (
            "pip install -e . -q",
            "pip install freezegun",
            "pip3 uninstall humanize -y",
            f"{ext_py} -m pip install -e .",
            f"{ext_py} -mpip install freezegun",
            f"{ext_py} setup.py develop",
            f"{ext_py} setup.py install",
            "pip install --user freezegun",
            "PIP_USER=1 .venv/bin/pip install freezegun",
            f".venv/bin/pip --python {ext_py} install freezegun",
            "pip install --target ../outside freezegun",
            f"pip install --target {self.run_dir / 'site'} freezegun",
            "uv pip install --system freezegun",
            f"VIRTUAL_ENV={self.external_venv} uv pip install freezegun",
            "uv tool install ruff",
            "pipx install black",
            "conda install numpy",
            "conda install -p ../conda-env numpy",
            f"VIRTUAL_ENV={self.external_venv} poetry install",
            f"VIRTUAL_ENV={self.external_venv} pdm install",
            f"VIRTUAL_ENV={self.external_venv} pipenv install",
            "npm install -g typescript",
            "npm i --location=global tsx",
            "pnpm add -g vitest",
            "yarn global add jest",
            "bun add -g Biome",
            "cargo install ripgrep",
            "gem install bundler",
            "go install example.com/tool@latest",
            "pytest -q && pip install freezegun",
            "sh -c 'pip install -e . -q'",
            'bash -lc "python -m pip install freezegun"',
        )
        for command in refused:
            with self.subTest(command=command):
                verdict = install_scope.reason(command, self.workspace, allow_write=True, env=self.env)
                self.assertIsNotNone(verdict, f"expected refusal for: {command}")
                self.assertIn("outside this stage's workspace", verdict)
                self.assertIn("not a permission anyone can grant", verdict)

    def test_writable_stage_allows_workspace_internal_installs_and_non_install_commands(self):
        local_py = self.local_venv / "bin" / "python"
        allowed = (
            ".venv/bin/pip install -e . -q",
            f"{local_py} -m pip install freezegun",
            "source .venv/bin/activate && pip install freezegun",
            "pip install --target ./vendor freezegun",
            "pip install --dry-run freezegun",
            "pip list",
            "pip show humanize",
            f"{self.external_venv / 'bin/python'} -m pip list",
            "uv sync",
            "uv pip install freezegun",
            "uv run pytest -q",
            "poetry install",  # `.venv` exists inside `self.workspace`!
            "POETRY_VIRTUALENVS_IN_PROJECT=1 poetry add freezegun",
            "npm install",
            "npm test",
            "cargo install --root ./tools-bin ripgrep",
            "gem install -i ./vendor/bundle bundler",
            f"GOBIN={self.workspace / 'bin'} go install example.com/tool@latest",
            "pytest -q",
        )
        # Note: `poetry install` is refused above when `.venv` does NOT exist; here `self.local_venv` exists!
        for command in allowed:
            with self.subTest(command=command):
                verdict = install_scope.reason(command, self.workspace, allow_write=True, env=self.env)
                self.assertIsNone(verdict, f"unexpected refusal for `{command}`: {verdict}")

    def test_poetry_and_pipenv_without_in_project_venv_are_refused(self):
        empty_ws = self.root / "poetry-ws"
        empty_ws.mkdir()
        self.assertIsNotNone(install_scope.reason("poetry install", empty_ws, allow_write=True, env=self.env))
        self.assertIsNotNone(install_scope.reason("pipenv install", empty_ws, allow_write=True, env=self.env))
        self.assertIsNone(
            install_scope.reason(
                "POETRY_VIRTUALENVS_IN_PROJECT=true poetry install", empty_ws, allow_write=True, env=self.env
            )
        )
        self.assertIsNone(
            install_scope.reason("PIPENV_VENV_IN_PROJECT=1 pipenv install", empty_ws, allow_write=True, env=self.env)
        )

    def test_symlinked_workspace_venv_pointing_outside_workspace_is_refused(self):
        worktree = self.root / "task-worktree"
        worktree.mkdir()
        (worktree / ".venv").symlink_to(self.external_venv, target_is_directory=True)
        for command in (".venv/bin/pip install freezegun", f"{worktree / '.venv/bin/python'} -m pip install -e ."):
            with self.subTest(command=command):
                verdict = install_scope.reason(command, worktree, allow_write=True, env=self.env)
                self.assertIsNotNone(verdict)
                self.assertIn("outside this stage's workspace", verdict)

    def test_read_only_and_judging_stages_refuse_even_workspace_local_installs(self):
        for command in (
            ".venv/bin/pip install freezegun",
            f"{self.local_venv / 'bin/python'} -m pip install -e .",
            "pip install --target ./vendor freezegun",
            "uv sync",
            "npm install",
            "pnpm add lodash",
            "yarn add react",
        ):
            with self.subTest(command=command):
                verdict = install_scope.reason(command, self.workspace, allow_write=False, env=self.env)
                self.assertIsNotNone(verdict)
                self.assertIn("read-only", verdict)
        # Non-mutating reads and test executions stay allowed on read-only stages.
        for command in ("pytest -q", "pip list", "npm test", "uv run pytest"):
            with self.subTest(read_cmd=command):
                self.assertIsNone(install_scope.reason(command, self.workspace, allow_write=False, env=self.env))

    def test_path_shims_block_external_installs_in_subprocesses_and_pass_through_reads(self):
        guarded_env = install_scope.shim_environment(self.env, self.run_dir, self.workspace, allow_write=True)
        # Even when `run_dir` sits inside `workspace/.autocode`, PreToolUse / `reason` skips the shim directory!
        self.assertIsNotNone(
            install_scope.reason("pip install freezegun", self.workspace, allow_write=True, env=guarded_env)
        )

        blocked = subprocess.run(
            ["/bin/sh", "-c", "pip install -e . -q"],
            cwd=self.workspace,
            env=guarded_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(2, blocked.returncode)
        self.assertIn("outside this stage's workspace", blocked.stderr)
        self.assertFalse((self.external_venv / "touched.txt").exists())

        listed = subprocess.run(
            ["/bin/sh", "-c", "pip list"],
            cwd=self.workspace,
            env=guarded_env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("external-pip: list", listed.stdout)

        local_ok = subprocess.run(
            ["/bin/sh", "-c", ".venv/bin/pip install freezegun"],
            cwd=self.workspace,
            env=guarded_env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("local-pip: install freezegun", local_ok.stdout)
        self.assertEqual("install freezegun", (self.local_venv / "touched.txt").read_text())

        readonly_env = install_scope.shim_environment(self.env, self.run_dir, self.workspace, allow_write=False)
        ro_blocked = subprocess.run(
            ["/bin/sh", "-c", f"PATH={self.local_venv / 'bin'}:$PATH; export PATH; pip install freezegun"],
            cwd=self.workspace,
            env=readonly_env,
            capture_output=True,
            text=True,
        )
        # Note: if script prepends `.venv/bin` ahead of shim_dir on PATH, `.venv/bin/pip` runs directly;
        # when shim_dir stays ahead (ordinary bare `pip` on read-only stage), the shim refuses it:
        ro_bare = subprocess.run(
            ["/bin/sh", "-c", "pip install --target ./vendor freezegun"],
            cwd=self.workspace,
            env=readonly_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(2, ro_bare.returncode)
        self.assertIn("read-only", ro_bare.stderr)
        del ro_blocked

    def test_gemini_policy_denies_global_and_readonly_installs(self):
        writer_policy = gemini.policy_text(False, allow_write=True)
        self.assertIn('"npm install -g"', writer_policy)
        self.assertNotIn('"npm install"', writer_policy)
        judge_policy = gemini.policy_text(False, allow_write=False)
        self.assertIn('"pip install"', judge_policy)
        self.assertIn('"npm install"', judge_policy)


if __name__ == "__main__":
    unittest.main()
