"""Read Python role facts from one original tree, never from candidate metadata."""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import subprocess
import tempfile
import tokenize
from functools import cache
from pathlib import Path, PurePosixPath

try:
    from . import autocode_project_kinds as project_kinds
    from . import autocode_python_test_roles as policy
    from . import autocode_suite_definition_inputs as definition_inputs
    from . import autocode_util as util
except ImportError:
    import autocode_project_kinds as project_kinds
    import autocode_python_test_roles as policy
    import autocode_suite_definition_inputs as definition_inputs
    import autocode_util as util


def _text(path, data):
    """A file's text: a Python file's in its declared (or default UTF-8) encoding, any other file's as UTF-8.

    A file Python itself could not read (bytes its encoding cannot decode, or an unknown coding cookie,
    as in a real repository's Python 2 era files, #2944) keeps its bytes as surrogate escapes: parsing it
    then fails like any unparseable source, which the role policy already treats as uncertain. A file of
    another name is read only as a link's endpoint, to see whether it declares tests, and it need not be
    text at all (Django links its documentation's PNG icons). It keeps its bytes the same way, so it
    declares none and never stops the run."""
    try:
        encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0] if path.endswith(".py") else "utf-8"
        return data.decode(encoding)
    except (SyntaxError, UnicodeDecodeError):
        return data.decode("utf-8", "surrogateescape")


def _git(workspace, *args):
    result = subprocess.run(["git", "-C", str(workspace), *args], capture_output=True, env=util.git_environment())
    if result.returncode:
        raise ValueError("Cannot read the original role inventory: " + result.stderr.decode("utf-8", errors="replace"))
    return result.stdout


def blob(workspace, oid):
    return _git(workspace, "cat-file", "blob", oid)


def entries(workspace, base):
    result = {}
    for entry in _git(workspace, "ls-tree", "-r", "-z", base).split(b"\0"):
        if entry:
            header, name = entry.split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split()
            result[name.decode("utf-8")] = (mode, kind, oid)
    return result


def test_rule(names):
    """Which paths of the tree that holds ``names`` are tests by their path, counting the projects it
    holds below its root (autocode_project_kinds.test_rule)."""
    return project_kinds.test_rule(names)


def _candidate(workspace, changes):
    sources, links = {}, {}
    for name, status in (changes or {}).items():
        if status == "deleted":
            sources[name] = links[name] = None
            continue  # A deleted oracle retains its original role.
        path = Path(workspace) / name
        if path.is_symlink():
            sources[name] = links[name] = os.readlink(path)
        elif path.is_file():
            sources[name] = _text(name, path.read_bytes()) if name.endswith(".py") else ""
            links[name] = None
    return sources, links


def matches(roles, workspace, changes):
    sources, links = _candidate(workspace, changes)
    return sources == roles.candidate_sources and links == roles.candidate_links


_IMPORT_CACHE_LIMIT = 25_000
_HEX = frozenset("0123456789abcdef")


def _is_hex_digest(value: object, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and all(char in _HEX for char in value)


def _import_cache_path() -> Path:
    uid = getattr(os, "getuid", lambda: 0)()
    return Path(tempfile.gettempdir()) / f"autocode-{uid}" / f"python-role-imports-v{policy.VERSION}.json"


def _load_import_cache(path: Path) -> tuple[dict[str, list], dict[str, bool]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(raw, dict) or raw.get("version") != policy.VERSION:
        return {}, {}
    entries = raw.get("entries")
    declares = raw.get("declares")
    return (
        dict(entries) if isinstance(entries, dict) else {},
        {k: v for k, v in declares.items() if isinstance(k, str) and isinstance(v, bool)}
        if isinstance(declares, dict)
        else {},
    )


def _save_import_cache(path: Path, entries: dict[str, list], declares: dict[str, bool]) -> None:
    if len(entries) > _IMPORT_CACHE_LIMIT:
        entries = dict(list(entries.items())[-_IMPORT_CACHE_LIMIT:])
    if len(declares) > _IMPORT_CACHE_LIMIT:
        declares = dict(list(declares.items())[-_IMPORT_CACHE_LIMIT:])
    with contextlib.suppress(OSError):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"version": policy.VERSION, "entries": entries, "declares": declares}, handle)
            os.replace(temp, path)
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()


