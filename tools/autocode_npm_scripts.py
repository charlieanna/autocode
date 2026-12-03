"""The package ``test`` script an ``npm test`` command runs, read from package.json without running npm.

A runner that owns a reporter (Vitest, node:test) needs to know what ``npm test`` would start before it
can ask that command for per-test results. Only npm's own spellings of the ``test`` script are read:
``npm test``, ``npm t``, ``npm run test`` and ``npm run-script test``, with ``--silent`` and ``--prefix``.
Lower layer: imports nothing from AutoCode.
"""

from __future__ import annotations

import json
import os
import re

try:
    from . import autocode_shell_syntax as shell_syntax
except ImportError:
    import autocode_shell_syntax as shell_syntax
import shlex
import shutil
import tempfile
from pathlib import Path

SPELLINGS = (["test"], ["t"], ["run", "test"], ["run-script", "test"])
ENV_WORDS = ("env", "/usr/bin/env", "/bin/env")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def unwrap_js_runner(
    words: list[str] | None,
    binaries: tuple[str, ...],
    *,
    scripts: tuple[str, ...] = (),
    allow_bunx: bool = False,
) -> list[str] | None:
    """Return a runner's options from a direct, ``node``, ``npx --no-install``, ``pnpm``, or ``yarn`` invocation."""
    items = list(words or [])
    if items and Path(items[0]).name == "cross-env":
        items = items[1:]
    while items and ASSIGNMENT.match(items[0]):
        if shlex.quote(items[0]) != items[0]:
            return None  # a quoted assignment would not be rejoined as one
        items = items[1:]
    if not items:
        return None
    first = Path(items[0]).name
    if first in binaries:
        return items[1:]
    if first in ("node", "node.exe") and len(items) > 1 and Path(items[1]).name in (*binaries, *scripts):
        return items[2:]
    if first in ("npx", "npx.cmd"):
        rest = items[1:]
        no_install = False
        while rest and rest[0] in ("--no-install", "--no", "--silent", "-s"):
            no_install = no_install or rest[0] in ("--no-install", "--no")
            rest = rest[1:]
        return rest[1:] if no_install and rest and Path(rest[0]).name in binaries else None
    if first in ("pnpm", "pnpm.cmd", "yarn", "yarn.cmd"):
        rest = items[1:]
        while rest and rest[0] in ("--silent", "-s", "exec"):
            rest = rest[1:]
        return rest[1:] if rest and Path(rest[0]).name in binaries else None
    if allow_bunx and first in ("bunx", "bunx.cmd") and len(items) > 1 and Path(items[1]).name in binaries:
        return items[2:]
    return None


def local_runner_command(step: str) -> str | None:
    """Turn one package.json runner step into a direct command using ``node_modules/.bin`` without npm."""
    items = words(step)
    if not items:
        return None
    env_prefix: list[str] = []
    if Path(items[0]).name == "cross-env":
        items = items[1:]
    elif items[0] in ENV_WORDS:
        items = items[1:]
        while items and ASSIGNMENT.match(items[0]):
            env_prefix.append(items.pop(0))
        if not items:
            return None
    while items and ASSIGNMENT.match(items[0]):
        env_prefix.append(items.pop(0))
    if not items:
        return None
    prefix = ["env", *env_prefix] if env_prefix else []
    first = Path(items[0]).name
    if Path(items[0]).name in ("vitest", "vitest.cmd") or (
        first in ("pnpm", "pnpm.cmd", "yarn", "yarn.cmd", "npx", "npx.cmd") and "vitest" in items
    ):
        # Coverage and typecheck flags belong to whole-suite validation, not fast per-test/mutant selection.
        items = [w for w in items if w not in ("--coverage", "--typecheck")]
    if first in ("vitest", "vitest.cmd", "jest", "jest.cmd", "mocha", "mocha.js", "mocha.cmd"):
        runner = first.removesuffix(".cmd").removesuffix(".js")
        return shlex.join([*prefix, "npx", "--no-install", runner, *items[1:]])
    return shlex.join([*prefix, *items])


