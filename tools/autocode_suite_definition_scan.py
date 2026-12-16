"""Pure literal scanning for the base suite definition.

Inputs are source text or repository-relative paths. The scanner executes no
commands, reads no files and imports no AutoCode runtime modules.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

_MANIFEST_BASENAMES = frozenset(
    {
        "package.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        ".npmrc",
        ".yarnrc",
        ".yarnrc.yml",
        "bunfig.toml",
    }
)
# Runner configs the tool reads from the working directory without the suite command naming
# them. A candidate can otherwise narrow a spec list here and the definition run never sees it (#662).
_RUNNER_CONFIG_BASENAMES = frozenset(
    {
        ".mocharc",
        ".mocharc.js",
        ".mocharc.cjs",
        ".mocharc.mjs",
        ".mocharc.json",
        ".mocharc.jsonc",
        ".mocharc.yml",
        ".mocharc.yaml",
        "mocha.opts",
        "jest.config.js",
        "jest.config.cjs",
        "jest.config.mjs",
        "jest.config.json",
        "jest.config.ts",
        "vitest.config.js",
        "vitest.config.cjs",
        "vitest.config.mjs",
        "vitest.config.ts",
        "vitest.config.mts",
        # PHPUnit's configuration names the test directories and the bootstrap file; prove reads its
        # options (a dry run, another test list) from .proverc.
        "phpunit.xml",
        "phpunit.xml.dist",
        "phpunit.dist.xml",
        ".proverc",
    }
)
DEFINITION_FILE_BASENAMES = _MANIFEST_BASENAMES | _RUNNER_CONFIG_BASENAMES
_JS_MODULE_CALL = re.compile(r"\b(?:require|import)\s*\(")
_JS_EXEC_CALL = re.compile(r"\b(?:exec(?:Sync|File(?:Sync)?)?|spawn(?:Sync)?|fork)\s*\(")
_JS_READ_CALL = re.compile(r"\b(?:readFileSync|readFile|createReadStream)\s*\(")
_SHELL_INTERPRETERS = frozenset({"sh", "bash", "dash", "zsh"})
_SHELL_EXPANSION = ("$", "`", "*", "?")
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*=")
_SCRIPT_SELF = r"(?:\$0|\$\{0\}|\$\{BASH_SOURCE\[0\]\}|\$BASH_SOURCE|\$\{BASH_SOURCE\})"
_SCRIPT_DIR_EXPR = (
    rf"(?:"
    rf"\$\(\s*dirname(?:\s+--)?\s+{_SCRIPT_SELF}\s*\)"
    rf"|`\s*dirname(?:\s+--)?\s+{_SCRIPT_SELF}\s*`"
    rf"|\$\(\s*cd(?:\s+--)?\s+\$\(\s*dirname(?:\s+--)?\s+{_SCRIPT_SELF}\s*\)\s*&&\s*pwd(?:\s+-[LP])?\s*\)"
    rf")"
)
_SCRIPT_DIR_TARGET = re.compile(rf"^{_SCRIPT_DIR_EXPR}(?:/(.*))?$")
_PYTHON_INTERPRETER = re.compile(r"(?:python|pypy)(?:\d+(?:\.\d+)*)?")
_RUBY_INTERPRETER = re.compile(r"j?ruby(?:\d+(?:\.\d+)*)?")
_PERL_INTERPRETER = re.compile(r"perl(?:\d+(?:\.\d+)*)?")
_PHP_INTERPRETER = re.compile(r"php(?:\d+(?:\.\d+)*)?")


@dataclass(frozen=True)
class _InterpreterSpec:
    short_values: str = ""
    short_bools: str = ""
    value_flags: frozenset[str] = frozenset()
    bool_flags: frozenset[str] = frozenset()
    double_dash: bool = True
    attach_values: bool = True
    eq_values: bool = True


# Small, verified, unambiguous option sets per interpreter. Any optional-arg,
# exit-only, cwd-changing, or unknown flag is omitted so it fails closed.
_INTERPRETER_SPECS: dict[str, _InterpreterSpec] = {
    "python": _InterpreterSpec(
        short_values="WX",
        short_bools="bBdEiIOPqsSuvx",
        value_flags=frozenset({"--check-hash-based-pycs"}),
        double_dash=False,
        eq_values=False,
    ),
    "js": _InterpreterSpec(
        short_values="rC",
        value_flags=frozenset(
            {
                "--require",
                "--import",
                "--loader",
                "--experimental-loader",
                "--conditions",
                "--env-file",
                "--env-file-if-exists",
            }
        ),
        bool_flags=frozenset(
            {
                "--test",
                "--no-warnings",
                "--enable-source-maps",
                "--preserve-symlinks",
                "--experimental-strip-types",
            }
        ),
        attach_values=False,
    ),
    "ruby": _InterpreterSpec(
        short_values="IrE",
        short_bools="adlnpw",
        value_flags=frozenset({"--encoding", "--external-encoding", "--internal-encoding"}),
        bool_flags=frozenset({"--debug", "--verbose"}),
    ),
    "perl": _InterpreterSpec(
        short_values="ImM",
        short_bools="afgnptTwWX",
    ),
    "php": _InterpreterSpec(
        short_values="cd",
        short_bools="nq",
    ),
}
_SHELL_SHORT_BOOLS = "abefhimnpruvxl"
_SHELL_BOOL_FLAGS = frozenset(
    {"--login", "--noprofile", "--norc", "--posix", "--restricted", "--verbose", "--noediting"}
)
_KNOWN_INTERPRETERS = frozenset({"shell", *_INTERPRETER_SPECS})

# Leading wrappers that forward execution to a following command:
# (bool_flags, value_flags, eq_prefixes, allow_assignments, trailing_operands).
_PREFIX_WRAPPERS: dict[str, tuple[frozenset[str], frozenset[str], tuple[str, ...], bool, int]] = {
    "env": (
        frozenset({"-i", "-0", "--ignore-environment", "--null"}),
        frozenset({"-u", "--unset"}),
        ("--unset=",),
        True,
        0,
    ),
    "exec": (frozenset({"-c", "-l"}), frozenset({"-a"}), (), False, 0),
    "command": (frozenset({"-p"}), frozenset(), (), False, 0),
    "timeout": (
        frozenset({"-v", "--verbose", "--foreground", "--preserve-status"}),
        frozenset({"-s", "--signal", "-k", "--kill-after"}),
        ("--signal=", "--kill-after="),
        False,
        1,
    ),
}


def _definition_file(path: str) -> bool:
    """A suite-definition filename wherever it appears: manifests, lockfiles, registry and
    runner config. Prefix families (.pnpmfile.*, .yarn/releases/…) are definition inputs a
    single basename cannot name (#652): pnpm reads .pnpmfile.* hooks and yarn reads its
    release shim, so a narrowed spec list hidden behind either must still be a definition
    change, not an invisible edit."""
    posix = PurePosixPath(path)
    return (
        posix.name in DEFINITION_FILE_BASENAMES
        or posix.name.startswith(".pnpmfile.")
        or path.startswith(".yarn/releases/")
    )


_CODE_TOKEN = re.compile(r"//|/\*|[\"'`{}]")
_QUOTED = {quote: re.compile(quote + r"((?:[^" + quote + r"\\]|\\.)*)" + quote, re.S) for quote in "'\""}
_TEMPLATE_CHUNK = re.compile(r"(?:[^`\\$]|\\.|\$(?!\{))*", re.S)
_ESCAPE = re.compile(r"\\(.)", re.S)


def _js_scan(text):
    """(mask, strings): ``mask`` blanks comments and quoted literals (same length), and
    ``strings`` lists each closed literal as (start, end, value), so call structure and
    literal arguments can be read without executing anything.

    A template literal without substitutions is a literal. One with ``${...}``, or any
    unterminated literal at EOF, leaves its opening delimiter unblanked while blanking
    its body, so a call taking it as an argument is never read as a literal and the code
    inside template substitutions stays visible."""
    mask, strings, n = list(text), [], len(text)
    depths = []  # open braces inside each enclosing template substitution

    def blank(start, end):
        mask[start:end] = " " * (end - start)

    def template(start):
        """Scan template text from ``start``: (index after it, closed, the cooked text)."""
        end = _TEMPLATE_CHUNK.match(text, start).end()
        if text.startswith("${", end):
            depths.append(0)
            return end + 2, False, ""
        if text.startswith("`", end):
            return end + 1, True, _ESCAPE.sub(r"\1", text[start:end])
        return n, False, ""  # unterminated template literal (including a trailing backslash)

    i = 0
    while True:
        token = _CODE_TOKEN.search(text, i)
        if token is None:
            break
        start, kind = token.start(), token.group()
        if kind == "//":
            end = text.find("\n", start)
            end = n if end < 0 else end
            blank(start, end)
        elif kind == "/*":
            end = text.find("*/", start + 2)
            end = n if end < 0 else end + 2
            blank(start, end)
        elif kind in "'\"":
            quoted = _QUOTED[kind].match(text, start)
            if quoted is None:
                end = n
                blank(start + 1, end)
            else:
                end = quoted.end()
                strings.append((start, end, _ESCAPE.sub(r"\1", quoted.group(1))))
                blank(start, end)
        elif kind == "`":
            end, closed, value = template(start + 1)
            if closed:
                strings.append((start, end, value))
                blank(start, end)
            else:
                blank(start + 1, end)
        elif kind == "{":
            end = start + 1
            if depths:
                depths[-1] += 1
        else:  # "}"
            end = start + 1
            if depths and depths[-1]:
                depths[-1] -= 1
            elif depths:
                depths.pop()  # the substitution ends; its template continues
                end = template(start + 1)[0]
                blank(start, end)
        i = end
    return "".join(mask), strings


def _argument_span(mask, open_paren):
    """(start, end) covering a call's parentheses; literals and comments never nest."""
    depth = 0
    for index in range(open_paren, len(mask)):
        if mask[index] == "(":
            depth += 1
        elif mask[index] == ")":
            depth -= 1
            if depth == 0:
                return open_paren, index
    return open_paren, len(mask)


def _import_sites(text):
    """Every import/require site of JS source as (specifier, inside_exec_argument).

    ``specifier`` is the argument when it is one quoted literal or a fold of literals
    joined by ``+``, and None when it is computed at runtime: a fail-closed boundary
    (#587). Static import and export-from specifiers are literals by grammar.
    """
    mask, strings = _js_scan(text)
    by_start = {start: (end, value) for start, end, value in strings}
    exec_spans = [_argument_span(mask, match.end() - 1) for match in _JS_EXEC_CALL.finditer(mask)]
    sites = []
    for match in _JS_MODULE_CALL.finditer(mask):
        open_paren = match.end() - 1
        start, end = _argument_span(mask, open_paren)
        if end >= len(mask):
            specifier = None
        else:
            literals, residue = _argument_parts(text, mask, strings, start, end)
            specifier = "".join(literals) if literals and residue == "+" * (len(literals) - 1) else None
        sites.append((specifier, any(a <= open_paren < b for a, b in exec_spans)))
    for pattern in (r"\bfrom\s*(['\"])", r"(?m)^\s*import\s*(['\"])"):
        for match in re.finditer(pattern, text):
            quote = match.start(1)
            if quote in by_start:  # a real literal, not text inside a comment
                sites.append((by_start[quote][1], False))
    return sites


def _strip_shell_comments(command: str) -> str:
    """Strip unquoted top-level word-initial POSIX ``#`` comments up to ``\\n``, preserving ``\\n``.

    Tracks nested POSIX quoting and substitutions (``'...'``, ``$'...'``, ``"..."``, ``$(...)``,
    ``${...}``, `` `...` ``) and fails safe: never strips ``#`` inside any open construct or on
    a line containing a substitution/ANSI-C quote, and returns ``command`` unchanged if any
    construct remains unclosed at EOF.
    """
    out: list[str] = []
    stack: list[str] = []
    at_word_start = True
    complex_on_line = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        top = stack[-1] if stack else None
        if ch == "\n" and any(frame in {"cmdsub", "param", "bt", "dquote_bt", "ansi"} for frame in stack):
            out.append(command[i:])
            return "".join(out)
        if top == "squote":
            out.append(ch)
            if ch == "'":
                stack.pop()
            i += 1
            continue
        if top == "ansi":
            if ch == "\\" and i + 1 < n:
                out.append(command[i : i + 2])
                i += 2
            else:
                out.append(ch)
                if ch == "'":
                    stack.pop()
                i += 1
            continue
        if top in {"bt", "dquote_bt"}:
            if ch == "\\" and i + 1 < n:
                out.append(command[i : i + 2])
                i += 2
            else:
                out.append(ch)
                if ch == "`":
                    stack.pop()
                i += 1
            continue
        if top == "dquote":
            if ch == "\\" and i + 1 < n:
                out.append(command[i : i + 2])
                i += 2
            elif ch == '"':
                out.append(ch)
                stack.pop()
                i += 1
            elif ch == "$" and i + 1 < n and command[i + 1] in "({":
                stack.append("cmdsub" if command[i + 1] == "(" else "param")
                complex_on_line = True
                out.append(command[i : i + 2])
                i += 2
            elif ch == "`":
                stack.append("dquote_bt")
                complex_on_line = True
                out.append(ch)
                i += 1
            else:
                out.append(ch)
                i += 1
            continue
        if ch == "<" and top is None and i + 1 < n and command[i + 1] == "<":
            out.append(command[i:])
            return "".join(out)
        if ch == "\\" and i + 1 < n:
            out.append(command[i : i + 2])
            i += 2
            at_word_start = False
        elif ch == "$" and i + 1 < n and command[i + 1] == "'":
            stack.append("ansi")
            complex_on_line = True
            out.append(command[i : i + 2])
            i += 2
            at_word_start = False
        elif ch == "$" and i + 1 < n and command[i + 1] in "({":
            stack.append("cmdsub" if command[i + 1] == "(" else "param")
            complex_on_line = True
            out.append(command[i : i + 2])
            i += 2
            at_word_start = False
        elif ch == "'":
            stack.append("squote")
            out.append(ch)
            i += 1
            at_word_start = False
        elif ch == '"':
            stack.append("dquote")
            out.append(ch)
            i += 1
            at_word_start = False
        elif ch == "`":
            stack.append("bt")
            complex_on_line = True
            out.append(ch)
            i += 1
            at_word_start = False
        elif ch == "(" and top in {"cmdsub", "paren"}:
            stack.append("paren")
            out.append(ch)
            i += 1
            at_word_start = True
        elif (ch == ")" and top in {"cmdsub", "paren"}) or (ch == "}" and top == "param"):
            stack.pop()
            out.append(ch)
            i += 1
            at_word_start = False
        elif ch == "#" and top is None and at_word_start and not complex_on_line:
            while i < n and command[i] != "\n":
                i += 1
        else:
            out.append(ch)
            if ch == "\n":
                at_word_start = True
                complex_on_line = False
            else:
                at_word_start = ch in " \t\r;&|<>"
            i += 1
    return command if stack else "".join(out)


def _script_relative_cd_target(
    args: list[str], script_dir: str | None, raw_args: list[str] | None = None
) -> str | None:
    """Resolve a static script-relative ``cd`` idiom (e.g. ``cd "$(dirname "$0")"``) to a
    normalized tree-relative directory when ``script_dir`` is a known tracked script's folder."""
    if script_dir is None or not args:
        return None
    if len(args) > 1:
        if args[0].startswith("$("):
            if args[0].count("(") <= args[0].count(")") or ")" not in args[-1]:
                return None
        elif args[0].startswith("`"):
            if args[0].count("`") % 2 == 0 or "`" not in args[-1]:
                return None
        else:
            return None
    joined = " ".join(args)
    match = _SCRIPT_DIR_TARGET.fullmatch(joined)
    if match is None:
        return None
    if raw_args is not None:
        raw_joined = " ".join(raw_args)
        if args[0].startswith("$("):
            first = raw_joined.find(")")
            end = (raw_joined.find(")", first + 1) if joined.count("$(") >= 2 and first >= 0 else first) + 1
        else:
            first = raw_joined.find("`")
            end = (raw_joined.find("`", first + 1) if first >= 0 else -1) + 1
        if end <= 0 or "'" in raw_joined[:end] or "\\" in raw_joined[:end]:
            return None
    suffix = match.group(1)
    if not suffix:
        return script_dir
    if suffix.startswith("/") or any(mark in suffix for mark in _SHELL_EXPANSION):
        return None
    return posixpath.normpath(posixpath.join(script_dir, suffix))


def _interpreter_kind(word: str) -> str | None:
    """Canonical interpreter family for a literal executable token, or None when unknown/computed."""
    if not word or any(mark in word for mark in _SHELL_EXPANSION):
        return None
    name = PurePosixPath(word).name.lower().removesuffix(".exe")
    if name in _SHELL_INTERPRETERS:
        return "shell"
    if _PYTHON_INTERPRETER.fullmatch(name):
        return "python"
    if name in {"node", "nodejs"}:
        return "js"
    if _RUBY_INTERPRETER.fullmatch(name):
        return "ruby"
    if _PERL_INTERPRETER.fullmatch(name):
        return "perl"
    if _PHP_INTERPRETER.fullmatch(name):
        return "php"
    return None


def _unwrap_prefixes(segment: list[str]) -> int | None:
    """Index of the executed command after leading assignments and env/exec/command/timeout wrappers."""
    index = 0
    # Shell variable assignments are valid only at initial command start or directly after `env`.
    while index < len(segment) and _ENV_ASSIGNMENT.match(segment[index]):
        index += 1
    while index < len(segment):
        word = segment[index]
        if any(mark in word for mark in _SHELL_EXPANSION):
            return None
        base = PurePosixPath(word).name.lower().removesuffix(".exe")
        wrapper = _PREFIX_WRAPPERS.get(base)
        if wrapper is None:
            return index
        bool_flags, value_flags, eq_prefixes, allow_assignments, trailing = wrapper
        index += 1
        while index < len(segment):
            arg = segment[index]
            if arg == "--":
                index += 1
                break
            if arg in bool_flags or (eq_prefixes and arg.startswith(eq_prefixes)):
                index += 1
            elif arg in value_flags:
                index += 2
            elif arg.startswith("-"):
                return None  # unknown wrapper flag (e.g. env -C / env -S / command -v) -> fail closed
            elif allow_assignments and _ENV_ASSIGNMENT.match(arg):
                index += 1
            else:
                break
        index += trailing
        if index > len(segment):
            return None
    return None


def _has_shell_c_flag(tokens: list[str]) -> bool:
    """True when any option token before ``-`` / ``--`` carries a shell ``-c`` flag."""
    for token in tokens:
        if token in {"-", "--"}:
            return False
        if token.startswith("--"):
            continue
        if len(token) > 1 and token[0] == "-" and "c" in token[1:]:
            return True
    return False


def _parse_shell_at(segment: list[str], start: int) -> tuple[str, int | None]:
    """Parse ``sh``/``bash``/``dash``/``zsh`` options starting at ``segment[start]``."""
    pos = start + 1
    has_c = False
    has_s = False
    while pos < len(segment):
        arg = segment[pos]
        if arg in {"-", "--"}:
            pos += 1
            break
        if arg.startswith("--"):
            if arg in _SHELL_BOOL_FLAGS:
                pos += 1
                continue
            return ("error", None) if has_c or _has_shell_c_flag(segment[pos + 1 :]) else ("stdin", None)
        if len(arg) > 1 and arg[0] in "-+":
            sign, chars = arg[0], arg[1:]
            takes_value = chars[-1] in "oO"
            flags = chars[:-1] if takes_value else chars
            if not all(ch in _SHELL_SHORT_BOOLS or (sign == "-" and ch in "cs") for ch in flags):
                return ("error", None) if has_c or _has_shell_c_flag(segment[pos:]) else ("stdin", None)
            if sign == "-":
                has_c = has_c or "c" in flags
                has_s = has_s or "s" in flags
            if takes_value:
                if pos + 1 >= len(segment):
                    return ("error", None) if has_c else ("stdin", None)
                pos += 2
            else:
                pos += 1
            continue
        break
    if has_c:
        return ("c", pos) if pos < len(segment) else ("error", None)
    if has_s or pos >= len(segment) or any(mark in segment[pos] for mark in _SHELL_EXPANSION):
        return ("stdin", None)
    return ("script", pos)


def _shell_invocation(segment: list[str]) -> tuple[str, int | None, int] | None:
    """Classify a shell command in ``segment``: ``(kind, target_idx, shell_idx)`` or None.

    ``kind`` is ``"c"`` (command string at ``target_idx``), ``"script"`` (script file at
    ``target_idx``), ``"stdin"``, or ``"error"`` when ``-c`` cannot be parsed safely.
    Comment segments (starting with ``#``) and arguments to already-recognized non-shell
    interpreters are ignored.
    """
    if not segment or segment[0].startswith("#"):
        return None
    start = _unwrap_prefixes(segment)
    if start is None:
        for index, word in enumerate(segment):
            if _interpreter_kind(word) == "shell":
                kind, _target = _parse_shell_at(segment, index)
                if kind in {"c", "error"}:
                    return ("error", None, index)
        return None
    if start >= len(segment):
        return None
    exe_kind = _interpreter_kind(segment[start])
    if exe_kind == "shell":
        kind, target = _parse_shell_at(segment, start)
        return (kind, target, start)
    if exe_kind is not None:
        return None
    # Unrecognized leading keyword/wrapper/redirection (e.g. `time`, `nice`, `then`, `!`,
    # `> out.txt`): still expand an embedded `sh -c`, failing closed if a nested wrapper fails.
    for index in range(start + 1, len(segment)):
        if _interpreter_kind(segment[index]) == "shell":
            kind, target = _parse_shell_at(segment, index)
            if kind in {"c", "error"}:
                if any(
                    PurePosixPath(segment[j]).name.lower().removesuffix(".exe") in _PREFIX_WRAPPERS
                    and _unwrap_prefixes(segment[j:]) is None
                    for j in range(start + 1, index)
                ):
                    return ("error", None, index)
                return (kind, target, index)
    return None


def _invoked_script(segment: list[str]) -> tuple[int, str] | None:
    """``(word_index, interpreter_kind)`` for the script a simple command explicitly executes, else None."""
    shell = _shell_invocation(segment)
    if shell is not None:
        return (shell[1], "shell") if shell[0] == "script" and shell[1] is not None else None
    start = _unwrap_prefixes(segment)
    if start is None or start >= len(segment):
        return None
    kind = _interpreter_kind(segment[start])
    spec = _INTERPRETER_SPECS.get(kind or "")
    if kind is None or spec is None:
        return None
    pos = start + 1
    while pos < len(segment):
        arg = segment[pos]
        if arg == "-":
            return None
        if spec.double_dash and arg == "--":
            pos += 1
            break
        if arg.startswith("--"):
            flag, has_eq, _ = arg.partition("=")
            if has_eq:
                if spec.eq_values and flag in spec.value_flags:
                    pos += 1
                    continue
                return None
            if flag in spec.value_flags:
                pos += 2
                continue
            if flag in spec.bool_flags:
                pos += 1
                continue
            return None
        if len(arg) > 1 and arg[0] == "-":
            chars = arg[1:]
            consumed = False
            for offset, ch in enumerate(chars):
                if ch in spec.short_values:
                    if offset + 1 < len(chars):
                        if not spec.attach_values:
                            return None
                        pos += 1
                    else:
                        pos += 2
                    consumed = True
                    break
                if ch not in spec.short_bools:
                    return None
            if not consumed:
                pos += 1
            continue
        break
    if pos < len(segment) and not any(mark in segment[pos] for mark in _SHELL_EXPANSION):
        return pos, kind
    return None


def _active_interpreter(path: str, text: str, interpreter: str | None = None) -> str | None:
    """Active interpreter family for ``path``: explicit invocation first, else suffix or shebang."""
    if interpreter is not None:
        active = interpreter if interpreter in _KNOWN_INTERPRETERS else _interpreter_kind(interpreter)
        if active is not None:
            return active
    if PurePosixPath(path).suffix.lower() in {".sh", ".bash"}:
        return "shell"
    line = text.lstrip("\ufeff").splitlines()[:1]
    if not line or not line[0].startswith("#!"):
        return None
    tokens = line[0][2:].split()
    if not tokens:
        return None
    if PurePosixPath(tokens[0]).name == "env":
        target = next(
            (token for token in tokens[1:] if not token.startswith("-") and not _ENV_ASSIGNMENT.match(token)), ""
        )
        return _interpreter_kind(target)
    return _interpreter_kind(tokens[0])


def _shell_script(path, text, interpreter=None):
    """True when ``path`` is a shell script the suite closure should read as a command line.

    When ``interpreter`` is explicitly known from the command invoking ``path``, it governs
    instead of a polyglot shebang or filename suffix. Otherwise a ``.sh`` / ``.bash`` file or
    a shebang for sh, bash, dash or zsh marks a shell script. ``#!/usr/bin/env node`` is not
    a shell script.
    """
    return _active_interpreter(path, text, interpreter) == "shell"


# ``. FILE`` or ``source FILE`` as a whole statement at the start of a line, with a literal path.
_SHELL_SOURCE = re.compile(r"""^[ \t]*(?:\.|source)[ \t]+(["']?)([^\s;&|()<>"'`$*?~]+)\1[ \t]*(?:#.*)?$""", re.M)


def shell_sources(path, text) -> list[str]:
    """The literal paths a shell script sources, relative to the directory the suite runs in.

    Sourcing is a shell script's import: the file's functions become the script's own. Only a statement
    on a line of its own with a literal path counts; a computed path (``. "$DIR/lib.sh"``) names no file.
    """
    if not _shell_script(path, text):
        return []
    found = [posixpath.normpath(match.group(2)) for match in _SHELL_SOURCE.finditer(text)]
    return [literal for literal in found if not literal.startswith(("/", "../"))]


def sourced_product(tests, tracked, read) -> set[str]:
    """The files the base's shell tests source, and the files those source: the code under test.

    As a file a JavaScript test imports is product code (#587), not one of the suite's own files. Tests
    are never product, and a file no test reaches by sourcing stays what the suite's scripts made it.
    """
    found: set[str] = set()
    queue = sorted(tests)
    while queue:
        path = queue.pop()
        for target in shell_sources(path, read(path)):
            if target in tracked and target not in tests and target not in found:
                found.add(target)
                queue.append(target)
    return found


def _first_argument_end(mask, open_paren, close):
    """Index of the first-argument comma at parenthesis depth 1, else ``close``."""
    depth = 0
    for index in range(open_paren, min(close, len(mask))):
        if mask[index] == "(":
            depth += 1
        elif mask[index] == ")":
            depth -= 1
        elif mask[index] == "," and depth == 1:
            return index
    return close


def _static_path(literals, residue):
    """``("cwd"|"file", path)`` when the argument is a static path, else None.

    A quoted literal (or ``+`` fold of literals) is relative to the process cwd, which is how
    ``fs.readFileSync`` resolves it. ``path.join(__dirname, ...)`` of literals is relative to
    the file. A computed path (``path.join(__dirname, name)``, a variable) is None.
    """
    compact = "".join(char for char in residue if not char.isspace())
    if literals and compact == "+" * (len(literals) - 1):
        folded = "".join(literals)
        return ("cwd", folded) if folded else None
    if literals and re.fullmatch(r"(?:path\.)?join\(__dirname(?:,)+\)", compact):
        return ("file", posixpath.join(*literals))
    return None


def _argument_parts(text, mask, strings, start, end):
    inner = [literal for literal in strings if start < literal[0] < end]
    covered = {index for literal in inner for index in range(literal[0], literal[1])}
    residue = "".join(
        text[index]
        for index in range(start + 1, end)
        if index not in covered and not text[index].isspace() and mask[index] == text[index]
    )
    return [literal[2] for literal in inner], residue


def _specifier_between(text, mask, strings, start, end):
    return _static_path(*_argument_parts(text, mask, strings, start, end))


def _read_paths(text):
    """Literal paths a JS file passes to ``readFile``, ``readFileSync`` or ``createReadStream``.

    Computed arguments are omitted. Pinning the files that are named is what stops a candidate
    from narrowing a suite through a data file (#662); a path the scan cannot see stays unnamed.
    """
    mask, strings = _js_scan(text)
    paths = []
    for match in _JS_READ_CALL.finditer(mask):
        open_paren = match.end() - 1
        _start, close = _argument_span(mask, open_paren)
        end = _first_argument_end(mask, open_paren, close)
        if end >= len(mask):
            continue
        specifier = _specifier_between(text, mask, strings, open_paren, end)
        if specifier:
            paths.append(specifier)
    return paths


def _exec_command_literals(text):
    """Quoted literals inside ``exec`` / ``spawn`` / ``fork`` argument lists.

    Each literal is something the runner may execute (``sh test/run.sh``, ``node list.js``) or an
    option word (``inherit``). The caller keeps the ones that name tracked files. A computed
    argument contributes only the literals it still contains, so a command built by concatenation
    does not by itself make the boundary unestablished.
    """
    mask, strings = _js_scan(text)
    literals = []
    for match in _JS_EXEC_CALL.finditer(mask):
        start, end = _argument_span(mask, match.end() - 1)
        literals.extend(literal[2] for literal in strings if start < literal[0] < end)
    return literals
