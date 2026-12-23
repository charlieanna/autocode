"""Multi-language framework detection, scratch-tree execution, and per-test result parsing.

Implements the clean-core execution seam consumed by both AutoCode's proof engine and
``tools/setup_sweep.py --candidate-package src/autocode``, with zero legacy ``tools/``
imports and zero ``.zip`` bundles.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from autocode.providers.env import scrub_env

from .baseline import materialize_effective_base
from .baseline import remove_tree as _remove_scratch_tree
from .classify import is_test_path as is_test_path

REPORTERS_DIR = Path(__file__).resolve().parent / "reporters"
NODE_REPORTER = REPORTERS_DIR / "node_reporter.cjs"
VITEST_REPORTER = REPORTERS_DIR / "vitest_reporter.cjs"

_UNITTEST_STATUS_PAT = r"(ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)"
_UNITTEST_ROW_RE = re.compile(rf"^(\S+)\s+\(([^)]+)\)\s+\.\.\.\s+{_UNITTEST_STATUS_PAT}$")
_UNITTEST_HEADER_RE = re.compile(r"^(\S+)\s+\(([^)]+)\)(?:\s+(\.\.\.))?\s*$")
_UNITTEST_NOISY_HEADER_RE = re.compile(r"^(\S+)\s+\(([^)]+)\)\s+\.\.\.\s+\S")
_UNITTEST_CONT_RE = re.compile(rf".*\s+\.\.\.\s+{_UNITTEST_STATUS_PAT}$")
_UNITTEST_BARE_STATUS_RE = re.compile(rf"^{_UNITTEST_STATUS_PAT}$")
_UNITTEST_SUBTEST_RE = re.compile(rf"^\s+(\S+)\s+\(([^)]+)\)\s+\([^)]*\)\s+\.\.\.\s+{_UNITTEST_STATUS_PAT}$")
_UNITTEST_SUMMARY_RE = re.compile(r"^Ran (\d+) tests? in ", re.M)
_CARGO_ROW_RE = re.compile(r"^test\s+(.+?)\s+\.\.\.\s+(ok|FAILED|ignored)(?:,\s*.*)?\s*$")
_CARGO_RUNNING_RE = re.compile(r"^Running\s+(?:unittests\s+)?(.+?)\s+\(")
_CARGO_DOCS_RE = re.compile(r"^Doc-tests\s+(.+)$")
_CARGO_DOC_LINE_RE = re.compile(r" \(line (\d+)\)(?=$| - )")
_MINITEST_ROW_RE = re.compile(r"^([A-Za-z0-9_:]+#[A-Za-z0-9_?!]+)\s*=\s*[\d.]+\s*s\s*=\s*([.FES])\s*$")
_MAKE_TEST_TARGET_RE = re.compile(r"^test[ \t]*:(?!=)", re.M)


@dataclass(frozen=True, slots=True)
class Framework:
    """Detected test runner and suite invocation for a repository."""

    name: str
    suite: str
    per_test: bool = True
    targeted: bool = True
    components: tuple[tuple[str, Framework], ...] = ()

    @staticmethod
    def component_command(rel: str, command: str) -> str:
        if rel == ".":
            return command
        # The test directory and its parent may contain local imports. Keep
        # the replay's own project path after them, never a sibling suite.
        return f'cd {shlex.quote("./" + rel)} && PYTHONPATH=".:..:$PYTHONPATH" {command}'


_PY_MANIFESTS: tuple[str, ...] = ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini")
_SKIP_SUBDIRS: frozenset[str] = frozenset(
    {".git", ".autocode", ".venv", "venv", "node_modules", "build", "dist", "vendor", "target"}
)


def _nested_python_subproject(root: Path) -> Path | None:
    """Detect a single nested Python subproject (e.g. ``docutils/``) when repo root has no Python manifest or tests."""
    if not root.is_dir():
        return None
    if any((root / m).is_file() for m in _PY_MANIFESTS):
        return None
    if (root / "tests").is_dir() or (root / "test").is_dir():
        return None
    if any(root.glob("test_*.py")) or any(root.glob("*_test.py")):
        return None
    candidates: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.is_symlink() or child.name in _SKIP_SUBDIRS or child.name.startswith("."):
            continue
        has_manifest = any((child / m).is_file() for m in _PY_MANIFESTS)
        has_test_dir = (child / "tests").is_dir() or (child / "test").is_dir()
        if has_manifest and has_test_dir:
            candidates.append(child)
    return candidates[0] if len(candidates) == 1 else None


def _clean_env(extra: Mapping[str, str] | None = None, *, cwd: Path | str | None = None) -> dict[str, str]:
    env = scrub_env(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    if cwd is not None:
        root = Path(cwd).resolve()
        local_bin = root / "node_modules" / ".bin"
        if local_bin.is_dir():
            env["PATH"] = os.pathsep.join((str(local_bin), env.get("PATH") or os.defpath))
        if python := _venv_python(root):
            env["PATH"] = os.pathsep.join((str(Path(python).parent), env.get("PATH") or os.defpath))
        prefixes: list[str] = []
        src_dir = root / "src"
        if src_dir.is_dir() and not src_dir.is_symlink():
            prefixes.append(str(src_dir))
        nested_sub = _nested_python_subproject(root)
        if nested_sub is not None:
            nested_src = nested_sub / "src"
            if nested_src.is_dir() and not nested_src.is_symlink():
                prefixes.append(str(nested_src))
            else:
                prefixes.append(str(nested_sub))
        if str(src_dir) not in prefixes:
            prefixes.append(str(root))
        existing = [p for p in (env.get("PYTHONPATH") or "").split(os.pathsep) if p]
        merged: list[str] = []
        for entry in (*prefixes, *existing):
            if entry not in merged:
                merged.append(entry)
        env["PYTHONPATH"] = os.pathsep.join(merged)
    return env


def _venv_python(tree: Path) -> str | None:
    for rel in (".venv/bin/python", "venv/bin/python"):
        candidate = tree / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _python_executable(tree: Path) -> str:
    return _venv_python(tree) or sys.executable or shutil.which("python3") or "python3"


_PYTEST_STYLE_RE = re.compile(
    r"(?:^\s*(?:import\s+pytest\b|from\s+pytest\b|@pytest\.)|^(?:async\s+)?def\s+test_)",
    re.MULTILINE,
)


def _wants_pytest(base: Path) -> bool:
    """True when ``base`` configures or writes tests in pytest style (ini/conftest/pyproject/setup.cfg/test files)."""
    for rel in ("pytest.ini", "conftest.py", "tests/conftest.py", "test/conftest.py"):
        if (base / rel).is_file():
            return True
    pyproject = base / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        if "[tool.pytest" in text:
            return True
    for cfg in ("setup.cfg", "tox.ini"):
        cfg_path = base / cfg
        if cfg_path.is_file():
            text = cfg_path.read_text(encoding="utf-8", errors="replace")
            if "[tool:pytest]" in text or "[pytest]" in text:
                return True
    # Inspect up to 40 test files for `import pytest` / `@pytest.` / top-level `def test_*` functions.
    candidates: list[Path] = []
    for sub in ("tests", "test"):
        tdir = base / sub
        if tdir.is_dir():
            for p in sorted(tdir.rglob("*.py")):
                if p.name.startswith("test_") or p.name.endswith("_test.py"):
                    candidates.append(p)
                    if len(candidates) >= 40:
                        break
        if len(candidates) >= 40:
            break
    if len(candidates) < 40:
        for pat in ("test_*.py", "*_test.py"):
            for p in sorted(base.glob(pat)):
                if p.is_file() and p not in candidates:
                    candidates.append(p)
                    if len(candidates) >= 40:
                        break
    for test_file in candidates:
        try:
            src = test_file.read_text(encoding="utf-8", errors="replace")[:16_384]
        except OSError:
            continue
        if _PYTEST_STYLE_RE.search(src):
            return True
    return False


def _has_python_module(python_exe: str, module: str, cwd: Path) -> bool:
    try:
        res = subprocess.run(
            [python_exe, "-I", "-c", f"import {module}"],
            cwd=cwd,
            env=scrub_env(os.environ),
            capture_output=True,
            timeout=15,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _read_package_json(tree: Path) -> dict[str, Any] | None:
    pkg = tree / "package.json"
    if not pkg.is_file():
        return None
    try:
        parsed = json.loads(pkg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _has_files_matching(tree: Path, pattern: str) -> bool:
    for path in tree.rglob(pattern):
        parts = path.relative_to(tree).parts
        if any(part in (".git", "node_modules", ".venv", "venv", "target", "build", "vendor") for part in parts):
            continue
        if path.is_file():
            return True
    return False


def node_test_step(command: str) -> tuple[list[str], int] | None:
    """Locate one Node invocation in a plain command or an && chain."""
    steps = command.split(" && ")
    try:
        commands = [shlex.split(step) for step in steps]
    except ValueError:
        return None
    matches = [i for i, words in enumerate(commands) if words[:2] == ["node", "--test"]]
    return (steps, matches[0]) if len(matches) == 1 else None


def detect_framework(tree: Path | str, *, original: Path | None = None, static_only: bool = False) -> Framework | None:
    """Detect the primary test framework of ``tree`` across 10 languages."""
    root = Path(tree).resolve()

    # 1. Go
    if (root / "go.mod").is_file():
        return Framework(name="go", suite="go test ./...", per_test=True, targeted=True)

    # 2. Rust (Cargo)
    if (root / "Cargo.toml").is_file():
        return Framework(name="cargo", suite="cargo test", per_test=True, targeted=True)

    # 3. Java / Kotlin (Maven / Gradle)
    if (root / "pom.xml").is_file():
        return Framework(name="maven", suite="mvn -B -q test", per_test=False, targeted=False)
    if any((root / name).is_file() for name in ("build.gradle", "build.gradle.kts")):
        gradle_cmd = "./gradlew --no-daemon test" if (root / "gradlew").is_file() else "gradle --no-daemon test"
        return Framework(name="gradle", suite=gradle_cmd, per_test=False, targeted=False)

    # 4. PHP (PHPUnit)
    has_composer_phpunit = False
    composer_path = root / "composer.json"
    if composer_path.is_file():
        try:
            composer = json.loads(composer_path.read_text(encoding="utf-8", errors="replace"))
        except ValueError:
            composer = None
        if isinstance(composer, dict):
            for composer_sec in ("require-dev", "require"):
                deps_map = composer.get(composer_sec)
                if isinstance(deps_map, dict) and "phpunit/phpunit" in deps_map:
                    has_composer_phpunit = True
                    break
    if has_composer_phpunit or any(
        (root / name).is_file() for name in ("phpunit.xml", "phpunit.xml.dist", "phpunit.dist.xml")
    ):
        phpunit_exe = "./vendor/bin/phpunit" if (root / "vendor" / "bin" / "phpunit").is_file() else "phpunit"
        return Framework(name="phpunit", suite=phpunit_exe, per_test=False, targeted=False)

    # 5. JavaScript / TypeScript
    pkg = _read_package_json(root)
    if pkg is not None:
        raw_scripts = pkg.get("scripts")
        scripts: dict[str, Any] = raw_scripts if isinstance(raw_scripts, dict) else {}
        test_script = str(scripts.get("test") or "").strip()
        deps: dict[str, Any] = {}
        for section in ("devDependencies", "dependencies"):
            sec = pkg.get(section)
            if isinstance(sec, dict):
                deps.update(sec)

        declared = bool(test_script and "no test specified" not in test_script.lower())
        if declared:
            # Opaque scripts still run as declared. Only instrument commands
            # whose test runner and argument boundary are identifiable.
            lifecycle = "pretest" in scripts or "posttest" in scripts or (root / ".npmrc").is_file()
            try:
                steps = [shlex.split(step) for step in test_script.split(" && ")]
            except ValueError:
                steps = []
            node_step = node_test_step(test_script)
            if node_step:
                if not lifecycle:
                    return Framework("node", test_script)
                return Framework("node", "npm test --silent", per_test=False, targeted=False)
            for name in ("vitest", "jest", "mocha"):
                direct = len(steps) == 1 and steps[0][:1] == [name]
                if direct or name in deps:
                    installed = _read_package_json(root / "node_modules" / name)
                    version = str((installed or {}).get("version", ""))
                    supported = name != "vitest" or installed is None or version.startswith("4.")
                    if name == "vitest" and supported and not lifecycle and steps:
                        final = steps[-1]
                        if final[:2] == ["pnpm", "vitest"]:
                            final = final[1:]
                        if final[:2] == ["vitest", "run"] and all(
                            len(step) == 2 and step[0] == "pnpm" and step[1] in {"lint", "test:types"}
                            for step in steps[:-1]
                        ):
                            return Framework(name, shlex.join(final))
                    if direct and supported:
                        # Releases before Mocha 9.1 emit JSON only to stdout.
                        return Framework(name, "npm test --silent" if lifecycle else test_script)
                    return Framework(name, "npm test --silent", per_test=False, targeted=False)
            node_sources = [
                path
                for directory in (root / "test", root / "tests")
                if directory.is_dir()
                for path in directory.rglob("*.test.*")
                if path.is_file() and not path.is_symlink()
            ]
            for path in node_sources:
                with contextlib.suppress(OSError):
                    with path.open(encoding="utf-8", errors="replace") as source:
                        if re.search(r"""['"](?:node:test|node:test/reporters)['"]""", source.read(16384)):
                            return Framework("node", "npm test --silent", per_test=False, targeted=False)
            return Framework("npm", "npm test --silent", per_test=False, targeted=False)
        if _has_files_matching(root, "*.test.js") or _has_files_matching(root, "*.test.mjs"):
            return Framework(name="node", suite="node --test", per_test=True, targeted=True)
        for name in ("vitest", "jest", "mocha"):
            if name in deps:
                exe = f"./node_modules/.bin/{name}"
                if not (root / exe).is_file():
                    exe = f"npx --no-install {name}"
                installed = _read_package_json(root / "node_modules" / name)
                supported = name != "vitest" or installed is None or str(installed.get("version", "")).startswith("4.")
                return Framework(name, exe + (" run" if name == "vitest" else ""), supported, supported)

    # An explicit Make suite takes precedence over tests in vendored examples
    # unless the root also declares a Python or Ruby project.
    makefile = root / "Makefile"
    if (
        makefile.is_file()
        and not any((root / name).is_file() for name in (*_PY_MANIFESTS, "Gemfile"))
        and _MAKE_TEST_TARGET_RE.search(makefile.read_text(encoding="utf-8", errors="replace"))
    ):
        return Framework(name="make", suite="make test", per_test=False, targeted=False)

    # 6. Ruby (RSpec / Minitest — with or without Gemfile)
    has_rb_specs = (root / "spec").is_dir() or _has_files_matching(root, "*_spec.rb")
    has_rb_minitest = _has_files_matching(root, "*_test.rb") or (
        (root / "test").is_dir() and any((root / "test").rglob("*_test.rb"))
    )
    if (root / "Gemfile").is_file() or has_rb_specs or has_rb_minitest:
        prefix = "bundle exec " if (root / "Gemfile").is_file() else ""
        if has_rb_specs:
            return Framework(name="rspec", suite=f"{prefix}rspec", per_test=True, targeted=True)
        if has_rb_minitest or ((root / "Gemfile").is_file() and (root / "test").is_dir()):
            return Framework(
                name="minitest",
                suite=f"{prefix}ruby -Ilib:test -e 'Dir.glob(\"test/**/*_test.rb\").each {{ |f| require File.expand_path(f) }}'",
                per_test=True,
                targeted=True,
            )

    # 7. Python (pytest / unittest — root or single nested subproject such as docutils/)
    nested_py = _nested_python_subproject(root)
    if nested_py is not None:
        if static_only:
            return None  # Never run a project interpreter during planning.
        py = _venv_python(nested_py) or _venv_python(root) or sys.executable or shutil.which("python3") or "python3"
        wants_pytest = _wants_pytest(nested_py)
        tdir = "tests" if (nested_py / "tests").is_dir() else "test"
        rel_tdir = f"{nested_py.name}/{tdir}"
        if wants_pytest and _has_python_module(py, "pytest", nested_py):
            return Framework(
                name="pytest",
                suite=f"{shlex.quote(py)} -m pytest {shlex.quote(rel_tdir)}",
                per_test=True,
                targeted=True,
            )
        return Framework(
            name="unittest",
            suite=f"{shlex.quote(py)} -m unittest discover -s {shlex.quote(rel_tdir)} -t {shlex.quote(rel_tdir)} -v",
            per_test=True,
            targeted=True,
        )

    py_tests = (
        _has_files_matching(root, "test_*.py") or _has_files_matching(root, "*_test.py") or (root / "tests").is_dir()
    )
    if py_tests or any((root / m).is_file() for m in _PY_MANIFESTS):
        if static_only:
            return None
        py = _python_executable(root)
        wants_pytest = _wants_pytest(root)
        if wants_pytest and _has_python_module(py, "pytest", root):
            return Framework(name="pytest", suite=f"{shlex.quote(py)} -m pytest", per_test=True, targeted=True)
        if py_tests:
            # unittest only descends through importable packages. Keep every
            # independent discovery root, including suites deleted by the edit.
            roots: set[str] = set()
            prefixed_tests = False
            for tree_root in (root, original):
                if tree_root is None:
                    continue
                for folder, dirs, files in os.walk(tree_root):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_SUBDIRS]
                    if not any(f.startswith("test") and f.endswith(".py") or f.endswith("_test.py") for f in files):
                        continue
                    prefixed_tests |= any(f.startswith("test") and f.endswith(".py") for f in files)
                    start = Path(folder)
                    while start != tree_root and (start / "__init__.py").is_file():
                        start = start.parent
                    roots.add(start.relative_to(tree_root).as_posix())
            pattern = "" if prefixed_tests else " -p '*_test.py'"
            unit = Framework(name="unittest", suite=f"{shlex.quote(py)} -m unittest discover -v{pattern}")
            if not roots or roots == {"."}:
                return unit
            components = []
            for rel in sorted(roots):
                directory = root / rel
                runner = unit
                if _wants_pytest(directory) and _has_python_module(py, "pytest", directory):
                    runner = Framework(name="pytest", suite=f"{shlex.quote(py)} -m pytest")
                components.append((rel, runner))
            suite = " && ".join(f"({Framework.component_command(rel, fw.suite)})" for rel, fw in components)
            return Framework(name=components[0][1].name, suite=suite, targeted=False, components=tuple(components))

    # 8. C / C++ (CMake / CTest)
    if (root / "CMakeLists.txt").is_file() and (root / "build").is_dir():
        return Framework(
            name="ctest", suite="ctest --test-dir build --output-on-failure", per_test=False, targeted=False
        )

    # 9. Perl (prove)
    if (root / "t").is_dir() and _has_files_matching(root / "t", "*.t"):
        return Framework(name="prove", suite="prove -lr t", per_test=False, targeted=False)

    # 10. Make
    makefile = root / "Makefile"
    if makefile.is_file() and _MAKE_TEST_TARGET_RE.search(makefile.read_text(encoding="utf-8", errors="replace")):
        return Framework(name="make", suite="make test", per_test=False, targeted=False)

    return None


