"""Where proof execution copies live: outside the live workspace (#4057, phase 1).

A proof scratch tree built inside the workspace lets an ancestor-aware runner walk up
into the live candidate source: Go finds the candidate ``go.mod``, Node the candidate
``package.json``, Python the candidate project root or editable install. A purported
base observation then reads the candidate, so it is not an independent base failure.

Every run-owned proof copy is therefore mirrored to a sibling of the workspace,
``workspace.parent / "<workspace.name>.autocode-scratch" / <path relative to workspace>``.
A workspace AutoCode itself keeps in a store directory (a task worktree at
``project/.autocode/worktrees/<name>``, a private project at ``folder/.autocode/projects/<id>``)
mirrors outside ``project`` / ``folder`` too — to
``project.parent / "<project.name>.autocode-scratch" / ".autocode" / <kind> / <name>`` when
``project.parent`` is writable, falling back to ``<store>/<kind>.autocode-scratch/<name>``
under non-writable roots such as ``/Users`` or ``/home`` — so neither the workspace, the
store listing nor a parent checkout is an ancestor of any scratch copy (#4572).
No ancestor of the mirror is the workspace, so ancestor lookup cannot reach candidate
source. The mirror is deterministic from the run-owned path alone — the ``.autocode``
store location the registry binds every run to (``workspace/.autocode/runs/<run>``) — so
preparation, recovery and every proof gate re-derive the same location without a new
admission field or a question for the person. A path that is not under a ``.autocode``
store (for example a run directory already outside the workspace) is left where it is.

This is physical relocation only. Installed dependencies keep custody of the copy
(autocode_dependency_dirs.expose, #4152 phase 2); absolute paths a test names itself are
not denied here, which a kernel read boundary would do.
"""

import os
import shutil
import stat
from pathlib import Path

SUFFIX = ".autocode-scratch"
STORE = ".autocode"
_PROJECT_MARKERS = (
    ".git",
    "pyproject.toml",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    "setup.cfg",
    "tox.ini",
    "conftest.py",
    "go.mod",
    "go.work",
    "package.json",
    "Cargo.toml",
)


def enclosing_checkout(path) -> Path | None:
    """Outermost enclosing checkout or project directory above ``path`` whose parent is writable, or ``None``.

    Stops before any ``.autocode-scratch`` ancestor so scratch roots never re-mirror themselves.
    """
    current = Path(path).resolve()
    if any(part.endswith(SUFFIX) for part in current.parts):
        return None
    parents = set(current.parents)
    outer: Path | None = None
    for ancestor in current.parents:
        if not ancestor.name or STORE in ancestor.parts or not _writable_dir(ancestor.parent):
            continue
        if (ancestor / STORE) in parents:
            outer = ancestor
            continue
        for marker in _PROJECT_MARKERS:
            try:
                if (ancestor / marker).exists():
                    outer = ancestor
                    break
            except OSError:
                continue
    return outer


def workspace_of(path):
    """The workspace owning a run-owned path, read from its ``.autocode`` store component.

    The last ``.autocode`` component owns the path, so a workspace nested inside another
    store resolves to its own. Returns ``None`` when the path is not under a store.
    """
    parts = Path(path).parts
    for index in range(len(parts) - 1, 0, -1):
        if parts[index] == STORE:
            return Path(*parts[:index])
    return None


def _writable_dir(directory: Path) -> bool:
    """Whether ``directory``'s filesystem mode grants write and search to this user.

    Checked from ``stat`` rather than ``os.access(..., W_OK)`` so a read-only
    sandbox boundary derives the same mirror path as the runner that prepared it.
    """
    try:
        info = directory.stat()
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    if hasattr(os, "ST_RDONLY"):
        try:
            if os.statvfs(directory).f_flag & os.ST_RDONLY:
                return False
        except OSError:
            pass
    if not hasattr(os, "geteuid"):
        return os.access(directory, os.W_OK | os.X_OK)
    uid = os.geteuid()
    if uid == 0:
        return True
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid == uid:
        return (mode & 0o300) == 0o300
    if info.st_gid in {os.getegid(), *os.getgroups()}:
        return (mode & 0o030) == 0o030
    return (mode & 0o003) == 0o003


