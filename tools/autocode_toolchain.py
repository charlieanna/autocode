"""Select read-only runtime dependencies for declared commands before containment.

Declared commands, Git inspection and available Python helpers select tools. Unknown wrappers fail
before a paid launch; this never executes arbitrary project scripts to discover
what filesystem authority they might need.
"""

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

try:
    from . import autocode_dependency_dirs as dependency_dirs
    from . import autocode_elf_dependencies as elf
    from . import autocode_macho_dependencies as macho
    from . import autocode_python_entrypoints as python_entrypoints
    from . import autocode_tool_shell as tool_shell
except ImportError:
    import autocode_dependency_dirs as dependency_dirs
    import autocode_elf_dependencies as elf
    import autocode_macho_dependencies as macho
    import autocode_python_entrypoints as python_entrypoints
    import autocode_tool_shell as tool_shell


# The programs a contained stage's declared command may begin with: each has a family rule below that
# selects its read-only runtime without running project code (pytest through its interpreter, npm and npx
# through node). The pre-approval plan check names them to the Planner (autocode_plan_tool_admission).
ADMITTED = (
    "git",
    "python",
    "python3",
    "pytest",
    "node",
    "npm",
    "npx",
    "go",
    "cargo",
    "java",
    "javac",
    "mvn",
    "gradle",
    "sh",
    "bash",
)


ENV_WORDS = ("env", "/usr/bin/env", "/bin/env")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^$`\\]*")


def program_words(command) -> list[str]:
    """A command's words from its program on: a leading ``env`` and ``NAME=value`` assignments are not the program.

    ``PYTHONPATH=src pytest -q`` runs pytest. Reading its first word as the program admitted nothing, so the
    contained stage could not read pytest and the plan check had no command to check (#4015). The plan's
    command extraction (autocode_verification_plan.executable) reads the same answer.
    """
    words = shlex.split(command) if isinstance(command, str) else list(command)
    if words and words[0] in ENV_WORDS:
        words = words[1:]
    while words and ASSIGNMENT.fullmatch(words[0]):
        words = words[1:]
    return words


class Unadmitted(RuntimeError):
    """A declared command's program this boundary cannot admit: absent from PATH, or without a family rule."""

    def __init__(self, message, program, *, missing=False):
        super().__init__(message)
        self.program = program
        self.missing = missing  # absent from PATH: installing it lets the same plan run


SITE_DIRECTORIES = (
    "import json, site, sysconfig; "
    "print(json.dumps([*site.getsitepackages(), sysconfig.get_path('purelib'), sysconfig.get_path('platlib')]))"
)


def _site_directories(tool, root) -> list[Path]:
    """The installed packages of an interpreter that is not a virtualenv, as that interpreter computes them.

    Admitting only the standard library left a system interpreter's own packages unreadable to a contained
    stage: Homebrew's ``lib/python3.X/site-packages`` is a symlink out of the Cellar into the prefix's
    ``lib``, and Debian and Ubuntu keep theirs in ``/usr/lib/python3/dist-packages``, beside the standard
    library rather than in it. ``python3 -m pytest`` then found no pytest, though the run's own suite had
    passed with that interpreter, and a Planner correcting the plan found no interpreter with pytest at all
    (#4015). The answer is the interpreter's own: its ``site`` module, imported with ``-I -S`` so no ``.pth``
    file, user site or project code runs. An interpreter inside the workspace is the project's and is never
    run here.
    """
    if tool.is_relative_to(root):
        return []
    result = subprocess.run(
        [str(tool), "-I", "-S", "-B", "-c", SITE_DIRECTORIES],
        cwd="/",
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError(f"Cannot identify the selected Python's site directories: {tool}: {result.stderr.strip()}")
    found = []
    for entry in json.loads(result.stdout):
        path = Path(entry)
        if path.is_absolute() and path.is_dir():
            found.append(path.resolve())
    return found


def _binary_dependencies(tool):
    """The loader files a selected tool needs: Mach-O on macOS, ELF on Linux (#709)."""
    return (macho if sys.platform == "darwin" else elf).dependencies(tool)


def _symlink_hops(path):
    """Each (link, target) a lookup of path follows, in order, without reading any file.

    Seatbelt lets a contained shell read symlink metadata anywhere; bubblewrap shows only
    what is mounted, so it recreates these links for the selected tools (#709).
    """
    hops, current, pending = [], Path("/"), list(Path(path).absolute().parts[1:])
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        candidate = current / part
        if not candidate.is_symlink():
            current = candidate
            continue
        if len(hops) >= 40:
            raise RuntimeError(f"Too many symbolic links selecting a tool: {path}")
        target = os.readlink(candidate)
        hops.append([str(candidate), target])
        pending = list((current / target).parts[1:]) + pending
        current = Path("/")
    return hops


def _python_executable(tool):
    """Resolve Apple's known developer-tool trampoline without running Python.

    The contained shell clears DEVELOPER_DIR. Ask only the fixed system selector
    for the same active developer root; never execute a project-selected shim.
    """
    if sys.platform != "darwin" or tool != Path("/usr/bin/python3"):
        return tool
    selected = subprocess.run(
        ["/usr/bin/xcode-select", "-p"], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=10
    )
    if selected.returncode or not selected.stdout.strip():
        raise RuntimeError("System Python requires an installed selected developer toolchain")
    executable = (Path(selected.stdout.strip()) / "usr/bin/python3").resolve(strict=True)
    if executable == tool:
        raise RuntimeError("System Python developer trampoline did not resolve an interpreter")
    return executable


_RUSTUP_WRAPPER_SHEBANGS = ("#!/bin/bash", "#!/bin/sh")
_RUSTUP_WRAPPER_WORD = r'(?:"[^"$`\\\x00-\x1f]+"|\'[^\'\x00-\x1f]+\'|[A-Za-z0-9_./:@+-]+)'
_RUSTUP_WRAPPER_LINE = re.compile(
    rf"^(?:RUSTUP_OVERRIDE_UNIX_FALLBACK_SETTINGS=(?P<settings>{_RUSTUP_WRAPPER_WORD})[ \t]+)?"
    rf'exec[ \t]+(?P<target>{_RUSTUP_WRAPPER_WORD})[ \t]+"\$@"$',
    re.ASCII,
)