def make_tree(
    workspace: Path | str,
    head: str,
    dest: Path | str,
    candidate_root: Path | str | None = None,
    changes: Mapping[str, str] | None = None,
    *,
    dependencies_from: str | Path | None = None,
) -> Path:
    """Materialize a clean detached Git worktree at ``head`` (zero ``.zip``) and link pre-installed dependencies."""
    ws = Path(workspace).resolve()
    dest_path = Path(dest).resolve()
    if dest_path.exists():
        remove_tree(ws, dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    added = subprocess.run(
        ["git", "worktree", "add", "--detach", "--force", str(dest_path), head],
        cwd=ws,
        capture_output=True,
        text=True,
        check=False,
    )
    if added.returncode != 0:
        # Fallback for non-worktree scratch environments: materialize via private index and init git metadata.
        scratch_parent = dest_path.parent / f".{dest_path.name}-scratch"
        baseline = materialize_effective_base(ws, head, scratch_parent)
        shutil.copytree(baseline.base_tree, dest_path, symlinks=True)
        shutil.rmtree(scratch_parent, ignore_errors=True)
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "autocode",
            "GIT_AUTHOR_EMAIL": "autocode@local",
            "GIT_COMMITTER_NAME": "autocode",
            "GIT_COMMITTER_EMAIL": "autocode@local",
        }
        subprocess.run(["git", "init", "-q"], cwd=dest_path, env=git_env, check=False, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=dest_path, env=git_env, check=False, capture_output=True)

    if candidate_root is not None and changes:
        cand = Path(candidate_root).resolve()

        def _safe_rel(base: Path, rel_str: str) -> Path:
            rel_p = PurePosixPath(rel_str)
            if rel_p.is_absolute() or not rel_p.parts or ".." in rel_p.parts:
                raise ValueError(f"unsafe relative change path outside tree: {rel_str!r}")
            cur = base
            for part in rel_p.parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(f"symlinked parent directory rejected in scratch tree: {cur}")
            out = cur / rel_p.parts[-1]
            if not out.is_relative_to(base):
                raise ValueError(f"change path escapes root {base}: {rel_str!r}")
            return out

        for rel, status in changes.items():
            target = _safe_rel(dest_path, rel)
            if status == "deleted":
                if target.exists() or target.is_symlink():
                    target.unlink()
            else:
                src = _safe_rel(cand, rel)
                if src.is_file() and not src.is_symlink():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, target)

    if dependencies_from is not None:
        dep_root = Path(dependencies_from).resolve()
        for name in ("node_modules", ".venv", "venv", "vendor", "target"):
            src_dep = dep_root / name
            dst_dep = dest_path / name
            if src_dep.is_dir() and not dst_dep.exists() and not dst_dep.is_symlink():
                os.symlink(src_dep, dst_dep)

        # Same-commit prepared checkouts can have generated Python modules
        # beside tracked package code. Never borrow them from a changed source.
        def git_output(*args: str) -> bytes:
            proc = subprocess.run(["git", *args], cwd=dep_root, capture_output=True, check=False)
            return proc.stdout if proc.returncode == 0 else b""

        if (dep_root / "pyproject.toml").is_file() and git_output("rev-parse", "HEAD").strip() == head.encode():
            tracked = subprocess.run(
                ["git", "diff", "--quiet", "HEAD", "--"], cwd=dep_root, capture_output=True, check=False
            )
            if tracked.returncode == 0:
                parents = {Path(os.fsdecode(p)).parent for p in git_output("ls-files", "-z").split(b"\0") if p}
                ignored = git_output("ls-files", "-z", "-oi", "--exclude-standard", "--directory")
                for path in ignored.split(b"\0"):
                    relative = Path(os.fsdecode(path))
                    source, target = dep_root / relative, dest_path / relative
                    if (
                        relative.suffix == ".py"
                        and relative.parent in parents
                        and not is_test_path(relative.as_posix())
                        and source.resolve() == source
                        and source.is_file()
                        and source.stat().st_size <= 1_000_000
                        and target.resolve() == target
                        and target.parent.is_dir()
                        and not target.exists()
                    ):
                        with target.open("xb") as output:
                            output.write(source.read_bytes())
    return dest_path


