"""Custody of external Python virtual environments used by proof and coverage commands.

``autocode_dependency_dirs.expose`` re-points editable installs inside ``workspace/.venv`` so a proof copy imports
its own source rather than the live workspace (#4152 phase 2). When the test runner's interpreter sits in a
virtualenv outside the workspace — Poetry's cache virtualenv, Pipenv's, or a shared runner venv into which an
earlier session ran ``pip install -e .`` (``docs/bugs/2026-11-29-real-repo-sweep.md``) — ``tree/.venv`` does not
exist, so the external ``site-packages`` would still load ``_editable_impl_<pkg>.pth`` from the live workspace or
another checkout of the same project.

``command_in_tree`` inspects the virtualenv ``command`` resolves to: when an editable entry in ``site-packages``
targets ``workspace`` (or another checkout of the project ``tree`` itself defines), it materializes a copy-owned
virtualenv view under ``tree/.autocode/dependencies/_external_venv/<key>`` via ``dependency_dirs.expose_venv`` and
rewrites the command's interpreter to that view's ``bin/python``. Clean external virtualenvs are left untouched.
"""

from __future__ import annotations

import ast
import configparser
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlparse

try:
    from . import autocode_dependency_dirs as dependency_dirs
    from . import autocode_python_tests as python_tests
except ImportError:
    import autocode_dependency_dirs as dependency_dirs
    import autocode_python_tests as python_tests


def dependency_roots(project):
    """The task checkout, then its main Git checkout when Git identifies one."""
    project = Path(project).absolute()
    roots = [project]
    dot_git = project / ".git"
    if not dot_git.exists() or (dot_git.is_dir() and not (dot_git / "commondir").exists()):
        return roots
    with contextlib.suppress(OSError):
        if dot_git.is_file():
            lines = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()
            if lines and lines[0].startswith("gitdir:"):
                gitdir = Path(os.path.abspath(project / lines[0].split(":", 1)[1].strip()))
                commondir_file = gitdir / "commondir"
                if commondir_file.is_file():
                    rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                    common = Path(os.path.abspath(gitdir / rel))
                    if common.name == ".git" and common.is_dir():
                        main = common.parent
                        if main.resolve() != project.resolve():
                            roots.append(main)
                    return roots
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return roots
    common = Path(result.stdout.strip())
    if result.returncode == 0 and common.name == ".git" and common.is_dir():
        main = common.parent
        if main.resolve() != project.resolve():
            roots.append(main)
    return roots