def _unquote_wrapper_word(word: str) -> str:
    if len(word) >= 2 and word[0] == word[-1] and word[0] in ('"', "'"):
        return word[1:-1]
    return word


def _path_touches_root(path: Path, root: Path) -> bool:
    """True when ``path``, any of its symlink hops, or its nearest existing ancestor touches ``root``."""
    if not path.is_absolute() or any(part in (".", "..") for part in path.parts):
        return True
    if path.is_relative_to(root):
        return True
    try:
        hops = _symlink_hops(path)
    except (OSError, RuntimeError):
        return True
    for link, target in hops:
        link_path = Path(link)
        if link_path.is_relative_to(root):
            return True
        step = (link_path.parent / target) if not Path(target).is_absolute() else Path(target)
        norm_step = Path(os.path.normpath(str(step)))
        if norm_step.is_relative_to(root):
            return True
        anc = norm_step
        while not anc.exists() and anc != anc.parent:
            anc = anc.parent
        try:
            if anc.resolve(strict=True).is_relative_to(root):
                return True
        except OSError:
            return True
    cur = path
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    try:
        return cur.resolve(strict=True).is_relative_to(root)
    except OSError:
        return True


def _rustup_exec_wrapper(tool: Path, root: Path) -> tuple[Path, Path, tuple[Path, Path] | None] | None:
    """Statically resolve a Homebrew-style rustup exec wrapper without running it.

    Homebrew's rustup package installs 2-line ``#!/bin/bash`` wrappers in ``bin/`` that set
    ``RUSTUP_OVERRIDE_UNIX_FALLBACK_SETTINGS`` and ``exec`` the native rustup proxy in
    ``libexec/bin/``. Never trust a workspace-local wrapper or any shell command beyond that exact form.
    """
    if tool.is_relative_to(root):
        return None
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tool, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size == 0 or info.st_size > 4096:
                return None
            raw = stream.read(4097)
    except OSError:
        return None
    if len(raw) > 4096 or not raw.startswith(b"#!") or any(b < 0x20 and b not in (0x09, 0x0A) for b in raw):
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = [line for line in text.split("\n") if line != ""]
    if len(lines) != 2 or lines[0] not in _RUSTUP_WRAPPER_SHEBANGS:
        return None
    match = _RUSTUP_WRAPPER_LINE.fullmatch(lines[1])
    if match is None:
        return None
    target_path = Path(_unquote_wrapper_word(match.group("target")))
    if target_path.name != tool.name or _path_touches_root(target_path, root):
        return None
    try:
        proxy = target_path.resolve(strict=True)
    except OSError:
        return None
    if proxy.is_relative_to(root) or not proxy.is_file() or not _rustup_proxy(proxy):
        return None
    fallback: tuple[Path, Path] | None = None
    raw_settings = match.group("settings")
    if raw_settings:
        settings_path = Path(_unquote_wrapper_word(raw_settings))
        if settings_path.name != "settings.toml" or _path_touches_root(settings_path, root):
            return None
        if settings_path.exists() or settings_path.is_symlink():
            try:
                tool_shell.read_rustup_settings_file(settings_path, allow_missing=False)
                resolved_settings = settings_path.resolve(strict=True)
            except (OSError, ValueError):
                return None
            if resolved_settings.is_relative_to(root):
                return None
            fallback = (settings_path, resolved_settings)
    return target_path, proxy, fallback