def remove_tree(workspace: Path | str, tree: Path | str) -> None:
    """Remove a materialized scratch worktree safely without leaving stale Git worktree entries."""
    ws = Path(workspace).resolve()
    tree_path = Path(tree).resolve()
    # Unlink symlinked dependency dirs before worktree removal so target dependencies are never touched.
    if tree_path.is_dir():
        for name in ("node_modules", ".venv", "venv", "vendor", "target"):
            dep = tree_path / name
            if dep.is_symlink():
                dep.unlink()
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(tree_path)],
        cwd=ws,
        capture_output=True,
        check=False,
    )
    _remove_scratch_tree(tree_path)
    subprocess.run(["git", "worktree", "prune"], cwd=ws, capture_output=True, check=False)


def run_command(
    command: str,
    cwd: Path | str,
    log_path: Path | str,
    *,
    timeout: int | float = 120,
    env: Mapping[str, str] | None = None,
    merge_stderr: bool = False,
) -> dict[str, Any]:
    """Run a shell command in ``cwd``, writing combined output to ``log_path`` and returning a receipt."""
    log = Path(log_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    timed_out = False
    error_msg: str | None = None
    exit_code: int | None = None
    output = ""

    def _kill_process_group(pid: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return
            except OSError:
                break
            time.sleep(0.02)
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(pid, signal.SIGKILL)

    import threading

    proc: subprocess.Popen[bytes] | None = None
    prev_sigterm = None
    installed_sigterm = False
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(cwd),
            env=_clean_env(env, cwd=cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            start_new_session=True,
        )
        if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
            active_pid = proc.pid

            def _on_sigterm(_signum: int, _frame: Any) -> None:
                _kill_process_group(active_pid)
                raise SystemExit(143)

            prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
            installed_sigterm = True
        try:
            raw_out, raw_err = proc.communicate(timeout=timeout)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_group(proc.pid)
            try:
                raw_out, raw_err = proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        with contextlib.suppress(OSError):
                            stream.close()
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
                raw_out, raw_err = b"", b""
        output = raw_out.decode("utf-8", "replace") + (raw_err or b"").decode("utf-8", "replace")
    except OSError as exc:
        error_msg = str(exc)
    finally:
        if installed_sigterm and prev_sigterm is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGTERM, prev_sigterm)
        if proc is not None and proc.poll() is None:
            _kill_process_group(proc.pid)
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=1.0)

    duration = round(time.monotonic() - started, 3)
    log.write_text(output, encoding="utf-8")
    return {
        "command": command,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "error": error_msg,
        "duration_seconds": duration,
        "output": str(log),
        "tail": output[-2000:],
        "results": None,
    }