def _seed_caches(digests: dict[str, tuple[str, str]]):
    """Load content-addressed cached imports and test declarations for files whose exact digest is known."""
    if not digests:
        return None, None, None, {}, {}
    cache_path = _import_cache_path()
    disk_imports, disk_declares = _load_import_cache(cache_path)
    seeded_imports: dict[str, tuple[set[str], bool]] = {}
    seeded_declares: dict[str, bool] = {}
    for name, (import_key, content_key) in digests.items():
        cached = disk_imports.get(import_key)
        if (
            isinstance(cached, list)
            and len(cached) == 2
            and isinstance(cached[0], list)
            and isinstance(cached[1], bool)
        ):
            seeded_imports[name] = (set(cached[0]), cached[1])
        if content_key in disk_declares:
            seeded_declares[name] = disk_declares[content_key]
    return cache_path, disk_imports, disk_declares, seeded_imports, seeded_declares


def _persist_caches(
    cache_path: Path | None,
    disk_imports: dict[str, list] | None,
    disk_declares: dict[str, bool] | None,
    digests: dict[str, tuple[str, str]],
    computed_imports: dict,
    computed_declares: dict,
):
    if cache_path is None or disk_imports is None or disk_declares is None or not digests:
        return
    dirty = False
    for name, (import_key, content_key) in digests.items():
        if import_key not in disk_imports and name in computed_imports:
            modules, uncertain = computed_imports[name]
            disk_imports[import_key] = [sorted(modules), bool(uncertain)]
            dirty = True
        if content_key not in disk_declares and name in computed_declares:
            disk_declares[content_key] = bool(computed_declares[name])
            dirty = True
    if dirty:
        _save_import_cache(cache_path, disk_imports, disk_declares)


def from_entries(workspace, original, read, hint, *, changes=None, imports_cache=None, declares_cache=None):
    """Freeze facts while the caller's pinned original reader is still open.

    Existing original-tree providers use mode as their first tuple member.
    Only changed Python source is read from the candidate; its manifests cannot
    replace the original manifest used to establish runtime ownership.
    """
    links = {name: read(name) for name, value in original.items() if value[0] == "120000"}
    candidates, candidate_links = _candidate(workspace, changes)
    return policy.build(
        original,
        read,
        hint,
        candidates=candidates,
        links=links,
        candidate_links=candidate_links,
        imports_cache=imports_cache,
        declares_cache=declares_cache,
    )


def from_git(workspace, base, hint, *, changes=None):
    original = entries(workspace, base)
    digests = {
        name: (f"{PurePosixPath(name).parent}\0git:{value[2]}", f"git:{value[2]}")
        for name, value in original.items()
        if name.endswith(".py") and value[0] != "120000" and _is_hex_digest(value[2], 40)
    }
    cache_path, disk_imports, disk_declares, imports_cache, declares_cache = _seed_caches(digests)
    blobs = {name: (value[0], value[2]) for name, value in original.items()}
    with definition_inputs.blob_reader(workspace, blobs, None) as read:
        result = from_entries(
            workspace,
            original,
            read,
            hint,
            changes=changes,
            imports_cache=imports_cache,
            declares_cache=declares_cache,
        )
    _persist_caches(cache_path, disk_imports, disk_declares, digests, imports_cache, declares_cache)
    return result


def _snapshot_sha256(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    digest = value.removeprefix("executable:")
    return digest if _is_hex_digest(digest, 64) else None


def from_workspace(workspace, hint, *, snapshot=None):
    snapshot = snapshot or util.snapshot(workspace)["files"]
    names = {name: value for name, value in snapshot.items() if value != "deleted"}
    links = {name: os.readlink(Path(workspace) / name) for name in names if (Path(workspace) / name).is_symlink()}
    digests = {
        name: (f"{PurePosixPath(name).parent}\0sha256:{digest}", f"sha256:{digest}")
        for name, value in names.items()
        if name.endswith(".py") and name not in links and (digest := _snapshot_sha256(value)) is not None
    }
    cache_path, disk_imports, disk_declares, imports_cache, declares_cache = _seed_caches(digests)

    @cache
    def read(name):
        if name in links:
            return links[name]
        return _text(name, (Path(workspace) / name).read_bytes())

    result = policy.build(names, read, hint, links=links, imports_cache=imports_cache, declares_cache=declares_cache)
    _persist_caches(cache_path, disk_imports, disk_declares, digests, imports_cache, declares_cache)
    return result