def _rustup_proxy(tool):
    """Whether this cargo is rustup's proxy: a link to rustup (macOS Homebrew) or a hard link of it (Linux)."""
    if tool.name.startswith("rustup"):
        return True
    rustup = tool.parent / "rustup"
    try:
        return rustup.is_file() and os.path.samefile(tool, rustup.resolve())
    except OSError:
        return False


def _rustup_aliases(original, proxy, search_path, original_path, *, root=None):
    """Observe only same-inode proxy names (or wrappers targeting the same proxy), without granting mutable paths."""
    indexes = [index for index, item in enumerate(search_path.split(os.pathsep)) if Path(item) == original.parent]
    if not indexes:
        return []  # An absolute cargo outside PATH must not change PATH precedence.
    names = []
    try:
        with os.scandir(original.parent) as entries:
            for count, entry in enumerate(entries, 1):
                if count > 4096:
                    raise RuntimeError("Rustup proxy directory is too large to qualify safely")
                try:
                    if not entry.is_file():
                        continue
                    if os.path.samefile(entry.path, proxy):
                        names.append(entry.name)
                    elif root is not None:
                        resolved_entry = Path(entry.path).resolve(strict=True)
                        wrapped = _rustup_exec_wrapper(resolved_entry, root)
                        if (
                            wrapped is not None
                            and os.path.samefile(wrapped[1], proxy)
                            and entry.name == resolved_entry.name
                        ):
                            names.append(entry.name)
                except OSError:
                    continue
    except OSError as error:
        raise RuntimeError("Cannot inspect selected rustup proxy aliases") from error
    if original.name not in names:
        raise RuntimeError("Selected rustup proxy changed during discovery")
    return [{"index": indexes[0], "path": original_path, "proxy": str(proxy), "names": sorted(names)}]