def missing_imports(receipt: Mapping[str, Any]) -> set[str]:
    """Consider only collection failures, never output printed by a passing test."""
    results = receipt.get("results") or {}
    if not results.get("collection_errors"):
        return set()
    diagnostics = "\n".join((results.get("collection_diagnostics") or {}).values())
    return set(re.findall(r"ModuleNotFoundError: No module named ['\"]([\w.]+)['\"]", diagnostics))


def build_missing_modules(
    workspace: Path, commit: str, tree: Path, paired: Path, missing: set[str], evidence: Path, timeout: float
) -> set[str]:
    """Build this replay's wheel without installing anything or running build hooks on the tested tree."""
    project = _nested_python_subproject(tree) or tree
    manifest = project / "pyproject.toml"
    if not manifest.is_file() or manifest.is_symlink():
        return set()
    try:
        backend = tomllib.loads(manifest.read_text(encoding="utf-8")).get("build-system")
    except (ValueError, OSError):
        return set()
    if not isinstance(backend, dict) or not backend.get("build-backend"):
        return set()
    targets: dict[str, tuple[Path, Path]] = {}
    for name in missing:
        parts = name.split(".")
        if len(parts) < 2 or not all(p.isidentifier() for p in parts):
            continue
        for root in (project / "src", project):
            path = root.joinpath(*parts).with_suffix(".py")
            other = paired / path.relative_to(tree)
            if all(p.parent.is_dir() and p.resolve() == p and not p.exists() for p in (path, other)):
                targets[name] = path, other
                break
    if not targets:
        return set()
    with tempfile.TemporaryDirectory(prefix="autocode-wheel-") as tmp:
        scratch = Path(tmp).resolve()
        source = scratch / "source"
        # Give VCS-aware build backends an independent index and the pinned commit, including on shallow repos.
        clone = shlex.join(["git", "clone", "--no-checkout", "--no-local", "--", str(workspace), "source"])
        reset = shlex.join(["git", "-C", "source", "reset", "--quiet", "--mixed", commit])
        cloned = run_command(f"{clone} && {reset}", scratch, evidence / f"{tree.name}-clone.log", timeout=timeout)
        if cloned["exit_code"] != 0:
            return set()
        shutil.copytree(
            tree,
            source,
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__"),
        )
        cmd = shlex.join(
            [_python_executable(tree), "-I", "-m", "build", "--no-isolation", "--wheel", "--outdir", str(scratch)]
        )
        receipt = run_command(
            cmd, source / project.relative_to(tree), evidence / f"{tree.name}-build.log", timeout=timeout
        )
        if receipt["exit_code"] != 0:
            return set()
        restored: set[str] = set()
        for name, paths in targets.items():
            generated = source / paths[0].relative_to(tree)
            if generated.is_file() and generated.resolve() == generated:
                data = generated.read_bytes()
                for path in paths:
                    with path.open("xb") as output:
                        output.write(data)
                restored.add(name)
        return restored


_EXPORT_PROBE = """
import importlib, json, sys
from pathlib import Path
root, name, path = sys.argv[1:]
sys.path.insert(0, root)
module = importlib.import_module(name)
if Path(module.__file__).resolve() != Path(path):
    raise ImportError("module resolved outside the replay")
names = {}
exec("from " + name + " import *", names)
print("AUTOCODE_EXPORTS=" + json.dumps(sorted(set(names) - {"__builtins__"})))
"""


