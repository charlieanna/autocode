"""One shared scratch-index staging helper for Git diffs and snapshots.

`git add` refuses a pathspec that names an ignored path — the Git error
tools/autocode_verify.py already documents ("Plumbing only, never git add: it
refuses a pathspec that names an ignored path") — so `git add -A -- .
:(exclude).autocode` exits 1 in any repository whose .gitignore or
.git/info/exclude ignores `.autocode`, AutoCode itself included. This module
stages the working tree the way autocode_verify already does, with plumbing
only: copy the real index into a scratch GIT_INDEX_FILE outside the workspace,
list dirty paths with diff-files and untracked non-ignored paths with
ls-files --others --exclude-standard, and feed them to update-index. The real
index, HEAD and the files are untouched.

Layer: a utility over autocode_util; imports nothing else from AutoCode, so
any module may use it without an import cycle.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

try:
    from . import autocode_util as util
except ImportError:
    import autocode_util as util


def _git(workspace, *args, env=None, input=None):
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        env=util.git_environment(env),
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        input=input,
    ).stdout


def _reachable(workspace, path: str) -> bool:
    """``path`` exists and is reached through real directories only, so Git can stage what is there."""
    return os.path.lexists(Path(workspace, path)) and not any(
        Path(workspace, parent).is_symlink() for parent in list(PurePosixPath(path).parents)[:-1]
    )


def ensure_git_excludes(workspace, rules, *, check_output=subprocess.check_output) -> Path:
    """Append any missing local exclude ``rules`` to the checkout's ``info/exclude`` file.

    Uses ``git rev-parse --path-format=absolute --git-path info/exclude`` so linked worktrees
    resolve their common Git directory's ``info/exclude``. Preserves existing user rules and
    writes nothing when every rule is already present.
    """
    name = check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
        cwd=workspace,
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
    path = Path(name)
    existing = path.read_text(errors="surrogateescape") if path.is_file() else ""
    lines = set(existing.splitlines())
    missing = [rule for rule in rules if rule not in lines]
    if missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", errors="surrogateescape") as sink:
            sink.write(("\n" if existing and not existing.endswith("\n") else "") + "\n".join(missing) + "\n")
    return path


@contextmanager
def staged(workspace, excluded: Callable[[str], bool]):
    """A Git environment whose scratch GIT_INDEX_FILE holds the working tree as
    `git add -A` would stage it, minus the paths ``excluded`` keeps out.

    The index starts as a copy of the real one, so tracked files keep their stat
    cache; the real index, HEAD and the files are untouched. Untracked files
    count, ignored ones do not, and an ``excluded`` path keeps the real index's
    entry. Plumbing only, never `git add`, so it succeeds whether or not a
    path is ignored by .gitignore or .git/info/exclude. The scratch index lives
    outside the workspace, so it is never picked up as an untracked change.
    """
    with tempfile.TemporaryDirectory(prefix="autocode-index-") as scratch:
        env = util.git_environment({"GIT_INDEX_FILE": str(Path(scratch) / "index")})
        real = Path(workspace, _git(workspace, "rev-parse", "--git-path", "index").strip())
        if real.is_file():
            shutil.copy2(real, env["GIT_INDEX_FILE"])  # with its timestamp: a racily clean entry stays racy
        dirty = [
            path
            for path in _git(workspace, "-c", "core.fsmonitor=false", "diff-files", "--name-only", "-z", env=env).split(
                "\0"
            )
            if path and not excluded(path)
        ]
        others = [
            path
            for path in _git(workspace, "ls-files", "-z", "--others", "--exclude-standard", env=env).split("\0")
            if path and not excluded(path)
        ]
        gone = [path for path in dirty if not _reachable(workspace, path)]
        add = [path for path in dirty if _reachable(workspace, path)] + [
            path for path in others if _reachable(workspace, path)
        ]
        for options, paths in ((("--force-remove",), gone), (("--add", "--remove", "--replace"), add)):
            if paths:
                _git(workspace, "update-index", *options, "-z", "--stdin", env=env, input="\0".join(paths) + "\0")
        yield env
