"""Proof-local Python startup and discovery cannot write into or test the parent checkout."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_dependency_dirs as dependencies
import autocode_verify as verify


class ProofIsolationTests(unittest.TestCase):
    def test_copied_startup_modules_get_local_bytecode_even_when_writes_are_enabled(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            live = root / "live"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(live / ".venv")], check=True)
            site = next((live / ".venv/lib").glob("python*/site-packages"))
            (site / "startup.py").write_text(f"VALUE = {str(live)!r}\n")
            (site / "startup.pth").write_text("import startup\n")
            cache = site / "__pycache__"
            cache.mkdir()
            (cache / "sentinel.pyc").write_bytes(b"untouched")
            for linked in (False, True):
                with self.subTest(symlinked_cache=linked):
                    if linked:
                        cache.rename(site / "shared-cache")
                        cache.symlink_to(site / "shared-cache", target_is_directory=True)
                    tree = root / f"copy-{linked}"
                    tree.mkdir()
                    dependencies.expose_venv(live / ".venv", tree / ".venv", live=[live], tree=tree)
                    before = {p.name: p.read_bytes() for p in cache.iterdir()}
                    env = dict(os.environ)
                    for key in ("PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONPYCACHEPREFIX"):
                        env.pop(key, None)
                    result = subprocess.run(
                        [str(tree / ".venv/bin/python"), "-c", "import startup; print(startup.VALUE)"],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual(str(tree), result.stdout.strip())
                    self.assertEqual(before, {p.name: p.read_bytes() for p in cache.iterdir()})
                    copied = next((tree / ".venv/lib").glob("python*/site-packages")) / "__pycache__"
                    self.assertFalse(copied.is_symlink())
                    self.assertTrue(list(copied.glob("startup.*.pyc")))

    def test_importing_installed_packages_never_writes_bytecode_into_live_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            live, tree, outside = root / "live", root / "tree", root / "outside"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(live / ".venv")], check=True)
            site = next((live / ".venv/lib").glob("python*/site-packages"))
            for package in (site / "regular", outside):
                (package / "nested").mkdir(parents=True)
                (package / "__init__.py").write_text("from .nested import value\n")
                (package / "nested/__init__.py").write_text("value = 42\n")
            (outside / "nested/loop").symlink_to(outside, target_is_directory=True)
            (site / "linked").symlink_to(outside, target_is_directory=True)
            tree.mkdir()
            dependencies.expose_venv(live / ".venv", tree / ".venv", live=[live], tree=tree)
            env = dict(os.environ)
            for key in ("PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONPYCACHEPREFIX"):
                env.pop(key, None)
            result = subprocess.run(
                [str(tree / ".venv/bin/python"), "-c", "import regular, linked; print(regular.value, linked.value)"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("42 42", result.stdout.strip())
            for package in (site / "regular", outside):
                with self.subTest(package=package):
                    self.assertFalse(list(package.rglob("__pycache__")))
            copied = next((tree / ".venv/lib").glob("python*/site-packages"))
            for package in ("regular", "linked"):
                self.assertTrue(list((copied / package).rglob("*.pyc")))
            self.assertEqual((copied / "linked").resolve(), (copied / "linked/nested/loop").resolve())

    def test_symlinked_site_packages_and_parent_directories_have_local_caches(self):
        for linked_part in ("site-packages", "python", "inside-venv"):
            with self.subTest(linked_part=linked_part), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                live, tree = root / "live", root / "tree"
                subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(live / ".venv")], check=True)
                site = next((live / ".venv/lib").glob("python*/site-packages"))
                (site / "dependency").mkdir()
                (site / "dependency/__init__.py").write_text("value = 42\n")
                linked = site.parent if linked_part == "python" else site
                outside = (live / ".venv/internal-site") if linked_part == "inside-venv" else root / "external"
                linked.rename(outside)
                linked.symlink_to(outside, target_is_directory=True)
                tree.mkdir()
                dependencies.expose_venv(live / ".venv", tree / ".venv", live=[live], tree=tree)
                env = dict(os.environ)
                for key in ("PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONPYCACHEPREFIX"):
                    env.pop(key, None)
                result = subprocess.run(
                    [str(tree / ".venv/bin/python"), "-c", "import dependency; print(dependency.value)"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual("42", result.stdout.strip())
                self.assertFalse(list(outside.rglob("__pycache__")))
                copy_site = next((tree / ".venv/lib").glob("python*/site-packages"))
                self.assertTrue(list((copy_site / "dependency").glob("__pycache__/*.pyc")))

    def test_site_packages_linked_to_workspace_source_uses_the_proof_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            live, tree = root / "live", root / "tree"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(live / ".venv")], check=True)
            for project, value in ((live, "live"), (tree, "proof")):
                (project / "src/editable").mkdir(parents=True)
                (project / "src/editable/__init__.py").write_text(f"value = {value!r}\n")
            site = next((live / ".venv/lib").glob("python*/site-packages"))
            site.rmdir()
            site.symlink_to(live / "src", target_is_directory=True)
            dependencies.expose_venv(live / ".venv", tree / ".venv", live=[live], tree=tree)
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("PYTHONPATH", None)
            result = subprocess.run(
                [str(tree / ".venv/bin/python"), "-c", "import editable; print(editable.value)"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("proof", result.stdout.strip())

    def test_an_installed_link_chain_into_source_points_at_the_proof_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            live, tree = root / "live", root / "tree"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(live / ".venv")], check=True)
            for project, value in ((live, "live"), (tree, "proof")):
                (project / "src/editable").mkdir(parents=True)
                (project / "src/editable/__init__.py").write_text(f"value = {value!r}\n")
            alias = root / "outside-alias"
            alias.symlink_to(live / "src/editable", target_is_directory=True)
            site = next((live / ".venv/lib").glob("python*/site-packages"))
            (site / "editable").symlink_to(alias, target_is_directory=True)
            dependencies.expose_venv(live / ".venv", tree / ".venv", live=[live], tree=tree)
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("PYTHONPATH", None)
            result = subprocess.run(
                [str(tree / ".venv/bin/python"), "-c", "import editable; print(editable.value)"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("proof", result.stdout.strip())

    def test_empty_base_discovery_never_imports_the_parent_tests(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            parent, tree, dep = root / "parent", root / "base", root / "dependency"
            (parent / "tests").mkdir(parents=True)
            tree.mkdir()
            dep.mkdir()
            (parent / "tests/__init__.py").write_text("")
            (parent / "tests/test_wrong.py").write_text('raise RuntimeError("PARENT_TESTS_IMPORTED")\n')
            for local in ("absent", "namespace", "package"):
                with self.subTest(local_tests=local):
                    if local != "absent":
                        (tree / "tests").mkdir(exist_ok=True)
                        (tree / "tests/test_local.py").write_text(
                            "import unittest\nclass Local(unittest.TestCase):\n def test_ok(self): pass\n"
                        )
                    if local == "package":
                        (tree / "tests/__init__.py").write_text("")
                    env = verify.test_environment(
                        tree, {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (parent, dep, tree)))}
                    )
                    self.assertNotIn(str(parent), env["PYTHONPATH"].split(os.pathsep))
                    self.assertIn(str(dep), env["PYTHONPATH"].split(os.pathsep))
                    result = subprocess.run(
                        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                        cwd=tree,
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotIn("PARENT_TESTS_IMPORTED", result.stderr)
                    if local != "absent":
                        self.assertEqual(0, result.returncode, result.stderr)
                        self.assertIn("test_ok", result.stderr)