def star_exports(tree: Path, rel: str, log: Path, timeout: float) -> set[str] | None:
    """Observe actual bindings in a fresh interpreter, including implicit submodule exports."""
    path = tree / rel
    root = path.parent
    parts = [] if path.name == "__init__.py" else [path.stem]
    while root != tree and (root / "__init__.py").is_file():
        parts.insert(0, root.name)
        root = root.parent
    if not parts or not all(p.isidentifier() for p in parts) or path.resolve() != path:
        return None
    cmd = shlex.join([_python_executable(tree), "-c", _EXPORT_PROBE, str(root), ".".join(parts), str(path)])
    result = run_command(cmd, tree, log, timeout=timeout)
    if result["exit_code"] != 0:
        return None
    try:
        payload = log.read_text(encoding="utf-8").rpartition("AUTOCODE_EXPORTS=")[2]
        names = json.loads(payload.splitlines()[0])
        if isinstance(names, list) and all(isinstance(n, str) for n in names):
            return set(names)
    except (ValueError, IndexError):
        pass
    return None


def _unittest_tid(method: str, cls_path: str) -> str:
    return cls_path if cls_path.endswith(f".{method}") else f"{cls_path}.{method}"


def parse_unittest_output(output: str) -> dict[str, Any] | None:
    """Parse ``python -m unittest -v`` output including docstring multi-line rows, subTests, and loader errors."""
    passed: set[str] = set()
    failed: set[str] = set()
    skipped: set[str] = set()
    collection_errors: set[str] = set()

    def _record(method: str, cls_path: str, status: str) -> None:
        tid = _unittest_tid(method, cls_path)
        if cls_path.startswith("unittest.loader._FailedTest"):
            collection_errors.add(tid)
            return
        if status in ("ok", "expected failure"):
            if tid not in failed:
                passed.add(tid)
        elif status.startswith("skipped"):
            if tid not in failed:
                skipped.add(tid)
        else:
            passed.discard(tid)
            skipped.discard(tid)
            failed.add(tid)

    pending: tuple[str, str, bool] | None = None
    for raw_line in output.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith(("======", "------")):
            pending = None
            # Traceback sections follow the test-result header stream; stop before re-parsing tracebacks.
            if stripped.startswith("======"):
                break
            continue

        # 1. Indented subTest result row (e.g. `  test_sub (mod.Cls.test_sub) (i=2) ... FAIL`)
        sub_m = _UNITTEST_SUBTEST_RE.match(raw_line)
        if sub_m:
            _record(sub_m.group(1), sub_m.group(2), sub_m.group(3))
            continue

        # 2. Standard single-line unittest row (`test_foo (mod.Cls.test_foo) ... ok`)
        row_m = _UNITTEST_ROW_RE.match(stripped)
        if row_m:
            pending = None
            _record(row_m.group(1), row_m.group(2), row_m.group(3))
            continue

        # 3. Continuation status line for a docstring-annotated test (`Docstring text. ... ok`)
        #    OR bare status line (`ok` / `FAIL` / `ERROR`) after mid-line test stderr/warnings.
        if pending is not None:
            cont_m = _UNITTEST_CONT_RE.match(stripped)
            if cont_m:
                _record(pending[0], pending[1], cont_m.group(1))
                pending = None
                continue
            if pending[2]:
                bare_m = _UNITTEST_BARE_STATUS_RE.match(stripped)
                if bare_m:
                    _record(pending[0], pending[1], bare_m.group(1))
                    pending = None
                    continue

        # 4. Header-only line (`test_foo (mod.Cls.test_foo)` or `test_sub (mod.Cls.test_sub) ... `)
        hdr_m = _UNITTEST_HEADER_RE.match(stripped)
        if hdr_m:
            pending = (hdr_m.group(1), hdr_m.group(2), bool(hdr_m.group(3)))
            continue

        # 5. Header interrupted mid-line by test stdout/stderr warnings (`test_foo (mod.Cls.test_foo) ... WARNING: ...`)
        noisy_m = _UNITTEST_NOISY_HEADER_RE.match(stripped)
        if noisy_m:
            pending = (noisy_m.group(1), noisy_m.group(2), True)

    summary_m = _UNITTEST_SUMMARY_RE.search(output)
    ran_count = int(summary_m.group(1)) if summary_m else None
    collection_diagnostics: dict[str, str] = {err: "" for err in sorted(collection_errors)}
    if collection_errors:
        tb_sections = re.split(r"^={5,}\s*$", output, flags=re.M)
        for sec in tb_sections[1:]:
            lines = sec.strip().splitlines()
            if not lines:
                continue
            first = lines[0].strip()
            m_err = re.match(r"^(?:ERROR|FAIL):\s+(\S+)\s+\(([^)]+)\)", first)
            if m_err:
                tid_err = _unittest_tid(m_err.group(1).strip(), m_err.group(2).strip())
                if tid_err in collection_errors:
                    collection_diagnostics[tid_err] = "\n".join(lines[1:]).strip()
    all_seen = passed | failed | skipped | collection_errors
    total = len(passed | failed | skipped)
    if ran_count is None:
        complete = False
    else:
        complete = len(all_seen) >= ran_count
    if not (all_seen or summary_m):
        return None
    return {
        "passed": sorted(passed),
        "failed": sorted(failed),
        "skipped": sorted(skipped),
        "collection_errors": sorted(collection_errors),
        "collection_diagnostics": collection_diagnostics,
        "complete": complete,
        "total": total,
    }


def parse_junit_xml(xml_path: Path) -> dict[str, Any] | None:
    if not xml_path.is_file():
        return None
    try:
        root = ET.fromstring(xml_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ET.ParseError):
        return None
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    collection_errors: list[str] = []
    collection_diagnostics: dict[str, str] = {}
    failure_messages: dict[str, str] = {}
    for tc in root.iter("testcase"):
        cls = (tc.get("classname") or "").strip()
        name = (tc.get("name") or "").strip()
        tid = f"{cls}::{name}" if cls and name else (name or cls)
        if not tid:
            continue
        if tc.find("skipped") is not None:
            skipped.append(tid)
        elif (failure := tc.find("failure")) is not None:
            failed.append(tid)
            message = (failure.get("message") or "").strip()
            # Pytest appends object reprs (addresses, elapsed times) after the actual assertion.
            if message.startswith("assert "):
                message = message.partition("\n +  where ")[0]
            if message:
                failure_messages[tid] = message
        elif (err_el := tc.find("error")) is not None:
            if not cls or not name or name == "collection":
                collection_errors.append(tid)
                msg = (err_el.get("message") or "").strip()
                body = (err_el.text or "").strip()
                diag = "\n".join(part for part in (msg, body) if part)
                prev = collection_diagnostics.get(tid, "")
                collection_diagnostics[tid] = f"{prev}\n{diag}".strip() if (prev and diag) else (diag or prev)
            else:
                failed.append(tid)
        else:
            passed.append(tid)
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "collection_errors": sorted(set(collection_errors)),
        "collection_diagnostics": collection_diagnostics,
        "complete": not collection_errors,
        "failure_messages": failure_messages,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def _go_event_package(ev: Mapping[str, Any]) -> str:
    """Extract normalized Go package import path from Package, FailedBuild, or Go 1.25 ImportPath."""
    for key in ("Package", "FailedBuild", "ImportPath"):
        raw = ev.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip().split(" [", 1)[0].strip()
    return "."