def external_root(workspace):
    """The scratch mirror root: never inside the workspace or its parent checkout, and never in a store's listing.

    A workspace under a ``.autocode`` store (at any depth, including worktrees, private projects and Arena attempts)
    or nested beneath an enclosing checkout/project mirrors outside that outermost checkout — to
    ``<outer.parent>/<outer.name>.autocode-scratch/<path relative to outer>`` when ``<outer.parent>`` is
    writable, falling back to ``<store>/<kind>.autocode-scratch/<rest>`` under non-writable roots such as
    ``/Users`` or ``/home``; any other workspace mirrors to its sibling ``<name>.autocode-scratch``.
    """
    workspace = Path(workspace).resolve()
    outer = enclosing_checkout(workspace)
    if outer is not None:
        return outer.parent / (outer.name + SUFFIX) / workspace.relative_to(outer)
    parts = workspace.parts
    if not any(part.endswith(SUFFIX) for part in parts):
        for index, part in enumerate(parts):
            if part == STORE and index > 0 and index + 2 < len(parts):
                kind = parts[index + 1]
                if kind and not kind.endswith(SUFFIX):
                    return Path(*parts[:index]) / STORE / (kind + SUFFIX) / Path(*parts[index + 2 :])
    return workspace.parent / (workspace.name + SUFFIX)


def relocate(destination, workspace=None):
    """Mirror a proof copy outside its workspace; leave an already-external copy alone."""
    destination = Path(destination)
    resolved = destination.resolve()
    if workspace is None:
        workspace = workspace_of(resolved)
        if workspace is None:
            return destination
    workspace = Path(workspace).resolve()
    try:
        relative = resolved.relative_to(workspace)
    except ValueError:
        return destination
    return external_root(workspace) / relative


def scratch_root(base):
    """The external ``scratch`` root for a run-owned proof directory ``base``."""
    return relocate(Path(base) / "scratch")


def source_base(root):
    """The workspace-side proof directory an external scratch root mirrors, or ``None``.

    The inverse of :func:`scratch_root`, used by custody binding to check that a scratch
    root and a command output belong to the same proof without requiring the scratch to
    sit inside the workspace.
    """
    parts = Path(root).parts
    if not parts or parts[-1] != "scratch":
        return None
    for index in range(len(parts) - 2, 0, -1):
        name = parts[index]
        if name.endswith(SUFFIX) and len(name) > len(SUFFIX):
            external = Path(*parts[: index + 1])
            if external.parent.name == STORE and index + 1 < len(parts) - 1:
                # <store>/<kind>.autocode-scratch/<name>/... mirrors <store>/<kind>/<name>/...
                workspace = external.parent / name[: -len(SUFFIX)] / parts[index + 1]
                return workspace / Path(*parts[index + 2 : -1])
            workspace = external.parent / name[: -len(SUFFIX)]
            return workspace / Path(*parts[index + 1 : -1])
    return None


def prune_empty(path):
    """Remove empty ancestor directories up through the owning ``.autocode-scratch`` root.

    Stops as soon as any directory is non-empty or cannot be removed, and never touches
    any path outside an AutoCode scratch mirror root.
    """
    current = Path(path)
    parts = current.parts
    root_index = next(
        (
            index
            for index in range(len(parts) - 1, 0, -1)
            if parts[index].endswith(SUFFIX) and len(parts[index]) > len(SUFFIX)
        ),
        None,
    )
    if root_index is None:
        return
    scratch_root_dir = Path(*parts[: root_index + 1])
    target = current if current.is_dir() else current.parent
    while True:
        if target != scratch_root_dir and not target.is_relative_to(scratch_root_dir):
            break
        try:
            target.rmdir()
        except OSError:
            break
        if target == scratch_root_dir:
            break
        target = target.parent


def remove_dir(path, *, ignore_errors=False):
    """Remove a scratch tree (restoring read-only dirs like Go's module cache) and prune empty scratch parents."""
    target = Path(path)
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        try:
            target.chmod(target.stat().st_mode | 0o700)
            for directory, children, _ in os.walk(target, followlinks=False):
                for name in children:
                    child = Path(directory) / name
                    if not child.is_symlink():
                        child.chmod(child.stat().st_mode | 0o700)
        except OSError:
            if not ignore_errors:
                raise
        shutil.rmtree(target, ignore_errors=ignore_errors)
    prune_empty(target)
