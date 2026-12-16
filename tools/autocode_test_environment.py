"""Locate a project's test dependencies without depending on the controller.

A linked task worktree normally lacks ignored virtual environments. Its main
Git checkout is an explicit dependency source; unrelated parent directories are
never searched. Keep the venv path (not the resolved interpreter symlink), since
Python uses it to find that environment's site-packages.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_external_venv as external_venv
    from . import autocode_package_scope as package_scope
    from . import autocode_python_tests as python_tests
except ImportError:
    import autocode_external_venv as external_venv
    import autocode_package_scope as package_scope
    import autocode_python_tests as python_tests

dependency_roots = external_venv.dependency_roots
package_dirs = external_venv.package_dirs


def _virtualenv_from_roots(roots) -> str | None:
    for root in roots:
        for relative in (".venv/bin/python", "venv/bin/python"):
            candidate = Path(root) / relative
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def _search_roots(state: RunState | None, workspace) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    project = (state or {}).get("project_workspace")
    for seed in (workspace, project):
        if not seed or not Path(seed).is_dir():
            continue
        for root in dependency_roots(seed):
            key = root.resolve()
            if key not in seen:
                seen.add(key)
                roots.append(root)
    return roots


def virtualenv_python(project):
    """Prefer a task's own virtualenv, otherwise inherit its main checkout's."""
    return _virtualenv_from_roots(dependency_roots(project))


def python_for(project):
    return virtualenv_python(project) or shutil.which("python3") or sys.executable


def python_for_test_command(project, command):
    """Reuse an explicit interpreter from a literal pytest/unittest command.

    The existing parser accepts literal ``env NAME=value`` prefixes and a
    ``cd PACKAGE && `` package-scope prefix, not shell programs or computed
    paths. Bare interpreter names (including an env PATH override) retain
    normal project discovery. Normalize relative paths against the command's
    working directory without resolving virtualenv interpreter symlinks.
    """
    base = Path(project)
    inner = command
    if isinstance(command, str) and (entered := package_scope.entered(command)) is not None:
        package, inner = entered
        base = base / package
    invocation = python_tests.parse(python_tests.verbose_unittest(inner))
    if invocation is None:
        return None
    candidate = Path(invocation.python)
    if not candidate.is_absolute() and "/" not in invocation.python:
        return None
    candidate = Path(os.path.abspath(base / candidate))
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def recorded_python(settings, project):
    """The interpreter of the test suite a run recorded when it started, when that command names one.

    ``python_for`` reads the process's PATH, which belongs to the process, not the run: a run started from a
    terminal with the project's virtualenv on PATH and continued from an editor without it found the
    system python3 and ran its proofs with another Python and other plugins. The suite the run recorded
    (``settings.protected_tests.command``) names the interpreter it was found with, so every clean run of
    the same run reads that one answer.
    """
    if not isinstance(settings, dict):
        return None
    # An interpreter the run was given explicitly wins, as it does in the regression proof.
    explicit = (
        (settings.get("regression") or {}).get("python") if isinstance(settings.get("regression"), dict) else None
    )
    if isinstance(explicit, str) and explicit and os.path.isfile(explicit) and os.access(explicit, os.X_OK):
        return explicit
    protected = settings.get("protected_tests")
    command = protected.get("command") if isinstance(protected, dict) else None
    return python_for_test_command(project, command) if isinstance(command, str) and command else None


def run_python(state: RunState | None, workspace) -> str:
    """The interpreter a run's own checks use: the one it recorded with its suite, else ``python_for``.

    ``python_for`` takes whichever virtualenv is in the project now. A run whose suite was recorded with
    one Python and that later gained a ``.venv`` (a Builder's ``uv sync`` without network leaves an empty
    one) ran its regression proof with that venv's Python, which had no pytest: no test ran and the
    Resolver asked the person for a test environment (#4020). Every check of the run reads the one
    answer the run recorded (``recorded_python``, #3790), bound to ``workspace``'s own view when an
    inherited or recorded virtualenv links into another checkout's source (#4529).
    """
    state = state or {}
    project = state.get("project_workspace")
    base = workspace or project
    settings = state.get("settings")
    chosen = (
        (recorded_python(settings, base) if base else None)
        or (recorded_python(settings, project) if project and project != base else None)
        or _virtualenv_from_roots(_search_roots(state, base))
        or (python_for(base) if base else shutil.which("python3") or sys.executable)
    )
    if workspace and Path(workspace).is_dir():
        extra = (project,) if project else ()
        return external_venv.python_in_tree(chosen, workspace, workspace=workspace, extra_roots=extra) or chosen
    return chosen


def is_virtualenv_python(python_path: str | Path | None) -> bool:
    """True when ``python_path`` names an interpreter inside a Python virtualenv directory."""
    if not python_path:
        return False
    path = Path(python_path)
    parent = path.parent
    return parent.name in ("bin", "Scripts") and (
        parent.parent.name in (".venv", "venv") or (parent.parent / "pyvenv.cfg").is_file()
    )


def resolved_project_python(state: RunState | None, workspace) -> str | None:
    """The project's recorded or virtualenv Python interpreter (#4488, #4529), or None when none is configured."""
    if not workspace:
        return None
    state = state or {}
    project = state.get("project_workspace")
    roots = _search_roots(state, workspace)
    if not roots:
        return None
    settings = state.get("settings")
    chosen = (
        (recorded_python(settings, workspace) if Path(workspace).is_dir() else None)
        or (recorded_python(settings, project) if project and project != workspace else None)
        or _virtualenv_from_roots(roots)
    )
    if chosen and Path(workspace).is_dir():
        extra = (project,) if project else ()
        return external_venv.python_in_tree(chosen, workspace, workspace=workspace, extra_roots=extra)
    return chosen


def resolved_command_programs(state: RunState | None, workspace) -> dict[str, str]:
    """Map bare ``python``/``python3`` and relative/foreign ``.venv/bin/<prog>`` to resolved binaries.

    Built on ``resolved_project_python`` and ``dependency_roots`` so planning, admission and proofs read one answer.
    """
    python = resolved_project_python(state, workspace)
    if not python:
        return {}
    programs = {"python": python, "python3": python}
    if not is_virtualenv_python(python):
        return programs
    bin_dir = Path(python).parent
    venv_names = (bin_dir.parent.name,) if bin_dir.parent.name in (".venv", "venv") else (".venv", "venv")
    for venv_name in venv_names:
        programs[f"{venv_name}/bin/python"] = python
        programs[f"{venv_name}/bin/python3"] = python
    with contextlib.suppress(OSError):
        for entry in sorted(bin_dir.iterdir(), key=lambda p: p.name):
            if entry.name in ("python", "python3"):
                continue
            if entry.is_file() and os.access(entry, os.X_OK):
                for venv_name in venv_names:
                    programs.setdefault(f"{venv_name}/bin/{entry.name}", str(entry))
    ws_resolved = Path(workspace).resolve() if workspace and Path(workspace).exists() else None
    for root in _search_roots(state, workspace):
        foreign = ws_resolved is not None and root.resolve() != ws_resolved
        for venv_name in (".venv", "venv"):
            candidate_bin = root / venv_name / "bin"
            if not candidate_bin.is_dir():
                continue
            with contextlib.suppress(OSError):
                for entry in sorted(candidate_bin.iterdir(), key=lambda p: p.name):
                    if entry.is_file() and os.access(entry, os.X_OK):
                        key = f"{venv_name}/bin/{entry.name}"
                        if entry.name in ("python", "python3"):
                            programs.setdefault(key, python)
                            if foreign and str(entry) != python:
                                programs.setdefault(str(entry), python)
                        else:
                            programs.setdefault(key, str(entry))
                            mapped = programs.get(key)
                            if foreign and mapped and mapped != str(entry):
                                programs.setdefault(str(entry), mapped)
    return programs


def _owned_private_dir(path: Path) -> bool:
    """True when path is a real directory owned by the current POSIX user with mode 0700."""
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            return False
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            return False
        if (info.st_mode & 0o777) != 0o700:
            path.chmod(0o700)
        return True
    except OSError:
        return False


def ensure_python_shim(python_path: str, *, root: str | Path | None = None) -> str | None:
    """A private user-owned directory on PATH providing only a 'python' symlink to python_path."""
    if not python_path:
        return None
    target = str(python_path)
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    base = Path(root) if root is not None else Path(tempfile.gettempdir()) / f"autocode-python-shims-{uid}"
    try:
        if not _owned_private_dir(base):
            return None
        digest = hashlib.sha256(target.encode("utf-8")).hexdigest()[:16]
        shim_dir = base / digest
        if not _owned_private_dir(shim_dir):
            return None
        shim = shim_dir / "python"
        if not (
            shim.is_symlink()
            and (not hasattr(os, "getuid") or os.lstat(shim).st_uid == os.getuid())
            and os.readlink(shim) == target
        ):
            tmp = shim_dir / f".tmp_python_{os.getpid()}"
            with contextlib.suppress(OSError):
                tmp.unlink()
            tmp.symlink_to(target)
            tmp.replace(shim)
        if (
            shim.is_symlink()
            and (not hasattr(os, "getuid") or os.lstat(shim).st_uid == os.getuid())
            and os.readlink(shim) == target
        ):
            return str(shim_dir)
        return None
    except OSError:
        return None


def _inside(tree: Path, relative: str) -> Path | None:
    """``tree / relative`` resolved, when it is a directory inside ``tree``."""
    try:
        path = (tree / relative).resolve()
    except (OSError, RuntimeError):
        return None
    return path if path.is_dir() and path.is_relative_to(tree) else None


def scratch_import_roots(tree, *, root: str | Path | None = None) -> list[str]:
    """PYTHONPATH entries binding ``tree``'s mapped packages to ``tree``'s own source (#2988).

    An editable install of a checkout whose ``package-dir`` maps a package to a
    differently named directory (``{autocode_cli = "tools"}``) installs a finder
    that resolves that package name to the original checkout. Putting ``tree`` on
    PYTHONPATH does not help: it holds ``tools/``, not ``autocode_cli/``, so the
    import falls through to the finder and the scratch bytes are never run.

    The root directory a ``""`` key names is returned as a path entry. Each
    top-level package mapped elsewhere gets a symlink named after the package in
    a private shim directory outside ``tree`` (``tree`` is never written), and that
    directory is returned. Nested packages follow their parent's directory.
    Mappings outside ``tree`` or to a missing directory are left alone. Raises
    ValueError when a mapped package cannot be bound, rather than letting the
    tests import a different checkout.
    """
    tree = Path(tree).resolve()
    roots, links = [], {}
    for name, relative in sorted(package_dirs(tree).items()):
        directory = _inside(tree, relative)
        if directory is None:
            continue
        if not name:
            if directory != tree and directory != tree / "src":
                roots.append(str(directory))
            continue
        if "." in name or not name.isidentifier() or directory in (tree / name, tree / "src" / name):
            continue
        links[name] = str(directory)
    if not links:
        return roots
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    base = Path(root) if root is not None else Path(tempfile.gettempdir()) / f"autocode-package-shims-{uid}"
    identity = json.dumps([str(tree), links], sort_keys=True).encode("utf-8")
    shim_dir = base / hashlib.sha256(identity).hexdigest()[:16]

    def bound(link: Path, target: str) -> bool:
        return (
            link.is_symlink()
            and (not hasattr(os, "getuid") or os.lstat(link).st_uid == os.getuid())
            and os.readlink(link) == target
        )

    try:
        if not (_owned_private_dir(base) and _owned_private_dir(shim_dir)):
            raise OSError(f"{shim_dir} is not a private directory")
        for name, target in links.items():
            link = shim_dir / name
            if not bound(link, target):
                tmp = shim_dir / f".tmp_{name}_{os.getpid()}"
                with contextlib.suppress(OSError):
                    tmp.unlink()
                tmp.symlink_to(target, target_is_directory=True)
                tmp.replace(link)
            if not bound(link, target):
                raise OSError(f"{link} does not point to {target}")
    except OSError as error:
        raise ValueError(f"Cannot bind mapped packages {sorted(links)} to the scratch tree: {error}") from error
    return [*roots, str(shim_dir)]


def external_roots(paths, workspace) -> set[Path]:
    """The resolved ``paths`` a runtime identity hashes as dependencies.

    Paths inside ``workspace`` and its mapped-package shims are left out: they
    hold the workspace's own bytes, which the source identity already binds.
    Hashing a shim again would key the base suite's cache on candidate source.
    """
    workspace = Path(workspace).resolve()
    shims = {Path(p).resolve() for p in scratch_import_roots(workspace)}
    return {p for p in paths if not p.is_relative_to(workspace) and p not in shims}


def bytecode_cache_environment() -> dict[str, str]:
    """The bytecode-cache variables every check command is launched with, the same for every command.

    One private directory per user, at a fixed path: a test can read ``PYTHONPYCACHEPREFIX``, so a
    path that changed with each command made the base and the candidate, two runs of one baseline, or
    a proof and its mutation check run under environments a test could tell apart while their recorded
    identities matched (#4061, #4062). Python mirrors each source's absolute path under the prefix and
    checks a cached compile against its source's time and size, so commands in different trees never
    share a tree's compiles. Empty, and bytecode writing stays off, when that directory is not the
    user's own; ``execution_identity`` binds the same answer this returns.
    """
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    root = Path(tempfile.gettempdir()) / f"autocode-pycache-{uid}"
    if not _owned_private_dir(root):
        return {}
    return {"PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": str(root)}


def _mirrors(prefix: Path, directories) -> set[Path]:
    """Where Python's ``prefix`` cache keeps the compiles of sources under each of ``directories``."""
    found = set()
    for directory in directories:
        for path in {Path(os.path.abspath(directory)), Path(directory).resolve()}:
            relative = str(path).lstrip(os.sep)
            if relative:
                found.add(prefix / relative)
    return found


@contextlib.contextmanager
def own_bytecode_cache(environment, cwd):
    """Give a command's Python a bytecode cache outside the tree, and remove the tree's compiles when it ends.

    ``environment`` turns bytecode writing off so nothing lands in the tree; a suite whose tests start the
    project's own Python again (a CLI's end-to-end tests) then compiled every module in every child. Two test
    modules of AutoCode's took 940 s in a scratch copy and 354 s in the checkout, and the original-test gate's
    900-second limit stopped both halves (2026-11-21). The cache's path is ``bytecode_cache_environment``'s,
    the same for every command; what the command compiled from ``cwd`` and its ``PYTHONPATH`` roots is
    removed afterwards, so the next command (the next mutant, the next window) compiles that code again.
    """
    cache = bytecode_cache_environment()
    environment.update(cache)
    roots = [cwd, *(p for p in environment.get("PYTHONPATH", "").split(os.pathsep) if os.path.isabs(p))]
    try:
        yield environment
    finally:
        if cache:
            for mirror in _mirrors(Path(cache["PYTHONPYCACHEPREFIX"]), roots):
                shutil.rmtree(mirror, ignore_errors=True)