def parse_go_json(output: str) -> dict[str, Any] | None:
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    build_errors: list[str] = []
    pkg_failed: set[str] = set()
    pkg_build_output: dict[str, list[str]] = {}
    saw_event = False
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        saw_event = True
        action = ev.get("Action")
        pkg = _go_event_package(ev)
        test = ev.get("Test")
        if action in ("build-output", "output") and not test:
            out_txt = str(ev.get("Output") or "")
            if out_txt:
                pkg_build_output.setdefault(pkg, []).append(out_txt)
            continue
        if action in ("build-fail", "fail") and not test:
            raw_fb = ev.get("FailedBuild")
            failed_build = bool(raw_fb)
            if action == "build-fail" or failed_build or "build failed" in str(ev.get("Output") or "").lower():
                build_errors.append(f"{pkg}::[build failed]")
                if isinstance(raw_fb, str) and raw_fb.strip():
                    fb_pkg = raw_fb.strip().split(" [", 1)[0].strip()
                    if fb_pkg and fb_pkg != pkg and fb_pkg in pkg_build_output:
                        pkg_build_output.setdefault(pkg, []).extend(pkg_build_output[fb_pkg])
            else:
                pkg_failed.add(pkg)
            continue
        if not isinstance(test, str) or not test:
            continue
        tid = f"{pkg}::{test}"
        if action == "pass":
            passed.append(tid)
        elif action == "fail":
            failed.append(tid)
        elif action == "skip":
            skipped.append(tid)
    if not saw_event:
        return None
    failed_set = set(failed)
    build_error_pkgs = {err.split("::", 1)[0] for err in build_errors}
    for pkg in sorted(pkg_failed):
        if pkg in build_error_pkgs:
            continue
        if not any(tid.startswith(f"{pkg}::") for tid in failed_set):
            failed.append(f"{pkg}::[package failed]")
    unique_build_errors = sorted(set(build_errors))
    collection_diagnostics: dict[str, str] = {}
    for err_key in unique_build_errors:
        err_pkg = err_key.split("::", 1)[0]
        joined = "".join(pkg_build_output.get(err_pkg, ())).strip()
        collection_diagnostics[err_key] = joined
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "collection_errors": unique_build_errors,
        "collection_diagnostics": collection_diagnostics,
        "complete": not unique_build_errors,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def parse_node_reporter_output(report_path: Path) -> dict[str, Any] | None:
    if not report_path.is_file():
        return None
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    ancestors: dict[str, list[str]] = {}
    files_with_tests: set[str] = set()
    wrapper_failures: list[tuple[str, str | None, str]] = []
    saw_header = False
    saw_end = False
    for line in report_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("protocol") == "autocode-node-tests":
            saw_header = True
            continue
        if row.get("type") == "end":
            saw_end = True
            continue
        file_rel = str(row.get("file") or "")
        name = str(row.get("name") or "")
        depth = row.get("nesting", 0)
        if row.get("type") in ("start", "pass", "fail"):
            stack = ancestors.setdefault(file_rel, [])
            if not isinstance(depth, int) or not 0 <= depth <= len(stack):
                return None
            stack[depth:] = [name]
            name = " > ".join(stack)
        if row.get("type") not in ("pass", "fail"):
            continue
        if row.get("file_wrapper"):
            if row.get("type") == "fail":
                wrapper_file = str(row.get("file") or row.get("name") or "")
                raw_ftype = row.get("failure_type")
                ftype = str(raw_ftype) if raw_ftype is not None else None
                err_msg = str(row.get("error_message") or "").strip()
                if wrapper_file:
                    wrapper_failures.append((wrapper_file, ftype, err_msg))
            continue
        if row.get("test_type") not in (None, "test"):
            continue
        if not name:
            continue
        if file_rel:
            files_with_tests.add(file_rel)
        tid = f"{file_rel}::{name}" if file_rel else name
        if row.get("skip") or row.get("todo"):
            skipped.append(tid)
        elif row.get("type") == "pass":
            passed.append(tid)
        else:
            failed.append(tid)
    if not saw_header:
        return None
    node_diags: dict[str, str] = {}
    for f, ftype, err_msg in wrapper_failures:
        if ftype != "subtestsFailed" and (
            f not in files_with_tests or ftype in ("testCodeFailure", "uncaughtException")
        ):
            err_key = f"{f}::[load error]"
            prev = node_diags.get(err_key, "")
            node_diags[err_key] = f"{prev}\n{err_msg}".strip() if (prev and err_msg) else (err_msg or prev)
    collection_errors = sorted(node_diags)
    return {
        "passed": sorted(passed),
        "failed": sorted(failed),
        "skipped": sorted(skipped),
        "collection_errors": collection_errors,
        "collection_diagnostics": node_diags,
        "complete": saw_end and not collection_errors,
        "total": len(passed) + len(failed) + len(skipped),
    }


def parse_vitest_reporter_output(report_path: Path, tree: Path) -> dict[str, Any] | None:
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("protocol") != "autocode-vitest-tests":
        return None
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    vitest_diags: dict[str, str] = {}
    root = tree.resolve()
    for file_row in data.get("files") or ():
        if not isinstance(file_row, dict):
            continue
        raw_file = str(file_row.get("file") or "")
        try:
            rel = Path(raw_file).resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            rel = raw_file
        if file_row.get("collection_error"):
            err_key = f"{rel}::[collection error]"
            errors.append(err_key)
            err_msg = str(file_row.get("collection_error_message") or "").strip()
            prev = vitest_diags.get(err_key, "")
            vitest_diags[err_key] = f"{prev}\n{err_msg}".strip() if (prev and err_msg) else (err_msg or prev)
        for test in file_row.get("tests") or ():
            if not isinstance(test, dict):
                continue
            name = str(test.get("name") or "").strip()
            state = str(test.get("state") or "")
            if not name:
                continue
            tid = f"{rel}::{name}" if rel else name
            if state == "passed":
                passed.append(tid)
            elif state == "skipped":
                skipped.append(tid)
            else:
                failed.append(tid)
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "collection_errors": sorted(set(errors)),
        "collection_diagnostics": vitest_diags,
        "complete": bool(data.get("complete")) and not errors,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def parse_jest_json(report_path: Path, tree: Path) -> dict[str, Any] | None:
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("testResults"), list):
        return None
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    collection_errors: list[str] = []
    jest_diags: dict[str, str] = {}
    root = tree.resolve()
    for suite in data["testResults"]:
        if not isinstance(suite, dict):
            continue
        raw_file = str(suite.get("name") or "")
        try:
            rel = Path(raw_file).resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            rel = raw_file
        assertions = suite.get("assertionResults") or ()
        if str(suite.get("status") or "") == "failed" and not assertions:
            err_key = f"{rel or 'suite'}::[load error]"
            collection_errors.append(err_key)
            err_msg = str(suite.get("message") or "").strip()
            prev = jest_diags.get(err_key, "")
            jest_diags[err_key] = f"{prev}\n{err_msg}".strip() if (prev and err_msg) else (err_msg or prev)
        for assertion in assertions:
            if not isinstance(assertion, dict):
                continue
            title = str(assertion.get("fullName") or assertion.get("title") or "").strip()
            status = str(assertion.get("status") or "")
            tid = f"{rel}::{title}" if rel else title
            if status == "passed":
                passed.append(tid)
            elif status in ("pending", "skipped", "todo"):
                skipped.append(tid)
            else:
                failed.append(tid)
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "collection_errors": sorted(set(collection_errors)),
        "collection_diagnostics": jest_diags,
        "complete": not collection_errors,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def parse_mocha_json(output: str, tree: Path | None = None) -> dict[str, Any] | None:
    start = output.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(output[start:])
    except ValueError:
        return None
    if not isinstance(data, dict) or "stats" not in data:
        return None
    resolved_tree = tree.resolve() if tree is not None else None

    def _mocha_tid(entry: Mapping[str, Any]) -> str:
        title = str(entry.get("fullTitle") or entry.get("title") or "").strip()
        if not title:
            return ""
        raw_file = str(entry.get("file") or "").strip()
        if not raw_file:
            return title
        rel_file = raw_file.replace("\\", "/")
        if resolved_tree is not None:
            try:
                rel_file = Path(raw_file).resolve().relative_to(resolved_tree).as_posix()
            except (OSError, ValueError):
                rel_file = rel_file.removeprefix("./")
        else:
            rel_file = rel_file.removeprefix("./")
        return f"{rel_file}::{title}" if rel_file else title

    passed = [_mocha_tid(t) for t in data.get("passes") or () if isinstance(t, dict)]
    failed = [_mocha_tid(t) for t in data.get("failures") or () if isinstance(t, dict)]
    skipped = [_mocha_tid(t) for t in data.get("pending") or () if isinstance(t, dict)]
    return {
        "passed": sorted(set(p for p in passed if p)),
        "failed": sorted(set(f for f in failed if f)),
        "skipped": sorted(set(s for s in skipped if s)),
        "collection_errors": [],
        "complete": True,
        "total": len(set(p for p in passed if p))
        + len(set(f for f in failed if f))
        + len(set(s for s in skipped if s)),
    }