def find_local_bin(cwd, binary) -> str | None:
    """Resolve ``binary`` from ``node_modules/.bin`` in ``cwd`` or its enclosing project directories."""
    if not cwd or not isinstance(binary, str) or not binary or "/" in binary or "\\" in binary or binary in (".", ".."):
        return None
    try:
        start = Path(cwd).resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return None
    for directory in (start, *start.parents):
        if directory == temp_root or directory.parent == directory:
            break
        candidate = directory / "node_modules" / ".bin" / binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        if os.path.lexists(directory / ".git"):
            break
    return None


def _resolve_no_install_step(step: str, cwd, path_env: str | None) -> str:
    items = words(step)
    if not items:
        return step
    prefix: list[str] = []
    rest = list(items)
    if rest[0] in ENV_WORDS:
        prefix.append(rest.pop(0))
        while rest and ASSIGNMENT.match(rest[0]):
            prefix.append(rest.pop(0))
    else:
        while rest and ASSIGNMENT.match(rest[0]):
            prefix.append(rest.pop(0))
    if not rest or Path(rest[0]).name not in ("npx", "npx.cmd"):
        return step
    tail = rest[1:]
    no_install = False
    while tail and tail[0] in ("--no-install", "--no", "--silent", "-s", "-q", "--quiet"):
        no_install = no_install or tail[0] in ("--no-install", "--no")
        tail = tail[1:]
    if tail and tail[0] == "--":
        tail = tail[1:]
    if not no_install or not tail or tail[0].startswith("-"):
        return step
    binary, *args = tail
    resolved = find_local_bin(cwd, binary)
    if resolved is None and "/" not in binary and "\\" not in binary:
        raw_path = os.environ.get("PATH", os.defpath) if path_env is None else path_env
        if cwd is not None:
            base = Path(cwd).resolve()
            search_path = os.pathsep.join(
                entry if os.path.isabs(entry) else str(base / entry) for entry in raw_path.split(os.pathsep) if entry
            )
        else:
            search_path = raw_path
        resolved = shutil.which(binary, path=search_path)
    if resolved is not None:
        return shlex.join([*prefix, resolved, *args])
    msg = f"npx --no-install: local binary not found: {binary}"
    return f"(printf '%s\\n' {shlex.quote(msg)} >&2; exit 127)"


def resolve_no_install(command, cwd, path_env: str | None = None) -> str:
    """Execute ``npx --no-install <binary>`` strictly from local ``node_modules/.bin`` or ``PATH``, never npm/network."""
    if not isinstance(command, str) or "npx" not in command:
        return command
    steps = split_and(command)
    if steps is None:
        return _resolve_no_install_step(command, cwd, path_env)
    step_cwd = Path(cwd).resolve() if cwd is not None else None
    rewritten: list[str] = []
    for step in steps:
        parsed = words(step)
        if parsed and parsed[0] == "cd" and len(parsed) == 2 and step_cwd is not None:
            target = Path(parsed[1])
            step_cwd = target.resolve() if target.is_absolute() else (step_cwd / target).resolve()
            rewritten.append(step)
        else:
            rewritten.append(_resolve_no_install_step(step, step_cwd, path_env))
    return " && ".join(rewritten)


def words(command) -> list[str] | None:
    """The words of one plain command, or None for a shell construct the runner will not rewrite."""
    if not isinstance(command, str) or shell_syntax.outside_quotes(command, ";&|<>`$()\n\r"):
        return None
    try:
        return shlex.split(command)
    except ValueError:
        return None


def test_invocation(command) -> tuple[list[str], str] | None:
    """The extra arguments and package prefix of one literal npm test invocation."""
    found = words(command)
    if not found or Path(found[0]).name not in ("npm", "npm.cmd"):
        return None
    at = found.index("--") if "--" in found else len(found)
    args, extra = found[1:at], found[at + 1 :]
    prefix, selected = ".", []
    while args:
        arg, *args = args
        if arg in ("--silent", "-s"):
            continue
        if arg == "--prefix":
            if not args:
                return None
            prefix, *args = args
        elif arg.startswith("--prefix="):
            prefix = arg.partition("=")[2]
        else:
            selected.append(arg)
    return (extra, prefix) if selected in SPELLINGS else None