def package_dirs(tree) -> dict[str, str]:
    """The setuptools ``package-dir`` mapping ``tree`` declares, as {package: directory}."""
    tree = Path(tree)
    try:
        project = tomllib.loads((tree / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        project = {}
    tool = project.get("tool")
    setuptools = tool.get("setuptools") if isinstance(tool, dict) else None
    mapping = setuptools.get("package-dir") if isinstance(setuptools, dict) else None
    if isinstance(mapping, dict):
        return {str(k): v for k, v in mapping.items() if isinstance(v, str)}
    config = configparser.ConfigParser()
    try:
        config.read_string((tree / "setup.cfg").read_text(encoding="utf-8"))
        declared = config.get("options", "package_dir", fallback="")
    except (OSError, UnicodeDecodeError, configparser.Error):
        declared = ""
    entries = {}
    for line in declared.splitlines():
        if "=" in line:
            name, _, directory = line.partition("=")
            entries[name.strip()] = directory.strip()
    return entries


_NON_PACKAGE_DIRS = frozenset(
    {
        "tests",
        "test",
        "docs",
        "doc",
        "examples",
        "scripts",
        "benchmarks",
        "vendor",
        "build",
        "dist",
        ".git",
        ".autocode",
        ".autocode-ui",
        *dependency_dirs.NAMES,
    }
)


def _norm_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).strip("-").lower()


def _is_autocode_tree(tree: Path) -> bool:
    return (tree / "tools" / "autocode.py").is_file()


def _project_dist_name(tree: Path) -> str | None:
    try:
        pyproject = tomllib.loads((tree / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        pyproject = {}
    project = pyproject.get("project")
    if isinstance(project, dict) and isinstance(project.get("name"), str) and project["name"].strip():
        return _norm_dist(project["name"])
    tool = pyproject.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if isinstance(poetry, dict) and isinstance(poetry.get("name"), str) and poetry["name"].strip():
        return _norm_dist(poetry["name"])
    cfg = configparser.ConfigParser()
    with contextlib.suppress(OSError, UnicodeDecodeError, configparser.Error):
        cfg.read_string((tree / "setup.cfg").read_text(encoding="utf-8"))
        raw = cfg.get("metadata", "name", fallback="").strip()
        if raw:
            return _norm_dist(raw)
    return None


def _owned_packages(tree: Path) -> tuple[set[str], set[str]]:
    """Return ``(src_packages, root_packages)`` defined by ``tree``."""
    src_pkgs: set[str] = set()
    root_pkgs: set[str] = set()
    src_dir = tree / "src"
    if src_dir.is_dir():
        with contextlib.suppress(OSError):
            for entry in src_dir.iterdir():
                if entry.name in _NON_PACKAGE_DIRS or entry.name.startswith("."):
                    continue
                if entry.is_dir() and (entry / "__init__.py").is_file():
                    src_pkgs.add(entry.name)
                elif entry.is_file() and entry.suffix == ".py" and entry.stem != "setup":
                    src_pkgs.add(entry.stem)
    with contextlib.suppress(OSError):
        for entry in tree.iterdir():
            if entry.name in _NON_PACKAGE_DIRS or entry.name.startswith("."):
                continue
            if entry.is_dir() and (entry / "__init__.py").is_file():
                root_pkgs.add(entry.name)
    for name, rel in package_dirs(tree).items():
        if not _is_autocode_tree(tree) and name == "autocode_cli":
            continue
        if name and "." not in name:
            if rel.startswith("src/") or rel == "src":
                src_pkgs.add(name)
            else:
                root_pkgs.add(name)
                parts = Path(rel).parts
                if len(parts) == 1 and parts[0] not in (".", "..", "src"):
                    root_pkgs.add(parts[0])
    if not _is_autocode_tree(tree):
        src_pkgs.discard("autocode_cli")
        root_pkgs.discard("autocode_cli")
    return src_pkgs, root_pkgs


def _metadata_dist_name(dist_info: Path) -> str | None:
    meta = dist_info / "METADATA"
    try:
        for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                break
            if line.lower().startswith("name:"):
                return _norm_dist(line.split(":", 1)[1])
    except OSError:
        pass
    stem = dist_info.name.removesuffix(".dist-info")
    head = stem.split("-", 1)[0]
    return _norm_dist(head) if head else None


def _foreign_checkout_for_path(
    candidate: Path, venv_root: Path, autocode_root: Path | None, src_pkgs: set[str], root_pkgs: set[str]
) -> Path | None:
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved.is_relative_to(venv_root):
        return None
    if autocode_root is not None and (resolved == autocode_root or resolved.is_relative_to(autocode_root)):
        return None
    # Direct path to `<checkout>/src` or `<checkout>`
    if (
        resolved.name == "src"
        and src_pkgs
        and any((resolved / pkg).exists() or (resolved / f"{pkg}.py").exists() for pkg in src_pkgs)
    ):
        return resolved.parent
    if root_pkgs and any((resolved / pkg).exists() for pkg in root_pkgs):
        return resolved
    # Direct path to `<checkout>/src/<pkg>` or `<checkout>/src/<pkg>/__init__.py`
    if resolved.name == "__init__.py":
        pkg_dir = resolved.parent
    elif resolved.suffix == ".py":
        pkg_dir = resolved.with_suffix("")
    else:
        pkg_dir = resolved
    if pkg_dir.name in src_pkgs and pkg_dir.parent.name == "src":
        return pkg_dir.parent.parent
    if pkg_dir.name in root_pkgs:
        return pkg_dir.parent
    return None


def _editable_live_roots(venv_root: Path, tree: Path, workspace: Path | None, *, extra_roots=()) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            return
        if resolved == tree or resolved.is_relative_to(tree) or resolved in seen:
            return
        seen.add(resolved)
        roots.append(resolved)

    for seed in (*([workspace] if workspace is not None else []), *extra_roots):
        if seed:
            for dep_root in dependency_roots(seed):
                add(Path(dep_root))

    autocode_root = None if _is_autocode_tree(tree) else Path(__file__).resolve().parent.parent
    dist_name = _project_dist_name(tree)
    src_pkgs, root_pkgs = _owned_packages(tree)
    for site in venv_root.glob("lib*/python*/site-packages"):
        if not site.is_dir():
            continue
        for direct_file in site.glob("*.dist-info/direct_url.json"):
            try:
                direct = json.loads(direct_file.read_text(encoding="utf-8"))
                if not direct.get("dir_info", {}).get("editable"):
                    continue
                parsed = urlparse(str(direct.get("url") or ""))
                if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
                    continue
                target = Path(unquote(parsed.path)).resolve()
            except (OSError, ValueError, TypeError):
                continue
            if autocode_root is not None and (target == autocode_root or target.is_relative_to(autocode_root)):
                continue
            if dist_name and _metadata_dist_name(direct_file.parent) == dist_name:
                add(target)
                continue
            matched = _foreign_checkout_for_path(target, venv_root, autocode_root, src_pkgs, root_pkgs)
            if matched is not None:
                add(matched)
        if not (src_pkgs or root_pkgs):
            continue
        for entry in site.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            try:
                if entry.stat().st_size > dependency_dirs._TEXT_LIMIT:
                    continue
                if entry.suffix in (".pth", ".egg-link"):
                    for raw_line in entry.read_text(encoding="utf-8", errors="replace").splitlines():
                        line = raw_line.strip()
                        if not line or line.startswith("#") or line.startswith(("import ", "import\t")):
                            continue
                        cand = Path(line) if os.path.isabs(line) else (site / line)
                        matched = _foreign_checkout_for_path(cand, venv_root, autocode_root, src_pkgs, root_pkgs)
                        if matched is not None:
                            add(matched)
                        if entry.suffix == ".egg-link":
                            break
                elif entry.suffix == ".py" and "editable" in entry.name:
                    parsed_ast = ast.parse(entry.read_text(encoding="utf-8", errors="replace"))
                    for node in ast.walk(parsed_ast):
                        if isinstance(node, ast.Constant) and isinstance(node.value, str) and os.path.isabs(node.value):
                            matched = _foreign_checkout_for_path(
                                Path(node.value), venv_root, autocode_root, src_pkgs, root_pkgs
                            )
                            if matched is not None:
                                add(matched)
            except (OSError, SyntaxError, ValueError):
                continue
    return roots


def _site_touches_live(venv_root: Path, live_roots: list[Path], tree: Path) -> bool:
    if not live_roots:
        return False
    pairs = dependency_dirs._pairs(live_roots, tree)
    if not pairs:
        return False
    for site in venv_root.glob("lib*/python*/site-packages"):
        if not site.is_dir():
            continue
        with contextlib.suppress(OSError):
            for entry in site.iterdir():
                if entry.is_symlink():
                    target = os.path.normpath(
                        os.readlink(entry)
                        if os.path.isabs(os.readlink(entry))
                        else os.path.join(site, os.readlink(entry))
                    )
                    if dependency_dirs._mapped(target, pairs) is not None:
                        return True
                elif entry.is_file() and entry.name.endswith(dependency_dirs._SITE_FILES):
                    if entry.stat().st_size <= dependency_dirs._TEXT_LIMIT:
                        data = entry.read_bytes()
                        if dependency_dirs._rewrite(data, pairs) != data:
                            return True
    return False


def _resolve_command_python(
    python_arg: str, prefix: tuple[str, ...], root: Path, search_path: str | None
) -> Path | None:
    env_path = search_path if search_path is not None else os.environ.get("PATH", "")
    words = prefix[1:] if prefix[:1] in (("env",), ("/usr/bin/env",), ("/bin/env",)) else prefix
    for item in words:
        if item.startswith("PATH="):
            env_path = item.split("=", 1)[1]
    if os.path.dirname(python_arg):
        candidate = Path(os.path.abspath(python_arg if os.path.isabs(python_arg) else root / python_arg))
        return candidate if candidate.is_file() and os.access(candidate, os.X_OK) else None
    normalized_path = os.pathsep.join(
        str(Path(os.path.abspath(part if os.path.isabs(part) else root / (part or "."))))
        for part in env_path.split(os.pathsep)
    )
    found = shutil.which(python_arg, path=normalized_path)
    return Path(os.path.abspath(found)) if found else None


def python_in_tree(
    python_path: str | Path | None,
    tree: str | Path,
    *,
    workspace: str | Path | None = None,
    extra_roots=(),
) -> str | None:
    """Return ``python_path`` bound to ``tree``'s own virtualenv view when its external venv links into live source."""
    if not python_path:
        return None
    raw = str(python_path)
    exe = Path(os.path.abspath(raw))
    if not (exe.is_file() and os.access(exe, os.X_OK)):
        return raw
    try:
        bin_dir = exe.parent.resolve()
        tree_path = Path(tree).resolve()
    except (OSError, RuntimeError):
        return raw
    if bin_dir.name not in ("bin", "Scripts"):
        return raw
    venv_root = bin_dir.parent
    unwrapped = False
    while built := dependency_dirs.built_from(venv_root):
        source_venv = Path(built).resolve()
        if not source_venv.is_dir() or source_venv == venv_root:
            break
        venv_root = source_venv
        unwrapped = True
    upstream_exe = str(venv_root / bin_dir.name / exe.name) if unwrapped else raw
    if venv_root.is_relative_to(tree_path) or not (venv_root / "pyvenv.cfg").is_file():
        return upstream_exe
    ws_path = Path(workspace).resolve() if workspace is not None else tree_path
    live_roots = _editable_live_roots(venv_root, tree_path, ws_path, extra_roots=extra_roots)
    if not _site_touches_live(venv_root, live_roots, tree_path):
        return upstream_exe
    tree_lexical = Path(os.path.abspath(tree))
    key_input = json.dumps([str(venv_root), [str(p) for p in live_roots]], sort_keys=True).encode("utf-8")
    view = dependency_dirs.view_in(tree_lexical, "_external_venv", hashlib.sha256(key_input).hexdigest()[:12])
    if not (view / "pyvenv.cfg").is_file() or dependency_dirs.built_from(view) != os.path.realpath(venv_root):
        shutil.rmtree(view, ignore_errors=True)
        dependency_dirs.expose_venv(venv_root, view, live=live_roots, tree=tree_lexical)
    view_python = view / bin_dir.name / exe.name
    if not (view_python.is_file() or view_python.is_symlink()):
        view_python = view / bin_dir.name / "python"
    if not (view_python.is_file() or view_python.is_symlink()):
        return upstream_exe
    return str(view_python)


_EXT_VENV_REF = re.compile(
    r"(?P<prefix>[^\s\"';&|()]*?/)?\.autocode/dependencies/_external_venv/(?P<key>[0-9a-f]+)/(?P<bin>bin|Scripts)/(?P<prog>[^\s\"';&|()]+)"
)


def tree_command(command: str, workspace: str | Path, tree: str | Path) -> str:
    """Rewrite ``workspace`` paths in ``command`` to ``tree``, rebinding any workspace ``_external_venv`` view to ``tree``."""
    ws_path, tree_str = Path(workspace), str(tree)
    for root in dict.fromkeys((str(ws_path.resolve()), str(ws_path))):
        command = command.replace(root, tree_str)
    if ".autocode/dependencies/_external_venv/" not in command:
        return command
    tree_prefixes = {f"{p.rstrip('/')}/" for p in (tree_str, str(Path(tree).resolve()))} | {"./", ""}
    resolved_bins: dict[tuple[str, str], str | None] = {}

    def _replace(match: re.Match[str]) -> str:
        prefix = match.group("prefix") or ""
        if prefix not in tree_prefixes:
            return match.group(0)
        key, bin_name, prog = match.group("key"), match.group("bin"), match.group("prog")
        cache_key = (key, bin_name)
        if cache_key not in resolved_bins:
            ws_view = ws_path / dependency_dirs.VIEWS / "_external_venv" / key
            upstream = ws_view
            while built := dependency_dirs.built_from(upstream):
                cand = Path(built).resolve()
                if not cand.is_dir() or cand == upstream:
                    break
                upstream = cand
            py = next(
                (
                    p
                    for name in ("python", "python3", "python.exe")
                    if (p := upstream / bin_name / name).is_file() or p.is_symlink()
                ),
                None,
            )
            bound = python_in_tree(py, tree, workspace=ws_path) if py is not None and upstream != ws_view else None
            resolved_bins[cache_key] = str(Path(bound).parent) if bound else None
        target_bin = resolved_bins[cache_key]
        if not target_bin:
            return match.group(0)
        target = Path(target_bin) / prog
        return str(target) if target.is_file() or target.is_symlink() else match.group(0)

    return _EXT_VENV_REF.sub(_replace, command)


def command_in_tree(
    command: str | None,
    tree: str | Path,
    *,
    root: str | Path | None = None,
    workspace: str | Path | None = None,
    search_path: str | None = None,
) -> str | None:
    """Return ``command`` bound to a copy-owned virtualenv view when its external venv links into live source."""
    if not command or not isinstance(command, str):
        return command
    invocation = python_tests.parse(python_tests.verbose_unittest(command), include_owned=True)
    if invocation is None or invocation.kind not in ("pytest", "unittest"):
        return command
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    py_index = len(invocation.prefix)
    if py_index >= len(words):
        return command
    tree_path = Path(tree).resolve()
    root_path = Path(root).resolve() if root is not None else tree_path
    exe = _resolve_command_python(invocation.python, invocation.prefix, root_path, search_path)
    if exe is None:
        return command
    bound = python_in_tree(exe, tree, workspace=workspace)
    if not bound or bound == str(exe):
        return command
    words[py_index] = bound
    return shlex.join(words)