def _normalize_cargo_doc_tests(tests: list[tuple[str, str]]) -> list[tuple[str, str]]:
    grouped: dict[str, list[tuple[int | None, int, str]]] = {}
    for index, (raw, status) in enumerate(tests):
        matches = list(_CARGO_DOC_LINE_RE.finditer(raw))
        if matches:
            match = matches[-1]
            line: int | None = int(match.group(1))
            base = raw[: match.start()] + raw[match.end() :]
        else:
            line = None
            base = raw
        grouped.setdefault(base, []).append((line, index, status))
    normalized: list[tuple[str, str]] = []
    for base, items in grouped.items():
        items.sort(key=lambda item: (item[0] is None, item[0] or 0, item[1]))
        for ordinal, (_, _, status) in enumerate(items, 1):
            normalized.append((base if ordinal == 1 else f"{base} #{ordinal}", status))
    return normalized


def parse_cargo_output(output: str) -> dict[str, Any] | None:
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    current_target = ""
    cargo_targets: dict[str, str] = {}
    build_errors: list[str] = []
    doc_tests: list[tuple[str, str]] = []
    if "error[E" in output or "could not compile `" in output:
        build_errors.append("cargo::[build failed]")

    def flush_docs() -> None:
        if not doc_tests:
            return
        for normalized, status in _normalize_cargo_doc_tests(doc_tests):
            tid = f"{current_target}::{normalized}"
            if status == "ok":
                passed.append(tid)
            elif status == "FAILED":
                failed.append(tid)
            else:
                skipped.append(tid)
        doc_tests.clear()

    for line in output.splitlines():
        run_m = _CARGO_RUNNING_RE.match(line.strip())
        if run_m:
            flush_docs()
            current_target = run_m.group(1).strip()
            # Cargo prints the compiled target after the source path. A custom
            # test target can have a different name from the source file.
            binary = line.strip()[run_m.end() :]
            target = re.search(r"(?:^|[/\\])([\w-]+)-[0-9a-f]{16}(?:\.exe)?\)$", binary)
            label = target.group(1) if target else ""
            if cargo_targets.setdefault(current_target, label) != label:
                # Reused sources have no unique target-qualified alias.
                cargo_targets[current_target] = ""
            continue
        if _CARGO_DOCS_RE.match(line.strip()):
            flush_docs()
            current_target = line.strip()
            continue
        m = _CARGO_ROW_RE.match(line.strip())
        if not m:
            continue
        raw_name, status = m.group(1).strip(), m.group(2)
        if current_target.startswith("Doc-tests "):
            doc_tests.append((raw_name, status))
            continue
        name = raw_name.removesuffix(" - should panic")
        # trybuild reports Rust file paths inside the enclosing libtest case.
        # These subprocess rows cannot be selected by the outer harness.
        if "/" in name and " - " not in name:
            continue
        tid = f"{current_target}::{name}" if current_target else name
        if status == "ok":
            passed.append(tid)
        elif status == "FAILED":
            failed.append(tid)
        else:
            skipped.append(tid)
    flush_docs()
    if not (passed or failed or skipped or build_errors):
        return None
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "cargo_targets": cargo_targets,
        "collection_errors": build_errors,
        "collection_diagnostics": {err: output[-4000:].strip() for err in build_errors},
        "complete": not build_errors,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def parse_rspec_json(report_path: Path) -> dict[str, Any] | None:
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("examples"), list):
        return None
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for ex in data["examples"]:
        if not isinstance(ex, dict):
            continue
        file_path = str(ex.get("file_path") or "").removeprefix("./")
        desc = str(ex.get("full_description") or ex.get("description") or "").strip()
        tid = f"{file_path}::{desc}" if file_path else desc
        status = str(ex.get("status") or "")
        if status == "passed":
            passed.append(tid)
        elif status == "pending":
            skipped.append(tid)
        else:
            failed.append(tid)
    summary = data.get("summary")
    outside_errors = 0
    if isinstance(summary, dict):
        raw_outside = summary.get("errors_outside_of_examples_count")
        if isinstance(raw_outside, int) and not isinstance(raw_outside, bool):
            outside_errors = raw_outside
    collection_errors = [f"rspec::[errors outside examples: {outside_errors}]"] if outside_errors > 0 else []
    rspec_messages = "\n".join(str(m) for m in (data.get("messages") or ()) if m is not None).strip()
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "collection_errors": collection_errors,
        "collection_diagnostics": {err: rspec_messages for err in collection_errors},
        "complete": not collection_errors,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def parse_minitest_output(output: str) -> dict[str, Any] | None:
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for line in output.splitlines():
        m = _MINITEST_ROW_RE.match(line.strip())
        if not m:
            continue
        tid, code = m.group(1), m.group(2)
        if code == ".":
            passed.append(tid)
        elif code == "S":
            skipped.append(tid)
        else:
            failed.append(tid)
    if not (passed or failed or skipped):
        return None
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "collection_errors": [],
        "complete": True,
        "total": len(set(passed)) + len(set(failed)) + len(set(skipped)),
    }


def _insert_node_test_flags(command: str, flags: Sequence[str]) -> str:
    """Insert ``node --test`` options immediately after ``--test`` (before positional test file globs)."""
    flag_str = " ".join(flags)
    if found := node_test_step(command):
        steps, index = found
        steps[index] = steps[index].replace(" --test", f" --test {flag_str}", 1)
        return " && ".join(steps)
    return f"{command} {flag_str}"