def test_script(command, tree) -> tuple[dict, list[str], str] | None:
    """What ``command`` runs when it is npm's ``test`` script of a package inside ``tree``.

    Returns the package's ``scripts`` object, the words npm appends to the script (those after ``--``)
    and the package directory as the command names it (``.`` without ``--prefix``). None for any other
    command, a package outside ``tree`` and a package.json that cannot be read.
    """
    found = test_invocation(command)
    if not found or tree is None:
        return None
    extra, prefix = found
    try:
        root = Path(tree).resolve()
        package_root = (root / prefix).resolve()
        if not package_root.is_relative_to(root):
            return None
        scripts = json.loads((package_root / "package.json").read_text()).get("scripts", {})
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
        return None
    return (scripts, extra, prefix) if isinstance(scripts, dict) else None


_UNSAFE_SHELL = re.compile(r"[;|<>`$()\n\r\\]")


def split_and(script) -> list[str] | None:
    """Split a composite ``a && b`` npm script into single commands, or None for unsupported shell syntax."""
    if not isinstance(script, str) or "&&" not in script or _UNSAFE_SHELL.search(script):
        return None
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if quote is not None:
            if ch == quote:
                quote = None
            buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if script[i : i + 2] == "&&":
            parts.append("".join(buf).strip())
            buf.clear()
            i += 2
            continue
        if ch == "&":
            return None  # single background `&`
        buf.append(ch)
        i += 1
    if quote is not None:
        return None
    parts.append("".join(buf).strip())
    if len(parts) < 2 or any(not part or words(part) is None for part in parts):
        return None
    return parts


def safe_root_script(command, tree) -> list[str] | None:
    """Return split ``&&`` steps for a root ``npm test`` without extra args, lifecycle hooks, or ``.npmrc``."""
    if tree is None:
        return None
    found = test_script(command, tree)
    if not found:
        return None
    scripts, extra, prefix = found
    if extra or prefix != "." or "pretest" in scripts or "posttest" in scripts:
        return None
    if (Path(tree) / ".npmrc").exists():
        return None
    return split_and(scripts.get("test"))


def npm_exec_call(steps: list[str]) -> str:
    """Wrap composite ``&&`` script steps for deterministic exit-code-preserving ``npm exec --silent --call``."""
    return "npm exec --silent --call " + shlex.quote(" && ".join(steps))


_STATIC_LINTERS = frozenset(
    {"eslint", "oxlint", "oxfmt", "xo", "biome", "prettier", "standard", "stylelint", "tslint", "tsd"}
)
_TYPECHECKERS = frozenset({"tsc", "tsgo", "vue-tsc"})


def _sub_script_name(items: list[str]) -> str | None:
    first = Path(items[0]).name
    rest = items[1:]
    while rest and rest[0] in ("--silent", "-s"):
        rest = rest[1:]
    if not rest:
        return None
    if first in ("npm", "npm.cmd"):
        return rest[1] if len(rest) == 2 and rest[0] in ("run", "run-script") else None
    if first in ("pnpm", "pnpm.cmd", "yarn", "yarn.cmd"):
        if rest[0] in ("run", "run-script"):
            return rest[1] if len(rest) == 2 else None
        return rest[0] if len(rest) == 1 and not rest[0].startswith("-") else None
    return None


def is_static_check_step(
    step: str, scripts: dict | None = None, *, depth: int = 0, allow_typecheck_project: bool = False
) -> bool:
    """Whether ``step`` runs only a static linter or typecheck, never tests or pre-test build outputs."""
    items = words(step)
    if not items:
        return False
    if unwrap_js_runner(items, tuple(_STATIC_LINTERS), allow_bunx=True) is not None or (
        Path(items[0]).name in _STATIC_LINTERS
    ):
        return True
    tc_opts = unwrap_js_runner(items, tuple(_TYPECHECKERS), allow_bunx=True)
    if tc_opts is not None and (allow_typecheck_project or "--noEmit" in tc_opts):
        return True
    if depth < 2 and isinstance(scripts, dict) and (sub := _sub_script_name(items)):
        target = scripts.get(sub)
        if isinstance(target, str):
            parts = split_and(target) or [target]
            return all(
                is_static_check_step(part, scripts, depth=depth + 1, allow_typecheck_project=allow_typecheck_project)
                for part in parts
            )
    return False