def discover(workspace, commands, environment):
    root = Path(workspace).resolve()
    paths, probes, selected, links = set(), [], set(), []
    aliases = []
    tool_environment: dict[str, str] = {}
    # Linked worktrees keep object/index metadata outside the task checkout.
    # Read only the locations named by Git's own pointer files, not the main
    # checkout (which can contain unrelated source and credentials).
    git_pointer = root / ".git"
    if git_pointer.is_file():
        pointer = git_pointer.read_text().strip()
        if not pointer.startswith("gitdir: "):
            raise RuntimeError("Cannot identify linked-worktree Git metadata")
        git_dir = (root / pointer[len("gitdir: ") :]).resolve(strict=True)
        paths.add(git_dir)
        common_pointer = git_dir / "commondir"
        if common_pointer.is_file():
            paths.add((git_dir / common_pointer.read_text().strip()).resolve(strict=True))
    original_path = environment.get("PATH", "")
    search_path = ":".join(
        str(root / part) if not Path(part).is_absolute() else part for part in original_path.split(":")
    )
    programs = [program_words(command) for command in commands if command.strip()]
    pending = ["git", *[words[0] for words in programs if words]]
    # Validators use Python for JSON and CLI assertions even in non-Python
    # projects. Qualify the actual PATH interpreters, not a substituted runtime.
    pending.extend(name for name in ("python", "python3") if shutil.which(name, path=search_path))
    named_families = {Path(words[0]).name for words in programs if words}
    for manifest, executable in (("package.json", "npm"), ("go.mod", "go"), ("Cargo.toml", "cargo")):
        if (root / manifest).is_file() and executable not in named_families:
            pending.append(executable)
    if (root / "pom.xml").is_file() and "mvn" not in named_families and shutil.which("mvn", path=search_path):
        pending.append("mvn")
    # Each name the plan's commands start, and each runtime it brings (pytest's interpreter, npm's node),
    # belongs to that command's program: a refusal anywhere in the chain is the plan's (Unadmitted), never
    # the boundary's own setup, so the plan check sends it to the Planner and the pause names it.
    owners = {words[0]: words[0] for words in programs if words}
    while pending:
        name = pending.pop(0)
        before = len(pending)
        try:
            if name in selected:
                continue
            selected.add(name)
            resolved = str(root / name) if "/" in name and not Path(name).is_absolute() else name
            located = shutil.which(resolved, path=search_path)
            if not located:
                raise Unadmitted(f"Approved tool is unavailable before launch: {name}", name, missing=True)
            original, tool = Path(located).absolute(), Path(located).resolve()
            links.extend(hop for hop in _symlink_hops(original) if hop not in links)
            family = original.name
            if family == "pytest":
                interpreter = python_entrypoints.pytest_interpreter(original)
                paths.add(tool)
                pending.append(str(interpreter))
                probes.append(shlex.join([str(original), "--version"]))
                continue
            if family in ("npm", "npx"):
                package = next((p for p in tool.parents if (p / "package.json").is_file()), None)
                if package is None or json.loads((package / "package.json").read_text()).get("name") != "npm":
                    raise RuntimeError(f"Cannot identify the selected npm installation: {name}")
                paths.add(package)
                pending.append("node")
                probes.append(shlex.join([str(original), "--version"]))
                continue
            if family == "cargo":
                wrapped = _rustup_exec_wrapper(tool, root)
                if wrapped is not None:
                    target_link, proxy, fallback_pair = wrapped
                    paths.update(_binary_dependencies(proxy))
                    paths.add(tool)
                    links.extend(hop for hop in _symlink_hops(target_link) if hop not in links)
                    if fallback_pair is not None:
                        fallback_path, resolved_fallback = fallback_pair
                        paths.add(resolved_fallback)
                        links.extend(hop for hop in _symlink_hops(fallback_path) if hop not in links)
                        tool_environment["RUSTUP_OVERRIDE_UNIX_FALLBACK_SETTINGS"] = str(resolved_fallback)
                else:
                    proxy = tool
                    paths.update(_binary_dependencies(tool))
                install = proxy.parent.parent
                if not (install / "lib/rustlib").is_dir() and _rustup_proxy(proxy):
                    # rustup's proxy runs a toolchain from RUSTUP_HOME. The contained HOME is the stage's scratch, so
                    # the proxy is told where the installed toolchains are, read-only; CARGO_HOME stays in that
                    # scratch, so no registry credential of the person's ~/.cargo is readable (#4017).
                    home = environment.get("RUSTUP_HOME") or str(
                        Path(environment.get("HOME") or Path.home()) / ".rustup"
                    )
                    rustup_home = Path(home).resolve()
                    if not (rustup_home / "toolchains").is_dir():
                        raise RuntimeError(f"Cannot identify the selected rustup toolchains: {name}")
                    paths.add(rustup_home / "toolchains")
                    if (rustup_home / "settings.toml").is_file():
                        paths.add(rustup_home / "settings.toml")
                    tool_environment["RUSTUP_HOME"] = str(rustup_home)  # one of tool_shell.TOOL_VARIABLES
                    if "RUSTUP_TOOLCHAIN" in environment:
                        tool_environment["RUSTUP_TOOLCHAIN"] = environment["RUSTUP_TOOLCHAIN"]
                    for group in _rustup_aliases(
                        original, proxy, search_path, original_path, root=root if wrapped is not None else None
                    ):
                        if group not in aliases:
                            aliases.append(group)
                else:
                    # A cargo installed beside its toolchain: the prefix holding bin/cargo, rustc and lib/rustlib.
                    if not (install / "lib/rustlib").is_dir():
                        raise RuntimeError(f"Cannot identify the selected Rust toolchain: {name}")
                    paths.add(install)
                probes.append(shlex.join([str(original), "--version"]))
                continue
            if family in ("mvn", "gradle"):
                install = tool.parent.parent
                launcher = "boot/plexus-classworlds-*.jar" if family == "mvn" else "lib/gradle-launcher-*.jar"
                runtime = next(
                    (root for root in (install, install / "libexec") if any(p.is_file() for p in root.glob(launcher))),
                    None,
                )
                if runtime is None:
                    product = "Maven" if family == "mvn" else "Gradle"
                    raise RuntimeError(f"Cannot identify the selected {product} installation: {name}")
                if family == "mvn" and (runtime / "conf").is_symlink():
                    paths.add((runtime / "conf").resolve())
                paths.add(install)
                paths.add(tool)
                pending.append("java")
                probes.append(shlex.join([str(original), "--version"]))
                continue
            if family in ("java", "javac"):
                env_home = environment.get("JAVA_HOME")
                java_home = (
                    Path(env_home).resolve()
                    if env_home and (Path(env_home) / "bin" / family).is_file()
                    else tool.parent.parent
                )
                if not (java_home / "bin/java").is_file() or not any(
                    (java_home / marker).is_file() for marker in ("lib/modules", "lib/rt.jar", "jre/lib/rt.jar")
                ):
                    raise RuntimeError(f"Cannot identify the selected Java installation: {name}")
                jdk_bin = (java_home / "bin" / family).resolve()
                paths.add(java_home)
                paths.update(_binary_dependencies(jdk_bin))
                if tool != jdk_bin:
                    paths.update(_binary_dependencies(tool))
                tool_environment["JAVA_HOME"] = str(java_home)
                probes.append(shlex.join([str(original), "-version"]))
                continue
            if family in ("sh", "bash"):
                # Approvals may use the documented shell negative-control form.
                # Only the fixed native shells qualify, never a PATH shim
                # or project script with a shell's name. Probes run in containment.
                # A merged-/usr Linux resolves /bin/<shell> into /usr/bin; the same file qualifies.
                approved = {(Path("/bin") / family).resolve()}
                if family == "bash":
                    approved.add(tool_shell.executable())
                if tool not in approved:
                    raise RuntimeError(f"Contained toolchain discovery requires the native system shell: {name}")
                paths.update(_binary_dependencies(tool))
                probes.append(shlex.join([str(original), "-c", ":"]))
                continue
            if family not in ("git", "node", "go", "python", "python3") and not family.startswith("python3."):
                raise Unadmitted(
                    f"Contained toolchain discovery does not support {name} (it admits "
                    + ", ".join(ADMITTED)
                    + "); no model launched",
                    name,
                )
            paths.update(_binary_dependencies(tool))
            if family.startswith("python"):
                tool = _python_executable(tool)
                paths.update(_binary_dependencies(tool))
            if family == "go":
                install = tool.parent.parent
                if not (install / "src/runtime").is_dir() or not (install / "pkg/tool").is_dir():
                    raise RuntimeError(f"Cannot identify the selected Go toolchain: {name}")
                paths.add(install)
                probes.append(shlex.join([str(original), "version"]))
            elif family.startswith("python"):
                # Preserve a virtualenv's lexical root rather than its interpreter
                # symlink, so imports use the selected environment's site-packages.
                install = original.parent.parent
                if (install / "pyvenv.cfg").is_file():
                    paths.add(install)
                    seen_venv = install
                    while built := dependency_dirs.built_from(seen_venv):
                        source_venv = Path(built).resolve()
                        if not source_venv.is_dir() or source_venv in paths:
                            break
                        paths.add(source_venv)
                        seen_venv = source_venv
                else:
                    paths.update(_site_directories(tool, root))
                stdlibs = []
                for ancestor in tool.parents:
                    candidates = list((ancestor / "lib").glob("python*/encodings/__init__.py"))
                    if candidates:
                        stdlibs = [item.parent.parent.resolve() for item in candidates]
                        break
                if not stdlibs:
                    raise RuntimeError(f"Cannot identify the selected Python standard library: {name}")
                paths.update(stdlibs)
                for stdlib in stdlibs:
                    for extension in sorted((stdlib / "lib-dynload").glob("*.so")):
                        paths.update(_binary_dependencies(extension))
                probes.append(
                    shlex.join(
                        [
                            str(original),
                            "-I",
                            "-S",
                            "-B",
                            "-c",
                            "import sys, json, ssl, sqlite3, ctypes, hashlib; print(sys.version)",
                        ]
                    )
                )
            elif family == "node":
                probes.append(shlex.join([str(original), "-e", "console.log(process.version)"]))
            else:
                probes.append(shlex.join([str(original), "status", "--short"]))
        except Unadmitted:
            raise
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            if name in owners:
                raise Unadmitted(str(error), owners[name]) from error
            raise
        finally:
            for added in pending[before:]:
                if name in owners:
                    owners.setdefault(added, owners[name])
    # The workspace already permits reads; adding it as an external runtime
    # would also protect it from Builder writes under the containment policy.
    return {
        "read_roots": [str(p) for p in sorted(paths) if not p.is_relative_to(root)],
        "probes": probes,
        "links": [hop for hop in links if not Path(hop[0]).is_relative_to(root)],
        "environment": tool_environment,
        "tool_aliases": aliases,
    }