def run_suite(
    framework: Framework,
    command: str,
    tree: Path | str,
    evidence_dir: Path | str,
    label: str,
    *,
    timeout: int | float = 120,
) -> dict[str, Any]:
    """Execute ``command`` with framework-specific structured test reporting and return a receipt."""
    root = Path(tree).resolve()
    ev_dir = Path(evidence_dir).resolve()
    ev_dir.mkdir(parents=True, exist_ok=True)
    log_path = ev_dir / f"{label}.log"

    if framework.components and command == framework.suite:
        # Run in separate interpreters so sibling modules cannot shadow one
        # another. Share the deadline and preserve each runner's diagnostics.
        started = time.monotonic()
        groups = ("passed", "failed", "skipped", "collection_errors")
        merged: dict[str, Any] = {group: [] for group in groups}
        merged.update(complete=True, collection_diagnostics={})
        exit_code = 0
        output = []
        for index, (rel, runner) in enumerate(framework.components):
            directory = root / rel
            if directory.resolve() != directory:
                return {"command": command, "exit_code": None, "error": f"symlink in test directory: {rel}"}
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                return {"command": command, "timed_out": True, "exit_code": None}
            child = framework.component_command(rel, runner.suite)
            part = run_suite(runner, child, root, ev_dir, f"{label}-{index}", timeout=remaining)
            if part.get("timed_out") or part.get("error"):
                return part
            output.append(f"[{rel}]\n" + Path(part["output"]).read_text(encoding="utf-8"))
            exit_code = exit_code or part["exit_code"]
            part_results = part.get("results") or {}
            merged["complete"] &= bool(part_results.get("complete"))
            prefix = "" if rel == "." else rel.replace("/", ".") + "."
            for group in groups:
                for tid in part_results.get(group, ()):
                    loader = "unittest.loader._FailedTest."
                    name = loader + prefix + tid[len(loader) :] if tid.startswith(loader) else prefix + tid
                    merged[group].append(name)
                    if group == "collection_errors":
                        merged["collection_diagnostics"][name] = part_results["collection_diagnostics"].get(tid, "")
        merged["total"] = sum(len(merged[k]) for k in ("passed", "failed", "skipped"))
        combined = "\n".join(output)
        log_path.write_text(combined, encoding="utf-8")
        return {
            "command": command,
            "exit_code": exit_code,
            "timed_out": False,
            "error": None,
            "duration_seconds": round(time.monotonic() - started, 3),
            "output": str(log_path),
            "tail": combined[-2000:],
            "results": merged,
        }

    exec_cmd = command
    sidecar: Path | None = None
    npm_separator = " --" if command.startswith("npm test --silent") and " -- " not in command else ""

    reporter_env = None
    if framework.name == "pytest":
        sidecar = ev_dir / f"{label}.junit.xml"
        if "--junitxml" not in command:
            exec_cmd = f"{command} -p autocode_subtests --junitxml={shlex.quote(str(sidecar))}"
            reporter_env = {
                "PYTHONPATH": os.pathsep.join(
                    filter(None, (scrub_env(os.environ).get("PYTHONPATH"), str(REPORTERS_DIR)))
                )
            }
    elif framework.name == "go":
        if " -json" not in f" {command}":
            exec_cmd = command.replace("go test", "go test -json", 1)
    elif framework.name == "node" and framework.per_test and NODE_REPORTER.is_file():
        sidecar = ev_dir / f"{label}.node.jsonl"
        exec_cmd = _insert_node_test_flags(
            command,
            (
                f"--test-reporter={shlex.quote(str(NODE_REPORTER))}",
                f"--test-reporter-destination={shlex.quote(str(sidecar))}",
            ),
        )
    elif framework.name == "vitest" and framework.per_test and VITEST_REPORTER.is_file():
        sidecar = ev_dir / f"{label}.vitest.json"
        exec_cmd = (
            f"{command}{npm_separator} --reporter={shlex.quote(str(VITEST_REPORTER))} "
            f"--outputFile={shlex.quote(str(sidecar))}"
        )
    elif framework.name == "jest" and framework.per_test:
        sidecar = ev_dir / f"{label}.jest.json"
        exec_cmd = f"{command}{npm_separator} --json --outputFile={shlex.quote(str(sidecar))}"
    elif framework.name == "mocha" and framework.per_test:
        sidecar = ev_dir / f"{label}.mocha.json"
        location = shlex.quote("output=" + str(sidecar))
        exec_cmd = f"{command}{npm_separator} --reporter json --reporter-option {location}"
    elif framework.name == "rspec":
        sidecar = ev_dir / f"{label}.rspec.json"
        exec_cmd = f"{command} --format json --out {shlex.quote(str(sidecar))}"

    # Always remove stale log/sidecar files before executing so a startup crash can never read an earlier run's output.
    log_path.unlink(missing_ok=True)
    if sidecar is not None:
        sidecar.unlink(missing_ok=True)

    # Cargo writes target headings to stderr and their test results to stdout.
    receipt = run_command(
        exec_cmd, root, log_path, timeout=timeout, env=reporter_env, merge_stderr=framework.name == "cargo"
    )
    raw_output = log_path.read_text(encoding="utf-8", errors="replace")

    results: dict[str, Any] | None = None
    if framework.name == "unittest":
        results = parse_unittest_output(raw_output)
    elif framework.name == "pytest" and sidecar is not None:
        results = parse_junit_xml(sidecar)
    elif framework.name == "go":
        results = parse_go_json(raw_output)
        if results is None and receipt["exit_code"] != 0:
            # A malformed module can fail before the first JSON event.
            results = {"complete": False}
    elif framework.name == "node" and sidecar is not None:
        results = parse_node_reporter_output(sidecar)
    elif framework.name == "vitest" and sidecar is not None:
        results = parse_vitest_reporter_output(sidecar, root)
    elif framework.name == "jest" and sidecar is not None:
        results = parse_jest_json(sidecar, root)
    elif framework.name == "mocha" and sidecar is not None:
        version = str((_read_package_json(root / "node_modules" / "mocha") or {}).get("version", ""))
        if sidecar.is_file():
            results = parse_mocha_json(sidecar.read_text(encoding="utf-8", errors="replace"), root)
        elif (match := re.match(r"^(\d+)\.(\d+)", version)) and tuple(map(int, match.groups())) < (9, 1):
            results = parse_mocha_json(raw_output, root)
    elif framework.name == "cargo":
        results = parse_cargo_output(raw_output)
    elif framework.name == "rspec" and sidecar is not None:
        results = parse_rspec_json(sidecar)
    elif framework.name == "minitest":
        results = parse_minitest_output(raw_output)

    receipt["results"] = results
    return receipt


def classify_suite_health(receipt: Mapping[str, Any], *, results_expected: bool = True) -> str:
    """Classify completed suite evidence matching legacy ``autocode_suite_health.suite_health``.

    Returns one of: ``passing``, ``failing_tests``, ``failing``, ``broken``, ``timeout``.
    """
    if receipt.get("timed_out"):
        return "timeout"
    exit_code = receipt.get("exit_code")
    if exit_code is None or receipt.get("error"):
        return "broken"
    if exit_code in (126, 127):
        return "broken"
    results = receipt.get("results")
    if results_expected and results is None:
        return "broken"
    if isinstance(results, Mapping):
        if not results.get("complete", False):
            return "broken"
        total = int(results.get("total") or 0)
        passed = results.get("passed") or ()
        if total == 0 or (results.get("complete") and not passed):
            return "broken"
    if exit_code == 0:
        return "passing"
    return "failing" if results is None else "failing_tests"


def baseline(
    workspace: Path | str,
    head: str,
    folder: Path | str,
    *,
    framework: Framework,
    suite_command: str,
    timeout: int | float = 120,
    dependencies_from: str | Path | None = None,
) -> dict[str, Any]:
    """Run ``suite_command`` on a clean scratch copy of ``head`` and classify base health."""
    out_dir = Path(folder).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    tree = make_tree(workspace, head, out_dir / "tree", dependencies_from=dependencies_from)
    try:
        receipt = run_suite(framework, suite_command, tree, out_dir, "base", timeout=timeout)
    finally:
        remove_tree(workspace, tree)

    health = classify_suite_health(receipt, results_expected=framework.per_test)
    return {"health": health, "receipt": receipt}
