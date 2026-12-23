"""Unified pure proof judgment engine (``PASS`` / ``FAIL`` / ``UNVERIFIED`` / ``DOCS_ONLY``).

Called identically by unattended ``autocode run`` and interactive ``autocode verify --plan RUN``.
Pure functions over receipts, effective-baseline contents, plan criteria, and mutation/coverage
data: zero subprocesses, zero filesystem writes, and zero legacy ``tools/`` imports.

Enforces:
1. File-type-aware verification: docs-only diffs return ``DOCS_ONLY`` (no fake code tests);
   mixed diffs verify code deterministically and surface docs for factual review.
2. Behavior-changing code diffs: fail-to-pass replay on ``base_with_candidate_tests`` +
   immutable original-test preservation on ``candidate_with_base_tests`` + exact-token-approved
   ``supersedes`` validation and matching.
3. Behavior-preserving refactors (``guard:`` named tests or ``guard: run <cmd>``): pass-to-pass
   proof across effective base and candidate without fabricating a failing-on-base test.
4. Source-bound Surviving Mutant & Uncovered Hunk Map (``gap_id`` bound to ``(file, blob_sha256, line)``)
   ready to hand to the strictly read-only second-vendor Verifier/QA.
"""

from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

from .classify import (
    DiffClassification,
    belongs_to_test_file,
    classify_diff,
    declared_test_names,
    is_test_file,
    is_test_path,
    strip_test_parameters,
)
from .text_mutants import _rust_mask

VerdictStatus = Literal["PASS", "FAIL", "UNVERIFIED", "DOCS_ONLY"]
MutantOutcome = Literal["killed", "survived", "timeout", "not_run"]

_DOTTED_RE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MINITEST_SPEC_RE = re.compile(r"^test_\d+_(.+)$")


@dataclass(frozen=True, slots=True)
class SuiteResults:
    """Normalized per-test results reported by a test runner."""

    passed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    collection_errors: tuple[str, ...] = ()
    complete: bool = True
    aborted: bool = False
    collection_diagnostics: Mapping[str, str] = field(default_factory=dict)
    failure_messages: Mapping[str, str] = field(default_factory=dict)
    cargo_targets: Mapping[str, str] = field(default_factory=dict)

    def guard_hits(self, name: str, ids: Sequence[str]) -> list[str]:
        hits = _match_guard_test(name, ids)
        if self.cargo_targets:
            for tid in ids:
                source, _, selector = tid.partition("::")
                target = self.cargo_targets.get(source)
                if target and name == f"{target}::{selector}" and tid not in hits:
                    hits.append(tid)
        return hits


@dataclass(frozen=True, slots=True)
class CommandReceipt:
    """Normalized receipt of one test or guard command execution."""

    command: str
    exit_code: int | None
    timed_out: bool = False
    error: str = ""
    results: SuiteResults | None = None
    tail: str = ""

    @property
    def completed(self) -> bool:
        return self.exit_code is not None and not self.timed_out and not self.error


@dataclass(frozen=True, slots=True)
class SupersededTest:
    """One original test explicitly authorized for replacement by an approved plan."""

    file: str
    test: str
    criterion_id: str = ""


@dataclass(frozen=True, slots=True)
class GuardCriterion:
    """A ``guard:`` criterion asserting existing behavior holds across effective base and candidate."""

    criterion_id: str
    test_name: str | None = None
    command: str | None = None


@dataclass(frozen=True, slots=True)
class MutantRecord:
    """Outcome of running proving tests against one changed-line mutant."""

    mutant_id: str
    path: str
    line: int
    operator: str
    before: str
    after: str
    outcome: MutantOutcome
    blob_sha256: str = ""


@dataclass(frozen=True, slots=True)
class UncoveredHunk:
    """One changed product hunk whose lines were not executed during diff coverage."""

    path: str
    start: int
    end: int
    uncovered_lines: tuple[int, ...]
    blob_sha256: str = ""


@dataclass(frozen=True, slots=True)
class GapItem:
    """Source-pinned gap handed to the read-only second-vendor Verifier/QA."""

    gap_id: str
    kind: Literal["surviving_mutant", "uncovered_hunk"]
    path: str
    blob_sha256: str
    line: int
    detail: str


@dataclass(frozen=True, slots=True)
class SurvivingMutantMap:
    """Structured map of surviving mutants and uncovered changed hunks for read-only QA."""

    gaps: tuple[GapItem, ...] = ()
    killed_count: int = 0
    survived_count: int = 0
    timeout_count: int = 0
    not_run_count: int = 0


@dataclass(frozen=True, slots=True)
class ProofVerdict:
    """Deterministic proof outcome shared identically by ``run`` and ``verify --plan``."""

    status: VerdictStatus
    diff_kind: Literal["empty", "docs_only", "mixed", "code"]
    guard_only: bool
    fail_to_pass: tuple[str, ...] = ()
    pass_to_pass: tuple[str, ...] = ()
    superseded_matched: tuple[str, ...] = ()
    regressed_tests: tuple[str, ...] = ()
    lost_tests: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    doc_files: tuple[str, ...] = ()
    gap_map: SurvivingMutantMap = field(default_factory=SurvivingMutantMap)


def _collect_python_test_defs(text: str) -> set[tuple[tuple[str, ...], str]] | None:
    """Parse Python AST and collect exact ``(class_owner_chain, func_name)`` definitions."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    defs: set[tuple[tuple[str, ...], str]] = set()

    def _walk(body: Sequence[ast.stmt], chain: tuple[str, ...]) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.add((chain, node.name))
            elif isinstance(node, ast.ClassDef):
                _walk(node.body, (*chain, node.name))

    _walk(tree.body, ())
    return defs


def _split_param_suffix(name: str) -> tuple[str, str | None]:
    idx = name.find("[")
    if idx > 0 and name.endswith("]"):
        return name[:idx], name[idx:]
    return name, None


def _python_module_parts(file_path: str) -> tuple[str, ...]:
    rel = PurePosixPath(file_path.replace("\\", "/").lstrip("./"))
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return tuple(parts)


def _strip_matching_module_prefix(owner_parts: tuple[str, ...], file_path: str) -> tuple[str, ...] | None:
    """If ``owner_parts`` starts with a suffix of ``file_path``'s module path, return remaining class chain."""
    mod_parts = _python_module_parts(file_path)
    if not mod_parts or not owner_parts:
        return None
    # Match longest suffix of mod_parts that equals a prefix of owner_parts (e.g. `tests.test_foo` or `test_foo`).
    for start in range(len(mod_parts)):
        suffix = mod_parts[start:]
        if len(owner_parts) >= len(suffix) and owner_parts[: len(suffix)] == suffix:
            return owner_parts[len(suffix) :]
    return None


def _parse_python_superseded_spec(
    file_path: str,
    test_name: str,
) -> tuple[Literal["bare", "exact"], tuple[str, ...], str, str | None] | None:
    """Parse Python ``supersedes.test`` into ``(match_mode, owner_chain, callable_name, param_suffix)``.

    Distinguishes bare shorthand (``test_foo``), module-scoped functions (``pkg.mod.test_foo`` ->
    ``owner_chain=()``), and class/nested-class methods (``Outer.Inner.test_foo`` /
    ``pkg.mod.TestCls.test_foo`` / ``tests/test_a.py::TestCls::test_foo``). Preserves explicit
    ``[...]`` parameter suffixes.
    """
    if not file_path.endswith(".py"):
        return None
    raw = test_name.strip()
    if not raw:
        return None
    base_name, param_suffix = _split_param_suffix(raw)
    explicit_file_prefix = False
    if "::" in base_name:
        head, tail = base_name.split("::", 1)
        if head.endswith(".py"):
            if not _same_file(head, file_path):
                return None
            explicit_file_prefix = True
            base_name = tail
        base_name = base_name.replace("::", ".")
    if "." not in base_name:
        if not _IDENT_RE.fullmatch(base_name):
            return None
        mode: Literal["bare", "exact"] = "exact" if explicit_file_prefix else "bare"
        return mode, (), base_name, param_suffix
    parts = tuple(base_name.split("."))
    if not all(_IDENT_RE.fullmatch(p) for p in parts):
        return None
    method = parts[-1]
    owner_parts = parts[:-1]
    if explicit_file_prefix:
        return "exact", owner_parts, method, param_suffix
    stripped = _strip_matching_module_prefix(owner_parts, file_path)
    if stripped is not None:
        return "exact", stripped, method, param_suffix
    # No module prefix matched: treat all owner segments as an exact class owner chain iff it does not
    # look like a wrong module prefix (caller validates against actual AST definitions of file_path!).
    return "exact", owner_parts, method, param_suffix


def _defines_superseded(text: str, file_path: str, name: str) -> bool:
    if not file_path.endswith(".py"):
        return _defines_test(text, name)
    parsed = _parse_python_superseded_spec(file_path, name)
    if parsed is None:
        return False
    mode, owner_chain, method, _param = parsed
    defs = _collect_python_test_defs(text)
    if defs is None:
        return False
    if mode == "bare":
        return any(fn == method for _, fn in defs)
    return (owner_chain, method) in defs


def _defines_test(text: str, name: str) -> bool:
    if _IDENT_RE.fullmatch(name):
        return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text) is not None
    return name in text


def _own_names(rest: str) -> tuple[str, ...]:
    last = rest.rsplit("::", 1)[-1]
    names = [last.rsplit(" > ", 1)[-1], last]
    spec = _MINITEST_SPEC_RE.match(last)
    if spec:
        names.insert(0, spec.group(1))
    return tuple(dict.fromkeys(names))


def _same_file(container: str, file_path: str) -> bool:
    clean = container.strip().removeprefix("./")
    return bool(clean) and (clean == file_path or file_path.endswith("/" + clean))


def _names_guard(guard_name: str, test_name: str) -> bool:
    return guard_name == test_name or any(guard_name.endswith(sep + test_name) for sep in ("::", ".", "/", "#", " > "))


def _validate_supersedes_structural(
    superseded: Sequence[SupersededTest],
    *,
    guards: Sequence[GuardCriterion] = (),
) -> list[str]:
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    guard_names = [g.test_name for g in guards if g.test_name]
    for entry in superseded:
        file_path = entry.file.strip()
        test_name = entry.test
        if not test_name.strip() or "\n" in test_name or test_name != test_name.strip():
            problems.append(f"{entry.criterion_id or 'criterion'}: supersedes requires a single-line test name")
            continue
        key = (file_path, test_name)
        if key in seen:
            problems.append(f"{file_path}::{test_name} is superseded twice; list it on one criterion")
            continue
        seen.add(key)
        for g_name in guard_names:
            if (
                _names_guard(g_name, test_name)
                or _names_guard(test_name, g_name)
                or _match_guard_test(g_name, [f"{file_path}::{test_name}"])
            ):
                problems.append(f"{file_path}::{test_name} is both superseded and guarded by guard {g_name!r}")
    return problems


def validate_supersedes(
    superseded: Sequence[SupersededTest],
    effective_base_texts: Mapping[str, str],
    *,
    base_ids: Sequence[str] = (),
    guards: Sequence[GuardCriterion] = (),
) -> list[str]:
    """Validate approved ``supersedes`` declarations against effective-base original test bytes.

    Returns a list of concrete refusal reasons (empty when valid):
    - Rejects empty/multiline test names.
    - Rejects duplicate ``(file, test)`` across criteria.
    - Rejects conflicts where a test is both superseded AND guarded by a ``guard:`` criterion.
    - Rejects files missing from effective-base original tests or tests not defined in that file.
    - Rejects ambiguous test names defined by another original test file in the same directory.
    """
    problems = _validate_supersedes_structural(superseded, guards=guards)
    seen: set[tuple[str, str]] = set()

    for entry in superseded:
        file_path = entry.file.strip()
        test_name = entry.test
        if not test_name.strip() or "\n" in test_name or test_name != test_name.strip():
            continue
        key = (file_path, test_name)
        if key in seen:
            continue
        seen.add(key)

        base_text = effective_base_texts.get(file_path)
        if base_text is None:
            problems.append(f"{file_path}::{test_name} does not name an original test file in effective base")
            continue
        # A suite title and test title are separate literals. Bind their full name
        # to one original runner result in this file, never to an unrelated leaf.
        if file_path.endswith((".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx")):
            matches = [tid for tid in base_ids if matches_superseded(entry, tid)]
            if len(matches) > 1:
                problems.append(f"{file_path}::{test_name} is ambiguous inside {file_path}")
                continue
            if " > " in test_name:
                if matches != [f"{file_path}::{test_name}"] or test_name.rsplit(" > ", 1)[1] not in base_text:
                    problems.append(f"original effective-base {file_path} does not define test {test_name!r}")
                continue
        if not _defines_superseded(base_text, file_path, test_name):
            problems.append(f"original effective-base {file_path} does not define test {test_name!r}")
            continue
        if file_path.endswith(".py"):
            parsed_py = _parse_python_superseded_spec(file_path, test_name)
            defs_py = _collect_python_test_defs(base_text) or set()
            if parsed_py is not None and parsed_py[0] == "bare":
                matching_chains = [chain for chain, fn in defs_py if fn == parsed_py[2]]
                if len(matching_chains) > 1:
                    problems.append(
                        f"{file_path}::{test_name} is ambiguous inside {file_path}: qualify with class name"
                    )
                    continue
        directory = PurePosixPath(file_path).parent
        for other_path, other_text in sorted(effective_base_texts.items()):
            if (
                other_path != file_path
                and PurePosixPath(other_path).parent == directory
                and _defines_superseded(other_text, other_path, test_name)
            ):
                problems.append(
                    f"{file_path}::{test_name} is ambiguous: original {other_path} defines {test_name!r} too"
                )
    return problems


def _match_python_test_id(file_path: str, test_name: str, test_id: str) -> bool:
    parsed = _parse_python_superseded_spec(file_path, test_name)
    if parsed is None:
        return False
    mode, exp_chain, exp_method, exp_param = parsed
    actual_base, actual_param = _split_param_suffix(test_id.strip())
    if exp_param is not None and actual_param != exp_param:
        return False

    actual_chain: tuple[str, ...]
    actual_method: str
    if "::" in actual_base:
        container, rest = actual_base.split("::", 1)
        if container.endswith(".py"):
            if not _same_file(container, file_path):
                return False
            segs = tuple(s for s in rest.split("::") if s)
            if not segs:
                return False
            actual_chain, actual_method = segs[:-1], segs[-1]
        elif _DOTTED_RE.fullmatch(container):
            dotted = f"{container}.{rest.replace('::', '.')}"
            parts = tuple(dotted.split("."))
            stripped = _strip_matching_module_prefix(parts[:-1], file_path)
            if stripped is None:
                return False
            actual_chain, actual_method = stripped, parts[-1]
        else:
            return False
    elif "." in actual_base:
        parts = tuple(actual_base.split("."))
        stripped = _strip_matching_module_prefix(parts[:-1], file_path)
        if stripped is None:
            return False
        actual_chain, actual_method = stripped, parts[-1]
    else:
        return False

    if actual_method != exp_method:
        return False
    if mode == "bare":
        return True
    return actual_chain == exp_chain


def _parse_go_modules(effective_base_texts: Mapping[str, str] | None) -> dict[str, str]:
    """Extract ``{module_root_dir: module_import_path}`` from any ``go.mod`` files in ``effective_base_texts``."""
    if not effective_base_texts:
        return {}
    modules: dict[str, str] = {}
    for rel, text in effective_base_texts.items():
        norm = rel.replace("\\", "/").lstrip("./")
        if norm != "go.mod" and not norm.endswith("/go.mod"):
            continue
        m = re.search(r"^\s*module\s+(\S+)", text, re.MULTILINE)
        if m:
            mod_root = "" if norm == "go.mod" else str(PurePosixPath(norm).parent)
            modules[mod_root] = m.group(1).strip().strip('"')
    return modules


_SEAM_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")
_SEAM_SYNTAX_ERROR_RE = re.compile(r"\b(?:SyntaxError|IndentationError|TabError)\b")
_SEAM_MISSING_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Go symbol & package/module resolution errors
    re.compile(r"undefined:\s*(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)"),
    re.compile(r"has no field or method\s+([A-Za-z_]\w*)"),
    re.compile(r"no required module provides package\s+(?:[^\s/]+/)*([A-Za-z0-9_.-]+)"),
    re.compile(r'cannot find package\s+"(?:[^"]*/)?([A-Za-z0-9_.-]+)"'),
    re.compile(r"package\s+(?:[^\s/]+/)*([A-Za-z0-9_.-]+)\s+is not in std"),
    re.compile(r"could not import\s+(?:[^\s/(]+/)*([A-Za-z0-9_.-]+)"),
    # Python import & attribute resolution errors
    re.compile(r"cannot import name '([A-Za-z_]\w*)'"),
    re.compile(r"has no attribute '([A-Za-z_]\w*)'"),
    re.compile(r"does not have the attribute '([A-Za-z_]\w*)'"),
    re.compile(r"name '([A-Za-z_]\w*)' is not defined"),
    re.compile(r"No module named '(?:[\w.]*\.)?([A-Za-z_]\w*)'"),
    # JavaScript / TypeScript symbol & module resolution errors
    re.compile(r"does not provide an export named '([A-Za-z_$][\w$]*)'"),
    re.compile(r"ReferenceError:\s*([A-Za-z_$][\w$]*) is not defined"),
    re.compile(r"has no exported member '([A-Za-z_$][\w$]*)'"),
    re.compile(r"""Cannot find module ['"](?:[^'"]*/)?([A-Za-z0-9_.-]+?)(?:\.[a-z]+)?['"]"""),
    re.compile(r"""ERR_MODULE_NOT_FOUND[^\n]*?['"](?:[^'"]*/)?([A-Za-z0-9_.-]+?)(?:\.[a-z]+)?['"]"""),
    re.compile(r"""Failed to resolve import ['"](?:[^'"]*/)?([A-Za-z0-9_.-]+?)(?:\.[a-z]+)?['"]"""),
    # Rust symbol & module resolution errors
    # rustc changes the item category wording across releases. Bind the
    # diagnostic code and explicit absence, excluding unsatisfied bounds.
    re.compile(r"^error\[E0599\]: no [a-z ]+ named `([A-Za-z_]\w*)` found for ", re.MULTILINE),
    re.compile(r"cannot find (?:value|function|type|struct|module|macro) `([A-Za-z_]\w*)`"),
    re.compile(r"unresolved import `(?:[A-Za-z0-9_]+::)*([A-Za-z_]\w*)`"),
    re.compile(r"could not find `([A-Za-z_]\w*)`"),
    re.compile(r"file not found for module `([A-Za-z_]\w*)`"),
    re.compile(r"use of undeclared (?:crate or module|type|trait) `([A-Za-z_]\w*)`"),
    # Ruby file & constant resolution errors
    re.compile(r"cannot load such file -- (?:[^\s/]+/)*([A-Za-z0-9_.-]+?)(?:\.rb)?(?:\s|$)"),
    re.compile(r"uninitialized constant (?:\w+::)*([A-Za-z_]\w*)"),
    # Java symbol resolution errors
    re.compile(r"symbol:\s+(?:variable|method|class)\s+([A-Za-z_]\w*)"),
)
_GENERIC_PATH_PARTS: frozenset[str] = frozenset({"src", "lib", "pkg", "cmd", "internal", "app", "test", "tests"})
_SEAM_KEYWORDS: frozenset[str] = frozenset(
    {
        "False",
        "None",
        "True",
        "and",
        "as",
        "assert",
        "async",
        "await",
        "break",
        "case",
        "class",
        "continue",
        "def",
        "del",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "global",
        "if",
        "import",
        "in",
        "is",
        "lambda",
        "match",
        "nonlocal",
        "not",
        "or",
        "pass",
        "raise",
        "return",
        "try",
        "while",
        "with",
        "yield",
        "self",
        "cls",
        "object",
        "str",
        "int",
        "float",
        "bool",
        "bytes",
        "list",
        "dict",
        "set",
        "tuple",
        "any",
        "all",
        "len",
        "super",
        "type",
        "print",
        "func",
        "package",
        "var",
        "const",
        "let",
        "function",
        "export",
        "default",
        "extends",
        "implements",
        "interface",
        "struct",
        "enum",
        "trait",
        "impl",
        "pub",
        "fn",
        "mod",
        "use",
        "crate",
        "where",
        "mut",
        "ref",
        "move",
        "loop",
        "defer",
        "go",
        "chan",
        "map",
        "range",
        "select",
        "nil",
        "null",
        "true",
        "false",
        "undefined",
        "void",
        "new",
        "this",
        "typeof",
        "instanceof",
        "throw",
        "throws",
        "catch",
        "switch",
        "public",
        "private",
        "protected",
        "static",
        "final",
        "abstract",
        "override",
        "string",
        "number",
        "boolean",
        "error",
        "err",
        "end",
        "do",
        "module",
        "require",
        "require_relative",
        "include",
        "begin",
        "rescue",
        "ensure",
        "then",
        "elsif",
        "unless",
        "until",
        "when",
        "attr_reader",
        "attr_writer",
        "attr_accessor",
    }
)


_HASH_COMMENT_SUFFIXES: frozenset[str] = frozenset({".py", ".rb"})
_SLASH_COMMENT_SUFFIXES: frozenset[str] = frozenset(
    {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".c", ".cc", ".cpp", ".h", ".php"}
)
_BACKTICK_STRING_SUFFIXES: frozenset[str] = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go"})
_RUST_CHAR_LITERAL_RE = re.compile(r"'(?:\\(?:u\{[0-9A-Fa-f_]+\}|x[0-9A-Fa-f]{2}|.)|[^'\\\n])'")
_RUBY_BLOCK_COMMENT_START_RE = re.compile(r"^=begin(?:\s|$)")
_RUBY_BLOCK_COMMENT_END_RE = re.compile(r"^=end(?:\s|$)")
_RUBY_HEREDOC_OPEN_RE = re.compile(
    r"<<(?P<ind>[~-]?)(?P<q>['\"`]?)(?P<term>[A-Za-z_][A-Za-z0-9_]*)(?P=q)(?![A-Za-z0-9_])"
)
_RUBY_HEREDOC_PRECEDING_CHARS: frozenset[str] = frozenset("=(,[{:;?!+-*/&|~^%>")
_RUBY_HEREDOC_PRECEDING_WORDS: frozenset[str] = frozenset(
    {
        "return",
        "yield",
        "raise",
        "puts",
        "print",
        "warn",
        "eval",
        "exec",
        "system",
        "and",
        "or",
        "not",
        "then",
        "else",
        "when",
        "do",
        "in",
    }
)
_RUBY_TRAILING_WORD_RE = re.compile(r"(?:^|[^A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)$")


def _can_start_ruby_heredoc(line: str, idx: int) -> bool:
    """Return True iff ``<<`` at ``idx`` appears in a Ruby heredoc-eligible context (not after a shift operand)."""
    if idx > 0 and line[idx - 1] == "<":
        return False
    raw_prefix = line[:idx]
    stripped = raw_prefix.rstrip()
    if not stripped:
        return True
    if stripped[-1] in _RUBY_HEREDOC_PRECEDING_CHARS:
        return True
    if raw_prefix != stripped:
        wm = _RUBY_TRAILING_WORD_RE.search(stripped)
        if wm is not None and wm.group(1) in _RUBY_HEREDOC_PRECEDING_WORDS:
            return True
    return False


_DIAG_FILE_REF_RE = re.compile(
    r"(?:-->\s*|(?<![A-Za-z0-9_./-]))([A-Za-z0-9_./-]+\.(?:rb|rs|py|js|jsx|ts|tsx|mjs|cjs|go|java)):(\d+)"
)


def _match_rust_raw_string_start(text: str, idx: int) -> tuple[int, int] | None:
    """If ``text[idx:]`` starts a Rust raw string (``r#\"`` / ``br#\"`` / ``cr#\"``), return ``(after_quote_idx, hashes)``."""
    if idx > 0 and (text[idx - 1].isalnum() or text[idx - 1] == "_"):
        return None
    pos = idx
    if text[pos] in ("b", "c") and pos + 1 < len(text) and text[pos + 1] == "r":
        pos += 2
    elif text[pos] == "r":
        pos += 1
    else:
        return None
    hashes = 0
    while pos < len(text) and text[pos] == "#":
        hashes += 1
        pos += 1
    if pos < len(text) and text[pos] == '"':
        return (pos + 1, hashes)
    return None


def _strip_slash_comments(text: str, *, suffix: str) -> str:
    """Strip ``//`` and ``/* ... */`` comments outside string literals (handling Rust lifetimes/raw/nested blocks)."""
    is_rust = suffix == ".rs"
    has_backticks = suffix in _BACKTICK_STRING_SUFFIXES
    out: list[str] = []
    i = 0
    n = len(text)
    in_sq = False
    in_dq = False
    in_bt = False
    esc = False
    block_depth = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if block_depth > 0:
            if is_rust and ch == "/" and nxt == "*":
                block_depth += 1
                i += 2
                continue
            if ch == "*" and nxt == "/":
                block_depth -= 1
                i += 2
                if block_depth == 0:
                    out.append(" ")
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
            continue
        if in_bt:
            out.append(ch)
            if suffix != ".go" and esc:
                esc = False
            elif suffix != ".go" and ch == "\\":
                esc = True
            elif ch == "`":
                in_bt = False
            i += 1
            continue
        if in_sq or in_dq:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif in_sq and ch == "'":
                in_sq = False
            elif in_dq and ch == '"':
                in_dq = False
            elif ch == "\n" and not is_rust:
                in_sq = False
                in_dq = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            block_depth = 1
            i += 2
            continue
        if is_rust and ch in ("r", "b", "c"):
            raw_hit = _match_rust_raw_string_start(text, i)
            if raw_hit is not None:
                after_open, hashes = raw_hit
                end_delim = '"' + ("#" * hashes)
                end_pos = text.find(end_delim, after_open)
                if end_pos == -1:
                    out.append(text[i:])
                    break
                end_after = end_pos + len(end_delim)
                out.append(text[i:end_after])
                i = end_after
                continue
        if is_rust and ch == "'":
            # In Rust, `'a` / `'static` are lifetimes, NOT open single-quoted strings; only consume char literals.
            char_m = _RUST_CHAR_LITERAL_RE.match(text, i)
            if char_m is not None:
                out.append(char_m.group(0))
                i = char_m.end()
                continue
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_sq = True
        elif ch == '"':
            in_dq = True
        elif has_backticks and ch == "`":
            in_bt = True
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_ruby_comments(text: str) -> str:
    """Single-pass Ruby stripper for ``=begin``/``=end`` and ``#`` comments respecting multiline strings & heredocs."""
    out: list[str] = []
    in_sq = False
    in_dq = False
    in_block = False
    heredocs: list[tuple[str, bool]] = []
    for line in text.splitlines():
        if heredocs:
            term, allow_indent = heredocs[0]
            candidate = line.lstrip() if allow_indent else line
            out.append(line)
            if candidate == term:
                heredocs.pop(0)
            continue
        if in_block:
            out.append("")
            if _RUBY_BLOCK_COMMENT_END_RE.match(line):
                in_block = False
            continue
        if not in_sq and not in_dq and _RUBY_BLOCK_COMMENT_START_RE.match(line):
            in_block = True
            out.append("")
            continue
        esc = False
        cut = len(line)
        i = 0
        while i < len(line):
            ch = line[i]
            if esc:
                esc = False
                i += 1
                continue
            if ch == "\\" and (in_sq or in_dq):
                esc = True
                i += 1
                continue
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif ch == "#" and not in_sq and not in_dq:
                cut = i
                break
            elif (
                ch == "<"
                and not in_sq
                and not in_dq
                and i + 1 < len(line)
                and line[i + 1] == "<"
                and _can_start_ruby_heredoc(line, i)
            ):
                hm = _RUBY_HEREDOC_OPEN_RE.match(line, i)
                if hm is not None:
                    heredocs.append((hm.group("term"), bool(hm.group("ind"))))
                    i = hm.end()
                    continue
            i += 1
        out.append(line[:cut])
    return "\n".join(out)


def _strip_python_comments(text: str) -> str:
    """Single-pass Python ``#`` comment stripper respecting single, double, and triple-quoted strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    esc = False
    while i < n:
        ch = text[i]
        if quote is not None:
            if esc:
                out.append(ch)
                esc = False
                i += 1
                continue
            if ch == "\\":
                out.append(ch)
                esc = True
                i += 1
                continue
            if text.startswith(quote, i):
                out.append(quote)
                i += len(quote)
                quote = None
                continue
            if ch == "\n" and len(quote) == 1:
                quote = None
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if text.startswith('"""', i) or text.startswith("'''", i):
            quote = text[i : i + 3]
            out.append(quote)
            i += 3
            continue
        if ch in ("'", '"'):
            quote = ch
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_comments_for_seam(text: str, rel_path: str) -> str:
    """Strip single-line and block comments so comment-only mentions cannot claim import-seam credit."""
    suffix = PurePosixPath(rel_path).suffix.lower()
    if suffix in _SLASH_COMMENT_SUFFIXES:
        return _strip_slash_comments(text, suffix=suffix)
    if suffix == ".rb":
        return _strip_ruby_comments(text)
    if suffix == ".py":
        return _strip_python_comments(text)
    return text


def _diag_referenced_files(diag_text: str) -> set[str]:
    """Extract normalized relative source/test file paths cited with line numbers in compiler/loader diagnostics."""
    refs: set[str] = set()
    for match in _DIAG_FILE_REF_RE.finditer(diag_text):
        raw = match.group(1).strip().removeprefix("./").lstrip("/")
        if raw:
            refs.add(raw)
    return refs


def _seam_tokens(text: str) -> set[str]:
    return {tok for tok in _SEAM_WORD_RE.findall(text) if len(tok) >= 2 and tok not in _SEAM_KEYWORDS}


def _missing_names_from_output(output: str) -> set[str]:
    """Extract missing symbol/module names reported by compilers and test loaders."""
    return {name for pat in _SEAM_MISSING_PATTERNS for name in pat.findall(output)}


def _product_seam_identifiers(
    product_files: Sequence[str],
    candidate_blobs: Mapping[str, bytes] | None,
    effective_base_texts: Mapping[str, str] | None,
) -> set[str]:
    """Identifiers and module names added or introduced by changed product files."""
    names: set[str] = set()
    for rel in product_files:
        pp = PurePosixPath(rel)
        stem = pp.stem
        if stem and stem not in ("__init__", "index", "mod", "lib"):
            names.add(stem)
        elif pp.parent.name and pp.parent.name not in _GENERIC_PATH_PARTS:
            names.add(pp.parent.name)
        for part in pp.parent.parts:
            if part and part not in _GENERIC_PATH_PARTS:
                names.add(part)
        if candidate_blobs is not None and rel in candidate_blobs:
            after_text = candidate_blobs[rel].decode("utf-8", errors="replace")
            before_text = (effective_base_texts or {}).get(rel, "")
            if not before_text:
                names.update(_seam_tokens(after_text))
            else:
                old_lines = set(before_text.splitlines())
                new_lines = set(after_text.splitlines())
                added = _seam_tokens("\n".join(new_lines - old_lines))
                removed = _seam_tokens("\n".join(old_lines - new_lines))
                names.update(added - removed)
    return {n for n in names if len(n) >= 2 and n not in _SEAM_KEYWORDS}


_CARGO_TARGET_ERR_RE = re.compile(r"^[^\s:]+ \((?:lib|bin|test|example|bench|build script)\b[^)]*\)$")


def _is_suite_wide_collection_error(err: str) -> bool:
    """True when a runner reports a crate/suite-level build failure without naming a test file."""
    if err == "cargo::[build failed]" or err.startswith("rspec::[") or err == "suite::[load error]":
        return True
    key = err.removeprefix("::").partition("::[")[0]
    return bool(_CARGO_TARGET_ERR_RE.fullmatch(key))


def _collection_error_matches_test(err: str, tid: str) -> bool:
    """True when structured collection/build error ``err`` is attributable to candidate test ``tid``."""
    err_base = err.removeprefix("::").split("::", 1)[0].strip().removeprefix("./")
    if not err_base:
        return False
    if "::" in tid:
        tid_base = tid.split("::", 1)[0].strip().removeprefix("./")
        if not tid_base:
            return False
        if tid_base == err_base or _same_file(tid_base, err_base):
            return True
        if tid_base.endswith(".py"):
            tid_mod = ".".join(_python_module_parts(tid_base))
            if tid_mod and (err_base == tid_mod or tid_mod.endswith("." + err_base)):
                return True
            for prefix in ("unittest.loader._FailedTest.", "unittest.loader.ModuleImportFailure."):
                if err_base.startswith(prefix):
                    leaf = err_base.rsplit(".", 1)[-1]
                    if PurePosixPath(tid_base).stem == leaf or leaf in tid_mod.split("."):
                        return True
        if err_base.endswith(".py"):
            err_mod = ".".join(_python_module_parts(err_base))
            if err_mod and (
                tid_base == err_mod or tid_base.endswith("." + err_mod) or tid_base.startswith(err_mod + ".")
            ):
                return True
        # Pytest JUnit class-method IDs emit `tests.test_feat.TestCls::test_new` while collection
        # errors emit `tests.test_feat` (module prefix without class suffix).
        return bool(
            _DOTTED_RE.fullmatch(err_base) and _DOTTED_RE.fullmatch(tid_base) and tid_base.startswith(err_base + ".")
        )
    for prefix in ("unittest.loader._FailedTest.", "unittest.loader.ModuleImportFailure."):
        if err_base.startswith(prefix):
            return tid.startswith(err_base.removeprefix(prefix) + ".")
    err_mod = ".".join(_python_module_parts(err_base)) if err_base.endswith(".py") else err_base
    return bool(err_mod) and tid.startswith(err_mod + ".")


def _test_id_prefixes_for_file(path: str) -> tuple[str, ...]:
    norm = path.replace("\\", "/").lstrip("./")
    pure = PurePosixPath(norm)
    parts = [*pure.parent.parts, pure.stem] if pure.suffix else list(pure.parts)
    dotted = [".".join(parts[start:]) for start in range(len(parts)) if parts[start:]]
    return tuple(dict.fromkeys([f"{norm}::", *(f"{name}{mark}" for name in dotted for mark in (".", "::"))]))


def _file_defines_reported_tests(paths: Sequence[str], results: SuiteResults | None) -> list[str]:
    if results is None:
        return []
    ids = (*results.passed, *results.failed, *results.skipped, *results.collection_errors)
    prefixes = tuple(prefix for path in paths for prefix in _test_id_prefixes_for_file(path))
    found: set[str] = set()
    for tid in ids:
        if any(belongs_to_test_file(tid, path) for path in paths) or any(tid.startswith(p) for p in prefixes):
            found.add(tid)
    return sorted(found)


def _test_support_only_files(
    diff: DiffClassification,
    changes: Mapping[str, str],
    eb_res: SuiteResults | None,
    cand_res: SuiteResults | None,
    *,
    effective_base_texts: Mapping[str, str] | None,
    candidate_blobs: Mapping[str, bytes] | None,
) -> tuple[str, ...]:
    """Return changed test-support paths when the change repairs only non-test support files (fixtures/data/helpers)."""
    if not diff.test_files or diff.product_files:
        return ()
    if any(changes.get(rel) == "deleted" for rel in diff.test_files):
        return ()
    if any(is_test_file(rel) for rel in diff.test_files):
        return ()
    if eb_res is None or not eb_res.complete or cand_res is None or not cand_res.complete:
        return ()
    if _file_defines_reported_tests(diff.test_files, eb_res) or _file_defines_reported_tests(diff.test_files, cand_res):
        return ()
    for rel in diff.test_files:
        if rel.endswith(".rs"):
            base_txt = (effective_base_texts or {}).get(rel, "")
            cand_raw = (candidate_blobs or {}).get(rel)
            cand_txt = cand_raw.decode("utf-8", errors="replace") if cand_raw is not None else ""
            if declared_test_names(rel, base_txt) or declared_test_names(rel, cand_txt):
                return ()
    return diff.test_files


def _rust_test_items(text: str) -> list[str]:
    """Protect attributed items because any outer attribute macro can generate tests."""
    raw = text.encode()
    code = bytes(b if visible else 32 for b, visible in zip(raw, _rust_mask(raw), strict=True))
    items: list[str] = []
    end = 0
    for attr in re.finditer(rb"#\s*\[", code):
        if attr.start() < end:
            continue
        brackets = 1
        depth = 0
        for end in range(attr.end(), len(code)):
            if code[end] == ord("["):
                brackets += 1
            elif code[end] == ord("]"):
                brackets -= 1
            if brackets:
                continue
            if code[end] == ord("{"):
                depth += 1
            elif code[end] == ord("}"):
                depth -= 1
                if depth == 0:
                    break
            elif not depth and code[end] == ord(";"):
                break
        items.append(raw[attr.start() : end + 1].decode())
    return items


def _unloadable_base_repaired_tests(
    diff: DiffClassification,
    changes: Mapping[str, str],
    *,
    effective_base_texts: Mapping[str, str] | None,
    candidate_blobs: Mapping[str, bytes] | None,
    candidate_receipt: CommandReceipt | None,
    effective_base_receipt: CommandReceipt | None,
    candidate_with_base_tests_receipt: CommandReceipt | None,
) -> tuple[list[str], list[str]]:
    """Return ``(fail_to_pass_tests, original_reloaded_tests)`` when a product repair makes unloadable base tests pass."""
    if not diff.product_files or any(changes.get(rel) != "added" for rel in diff.test_files):
        return [], []
    if (
        candidate_receipt is None
        or not candidate_receipt.completed
        or candidate_receipt.exit_code != 0
        or effective_base_receipt is None
        or not effective_base_receipt.completed
        or candidate_with_base_tests_receipt is None
        or not candidate_with_base_tests_receipt.completed
    ):
        return [], []
    eb_res = effective_base_receipt.results
    cand_res = candidate_receipt.results
    cb_res = candidate_with_base_tests_receipt.results
    if (
        eb_res is None
        or eb_res.aborted
        or not eb_res.collection_errors
        or cand_res is None
        or not cand_res.complete
        or cand_res.collection_errors
        or cand_res.failed
        or cb_res is None
        or not cb_res.complete
        or cb_res.collection_errors
    ):
        return [], []
    # Replaying original test files leaves inline Rust tests in the candidate product.
    # Only an unchanged original item can witness recovery of a previously broken build.
    added_inline = False
    for path in diff.product_files:
        if not path.endswith(".rs"):
            continue
        base = (effective_base_texts or {}).get(path)
        blob = (candidate_blobs or {}).get(path)
        if (base is None and changes.get(path) != "added") or (blob is None and changes.get(path) != "deleted"):
            return [], []
        original = _rust_test_items(base or "")
        current = _rust_test_items((blob or b"").decode(errors="replace"))
        if original and original != current:
            return [], []
        # Cargo reports the crate root even for tests defined in a submodule.
        # With new inline items, require an independent integration test as witness.
        if current and not original:
            added_inline = True
    eb_ran_failed = set(eb_res.failed) - set(eb_res.collection_errors)
    if not set(cb_res.failed) <= eb_ran_failed:
        return [], []
    eb_known_aliases = _expand_python_aliases([*eb_res.passed, *eb_res.failed, *eb_res.skipped])
    cand_passed_aliases = _expand_python_aliases(cand_res.passed)
    cb_newly_loaded = [
        tid
        for tid in sorted(cb_res.passed)
        if (not added_inline or is_test_path(tid.partition("::")[0]))
        and tid not in eb_known_aliases
        and not (_expand_python_aliases([tid]) & eb_known_aliases)
        and (tid in cand_passed_aliases or bool(_expand_python_aliases([tid]) & cand_passed_aliases))
    ]
    if not cb_newly_loaded:
        return [], []
    if not all(
        any(_is_suite_wide_collection_error(err) or _collection_error_matches_test(err, tid) for tid in cb_newly_loaded)
        for err in eb_res.collection_errors
    ):
        return [], []
    cb_loaded_aliases = _expand_python_aliases(cb_newly_loaded)
    added_passed = [
        tid
        for tid in sorted(cand_res.passed)
        if tid not in eb_known_aliases
        and tid not in cb_loaded_aliases
        and not (_expand_python_aliases([tid]) & (eb_known_aliases | cb_loaded_aliases))
    ]
    return sorted(dict.fromkeys([*cb_newly_loaded, *added_passed])), cb_newly_loaded


def _resolve_test_blob_path(
    tid: str,
    candidate_blobs: Mapping[str, bytes],
    test_files: Sequence[str],
    go_modules: Mapping[str, str],
) -> str | None:
    """Locate the candidate test file path corresponding to runner test ID ``tid``."""
    container, sep, raw_rest = tid.partition("::")
    container = container.strip().removeprefix("./")
    if sep and container in candidate_blobs:
        return container
    # Both unittest and pytest can omit parent directories. Match the longest
    # module prefix and refuse ambiguous ties, regardless of file order.
    owners = tuple(container.split(".")) if sep else tuple(container.split(".")[:-1])
    matches: dict[str, tuple[int, bool]] = {}
    for rel in test_files:
        if rel not in candidate_blobs or not rel.endswith(".py"):
            continue
        if container.endswith(".py"):
            if _same_file(container, rel):
                matches[rel] = (0, False)
        elif (remaining := _strip_matching_module_prefix(owners, rel)) is not None:
            length = len(owners) - len(remaining)
            matches[rel] = (length, length == len(_python_module_parts(rel)))
    if matches:
        best = max(matches.values())
        paths = [path for path, score in matches.items() if score == best]
        return paths[0] if len(paths) == 1 else None
    if sep:
        go_pkg_files: list[str] = []
        for rel in test_files:
            if rel not in candidate_blobs:
                continue
            if _same_file(container, rel):
                return rel
            if rel.endswith("_test.go") and go_modules:
                directory = str(PurePosixPath(rel).parent)
                norm_dir = "" if directory in ("", ".") else directory
                best_root = ""
                best_mod: str | None = None
                for mod_root, mod_path in go_modules.items():
                    if (mod_root == "" or norm_dir == mod_root or norm_dir.startswith(mod_root + "/")) and (
                        best_mod is None or len(mod_root) > len(best_root)
                    ):
                        best_root, best_mod = mod_root, mod_path
                if best_mod is not None:
                    rel_pkg = norm_dir[len(best_root) :].lstrip("/") if best_root else norm_dir
                    pkg = f"{best_mod}/{rel_pkg}" if rel_pkg else best_mod
                    if container == pkg:
                        go_pkg_files.append(rel)
        if go_pkg_files:
            go_test_name = strip_test_parameters(raw_rest).split("/", 1)[0].strip()
            if go_test_name:
                for rel in go_pkg_files:
                    text = candidate_blobs[rel].decode("utf-8", errors="replace")
                    if go_test_name in declared_test_names(rel, text):
                        return rel
            if len(go_pkg_files) == 1 and not go_test_name:
                return go_pkg_files[0]
            return None
        return None
    return None


def matches_superseded(
    entry: SupersededTest,
    test_id: str,
    *,
    go_modules: Mapping[str, str] | None = None,
) -> bool:
    """True when runner ``test_id`` matches ``entry`` (including Go root/subpackage/subtests, pytest/unittest, JS/Ruby)."""
    file_path = entry.file.strip()
    test_name = entry.test.strip()
    if not file_path or not test_name:
        return False
    if file_path.endswith(".py"):
        return _match_python_test_id(file_path, test_name, test_id)
    clean_id = strip_test_parameters(test_id)
    if "::" in clean_id:
        container, rest = clean_id.split("::", 1)
        if file_path.endswith(".go"):
            directory = str(PurePosixPath(file_path).parent)
            norm_dir = "" if directory in ("", ".") else directory
            expected_pkgs: set[str] = {norm_dir or "."}
            module_resolved = False
            if go_modules:
                best_root = ""
                best_mod: str | None = None
                for mod_root, mod_path in go_modules.items():
                    if (mod_root == "" or norm_dir == mod_root or norm_dir.startswith(mod_root + "/")) and (
                        best_mod is None or len(mod_root) > len(best_root)
                    ):
                        best_root, best_mod = mod_root, mod_path
                if best_mod is not None:
                    module_resolved = True
                    rel_pkg = norm_dir[len(best_root) :].lstrip("/") if best_root else norm_dir
                    expected_pkgs = {f"{best_mod}/{rel_pkg}" if rel_pkg else best_mod}
            if norm_dir and not module_resolved:
                dir_match = container in expected_pkgs or container.endswith("/" + norm_dir)
            else:
                dir_match = container in expected_pkgs
            if not dir_match:
                return False
            return rest == test_name or rest.startswith(test_name + "/")
        if not _same_file(container, file_path):
            return False
        own = _own_names(rest)
        if test_name in own or rest == test_name:
            return True
        return bool(file_path.endswith("_spec.rb") and rest.endswith(" " + test_name))
    return False


def _matches_any_superseded(
    superseded: Sequence[SupersededTest],
    test_id: str,
    *,
    go_modules: Mapping[str, str] | None = None,
) -> bool:
    return any(matches_superseded(entry, test_id, go_modules=go_modules) for entry in superseded)


def _match_guard_test(guard_name: str, test_ids: Sequence[str]) -> list[str]:
    # Plans also use "file: title" for a runner's "file::title".
    file, delimiter, title = guard_name.partition(": ")
    if delimiter and "::" not in file and PurePosixPath(file).suffix:
        return [tid for tid in test_ids if tid in (guard_name, f"{file}::{title}")]
    # Pytest node IDs use paths and ::, JUnit combines the module and class in classname.
    path, sep, selector = guard_name.partition("::")
    if path.endswith(".py"):
        module = ".".join(_python_module_parts(path))
        if not sep:
            return [tid for tid in test_ids if tid.startswith((path + "::", module + "::", module + "."))]
        owner, _, method = selector.rpartition("::")
        container = module + ("." + owner.replace("::", ".") if owner else "")
        aliases = (guard_name, f"{container}::{method}")
        return [tid for tid in test_ids if tid in aliases or strip_test_parameters(tid) in aliases]
    matched: list[str] = []
    for tid in test_ids:
        clean = strip_test_parameters(tid)
        if _names_guard(clean, guard_name) or _names_guard(tid, guard_name):
            matched.append(tid)
    return matched


def _expand_python_aliases(names: Sequence[str]) -> set[str]:
    expanded: set[str] = set()
    for name in names:
        expanded.add(name)
        if "::" in name:
            container, rest = name.split("::", 1)
            if (
                not container.endswith(".py")
                and _DOTTED_RE.fullmatch(container)
                and _DOTTED_RE.fullmatch(rest.replace("::", "."))
            ):
                expanded.add(f"{container}.{rest.replace('::', '.')}")
        elif "." in name and _DOTTED_RE.fullmatch(name):
            container, method = name.rsplit(".", 1)
            expanded.add(f"{container}::{method}")
    return expanded


def _gap_id(kind: str, path: str, blob_sha256: str, line: int, detail: str) -> str:
    payload = f"{kind}:{path}:{blob_sha256}:{line}:{detail}".encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def build_surviving_mutant_map(
    mutants: Sequence[MutantRecord] = (),
    uncovered_hunks: Sequence[UncoveredHunk] = (),
    *,
    file_blobs: Mapping[str, bytes] | None = None,
) -> SurvivingMutantMap:
    """Build deterministic source-pinned ``(file, blob_sha256, line)`` gap map for read-only QA."""
    blobs = file_blobs or {}

    def _sha(path: str, provided: str) -> str:
        if provided:
            return provided
        raw = blobs.get(path)
        return hashlib.sha256(raw).hexdigest() if raw is not None else ""

    gaps: list[GapItem] = []
    killed = survived = timeout = not_run = 0
    for mut in mutants:
        if mut.outcome == "killed":
            killed += 1
        elif mut.outcome == "survived":
            survived += 1
            sha = _sha(mut.path, mut.blob_sha256)
            detail = f"{mut.operator}: `{mut.before}` -> `{mut.after}`"
            gaps.append(
                GapItem(
                    gap_id=_gap_id("surviving_mutant", mut.path, sha, mut.line, detail),
                    kind="surviving_mutant",
                    path=mut.path,
                    blob_sha256=sha,
                    line=mut.line,
                    detail=detail,
                )
            )
        elif mut.outcome == "timeout":
            timeout += 1
        else:
            not_run += 1

    for hunk in uncovered_hunks:
        if not hunk.uncovered_lines:
            continue
        sha = _sha(hunk.path, hunk.blob_sha256)
        first_line = min(hunk.uncovered_lines)
        lines_text = ",".join(str(n) for n in sorted(hunk.uncovered_lines))
        detail = f"uncovered changed lines {lines_text} (hunk {hunk.start}-{hunk.end})"
        gaps.append(
            GapItem(
                gap_id=_gap_id("uncovered_hunk", hunk.path, sha, first_line, detail),
                kind="uncovered_hunk",
                path=hunk.path,
                blob_sha256=sha,
                line=first_line,
                detail=detail,
            )
        )

    gaps.sort(key=lambda item: (item.path, item.line, item.kind, item.gap_id))
    return SurvivingMutantMap(
        gaps=tuple(gaps),
        killed_count=killed,
        survived_count=survived,
        timeout_count=timeout,
        not_run_count=not_run,
    )


def stable_baseline_failures(
    base: CommandReceipt | None,
    original: CommandReceipt | None,
    regression: CommandReceipt | None,
    candidate: CommandReceipt,
) -> bool:
    """Only new regression tests may flip from failing to passing in the four runs."""
    if not candidate.results:
        return False
    suites = []
    for run in (base, original, regression, candidate):
        if not run or not run.completed or run.command != candidate.command or run.exit_code != 1:
            return False
        results = run.results
        if not results or not results.complete or results.aborted or results.collection_errors or not results.failed:
            return False
        passed, failed, skipped = set(results.passed), set(results.failed), set(results.skipped)
        for name in candidate.results.failed:
            message = results.failure_messages.get(name)
            if not message or message != candidate.results.failure_messages.get(name):
                return False
        if passed & failed or skipped & (passed | failed):
            return False
        suites.append((passed, failed, skipped))
    (green, red, ignored), preserved, (before, broken, skipped_before), (after, remaining, skipped_after) = suites
    fixed = broken - red
    return (
        preserved == (green, red, ignored)
        and red == remaining <= broken
        and bool(fixed)
        and green <= before
        and before | fixed == after
        and ignored <= skipped_before == skipped_after
    )


def judge_proof(
    *,
    changes: Mapping[str, str],
    candidate_receipt: CommandReceipt | None = None,
    base_with_candidate_tests_receipt: CommandReceipt | None = None,
    effective_base_receipt: CommandReceipt | None = None,
    candidate_with_base_tests_receipt: CommandReceipt | None = None,
    superseded: Sequence[SupersededTest] = (),
    guards: Sequence[GuardCriterion] = (),
    guard_command_receipts: Mapping[str, tuple[CommandReceipt, CommandReceipt]] | None = None,
    acceptance_command_receipts: Mapping[str, CommandReceipt] | None = None,
    guard_only: bool = False,
    allow_import_seam: bool = True,
    effective_base_texts: Mapping[str, str] | None = None,
    effective_base_paths: Collection[str] | None = None,
    observed_test_files: frozenset[str] = frozenset(),
    mutants: Sequence[MutantRecord] = (),
    uncovered_hunks: Sequence[UncoveredHunk] = (),
    candidate_blobs: Mapping[str, bytes] | None = None,
    roots: frozenset[str] = frozenset(),
) -> ProofVerdict:
    """Compute the unified deterministic verdict across code, refactor, doc, and mixed diffs."""
    diff: DiffClassification = classify_diff(changes, roots=roots, known_test_files=observed_test_files)
    gap_map = build_surviving_mutant_map(mutants, uncovered_hunks, file_blobs=candidate_blobs)

    if diff.kind == "empty":
        return ProofVerdict(
            status="UNVERIFIED",
            diff_kind="empty",
            guard_only=guard_only,
            unverified=("no changed files found against effective base",),
            gap_map=gap_map,
        )

    has_explicit_checks = bool(guard_only or guards or guard_command_receipts or acceptance_command_receipts)
    if diff.kind == "docs_only" and not has_explicit_checks and candidate_receipt is None:
        return ProofVerdict(
            status="DOCS_ONLY",
            diff_kind="docs_only",
            guard_only=guard_only,
            notes=("documentation-only diff; route directly to read-only factual review without code test demands",),
            doc_files=diff.doc_files,
            gap_map=gap_map,
        )

    failures: list[str] = []
    unverified: list[str] = []
    notes: list[str] = []
    fail_to_pass: list[str] = []
    pass_to_pass: list[str] = []
    superseded_matched: list[str] = []
    regressed: list[str] = []
    lost: list[str] = []

    if diff.kind == "mixed":
        notes.append(
            f"mixed diff: deterministic proof covers {len(diff.code_files)} code file(s); "
            f"{len(diff.doc_files)} doc file(s) routed to read-only factual review"
        )

    # Validate supersedes fail-closed: always run structural/guard checks and require effective_base_texts to waive tests.
    effective_superseded: Sequence[SupersededTest] = superseded
    if superseded:
        if effective_base_texts is None:
            failures.extend(_validate_supersedes_structural(superseded, guards=guards))
            unverified.append(
                "supersedes declarations require effective_base_texts to verify original test definitions"
            )
            effective_superseded = ()
        else:
            original = (
                effective_base_receipt.results if effective_base_receipt and effective_base_receipt.completed else None
            )
            sup_errors = validate_supersedes(
                superseded,
                effective_base_texts,
                guards=guards,
                base_ids=(*original.passed, *original.failed, *original.skipped)
                if original and original.complete
                else (),
            )
            failures.extend(sup_errors)

    stable_failures = False
    # 1. Candidate run check (must complete, pass, and have complete attribution if per-test results were reported).
    if candidate_receipt is None:
        if diff.kind != "docs_only" or any(g.test_name is not None for g in guards):
            unverified.append("candidate test run receipt is missing")
    elif not candidate_receipt.completed:
        unverified.append(f"candidate test run did not complete ({candidate_receipt.error or 'timeout'})")
    elif candidate_receipt.exit_code != 0:
        cand_failed = (
            list(candidate_receipt.results.failed)
            if candidate_receipt.results is not None and candidate_receipt.results.failed
            else []
        )
        cand_coll = (
            list(candidate_receipt.results.collection_errors)
            if candidate_receipt.results is not None and candidate_receipt.results.collection_errors
            else []
        )
        docs_only_preexisting_only = (
            diff.kind == "docs_only"
            and effective_base_receipt is not None
            and effective_base_receipt.completed
            and effective_base_receipt.exit_code != 0
            and effective_base_receipt.results is not None
            and candidate_receipt.results is not None
            and effective_base_receipt.results.complete
            and candidate_receipt.results.complete
            and bool(cand_failed)
            and not cand_coll
            and set(cand_failed) <= set(effective_base_receipt.results.failed)
            and set(effective_base_receipt.results.passed) <= set(candidate_receipt.results.passed)
        )
        stable_failures = (
            not guard_only
            and diff.kind != "docs_only"
            and stable_baseline_failures(
                effective_base_receipt,
                candidate_with_base_tests_receipt,
                base_with_candidate_tests_receipt,
                candidate_receipt,
            )
        )
        if stable_failures:
            notes.append(f"Pre-existing failures in all four replays: {', '.join(cand_failed)}")
        elif docs_only_preexisting_only:
            notes.append(
                f"documentation-only diff: {len(cand_failed)} pre-existing base test failure(s) unchanged; "
                "zero regressions"
            )
        elif cand_failed:
            failures.append(f"candidate tests failed: {', '.join(cand_failed[:10])}")
        elif cand_coll:
            tail_hint = " ".join((candidate_receipt.tail or "").strip().split())[-400:]
            msg = f"candidate test collection/build failed ({candidate_receipt.command}): {', '.join(cand_coll[:5])}"
            if tail_hint:
                msg += f" | output: {tail_hint}"
            failures.append(msg)
        else:
            tail_hint = " ".join((candidate_receipt.tail or "").strip().split())[-500:]
            msg = f"candidate test command failed with exit code {candidate_receipt.exit_code} ({candidate_receipt.command})"
            if tail_hint:
                msg += f" | output: {tail_hint}"
            failures.append(msg)
    elif candidate_receipt.results is not None and not candidate_receipt.results.complete:
        unverified.append("candidate test run reported incomplete per-test attribution")

    for command, receipt in (acceptance_command_receipts or {}).items():
        if not receipt.completed:
            unverified.append(f"acceptance check `{command}` did not finish cleanly ({receipt.error or 'timeout'})")
        elif receipt.exit_code != 0:
            tail = " ".join(receipt.tail.split())[-400:]
            failures.append(f"acceptance check `{command}` failed (exit {receipt.exit_code}): {tail}")
        else:
            notes.append(f"acceptance check passed: {command}")

    # 2. Evaluate declared guard criteria (for BOTH guard-only refactors AND code diffs with attached guards).
    cmd_receipts = guard_command_receipts or {}
    if guard_only and not guards and not cmd_receipts:
        unverified.append("guard-only refactor has no declared guard tests or guard commands")
    for guard in guards:
        if guard.command is None and guard.test_name is None:
            unverified.append(f"guard {guard.criterion_id} specifies neither test_name nor command")
            continue
        if guard.command is not None:
            pair = cmd_receipts.get(guard.command)
            if pair is None:
                unverified.append(f"guard {guard.criterion_id} command `{guard.command}` was not executed")
            else:
                on_base, on_cand = pair
                if not on_base.completed or not on_cand.completed:
                    unverified.append(f"guard {guard.criterion_id} command `{guard.command}` did not finish cleanly")
                elif on_base.exit_code != 0:
                    failures.append(
                        f"guard {guard.criterion_id} command `{guard.command}` fails on effective base "
                        f"(exit {on_base.exit_code}); a guard must already pass on base"
                    )
                elif on_cand.exit_code != 0:
                    failures.append(
                        f"guard {guard.criterion_id} command `{guard.command}` passes on effective base "
                        f"but fails on candidate (exit {on_cand.exit_code})"
                    )
                else:
                    pass_to_pass.append(f"cmd:{guard.command}")
        if guard.test_name is not None:
            base_res = (
                effective_base_receipt.results if effective_base_receipt and effective_base_receipt.completed else None
            )
            cand_res = candidate_receipt.results if candidate_receipt and candidate_receipt.completed else None
            if base_res is None or not base_res.complete or cand_res is None or not cand_res.complete:
                unverified.append(f"guard {guard.criterion_id} ({guard.test_name}) lacks complete per-test results")
            else:
                base_hits = base_res.guard_hits(guard.test_name, base_res.passed)
                cand_hits = cand_res.guard_hits(guard.test_name, cand_res.passed)
                if not base_hits or base_res.guard_hits(guard.test_name, (*base_res.failed, *base_res.skipped)):
                    failures.append(f"guard {guard.criterion_id} ({guard.test_name}) did not pass on effective base")
                elif not set(base_hits).issubset(cand_hits) or cand_res.guard_hits(
                    guard.test_name, (*cand_res.failed, *cand_res.skipped)
                ):
                    failures.append(
                        f"guard {guard.criterion_id} ({guard.test_name}) passed on effective base but not on candidate"
                    )
                else:
                    pass_to_pass.extend(cand_hits)

    # Also enforce any standalone guard_command_receipts passed without an explicit GuardCriterion object.
    declared_guard_cmds = {g.command for g in guards if g.command is not None}
    for cmd_key, (on_base, on_cand) in sorted(cmd_receipts.items()):
        if cmd_key in declared_guard_cmds:
            continue
        if not on_base.completed or not on_cand.completed:
            unverified.append(f"guard command `{cmd_key}` did not finish cleanly")
        elif on_base.exit_code != 0:
            failures.append(
                f"guard command `{cmd_key}` fails on effective base (exit {on_base.exit_code}); "
                "a guard must already pass on base"
            )
        elif on_cand.exit_code != 0:
            failures.append(
                f"guard command `{cmd_key}` passes on effective base but fails on candidate (exit {on_cand.exit_code})"
            )
        else:
            pass_to_pass.append(f"cmd:{cmd_key}")

    unloadable_repaired_all: list[str] = []
    unloadable_repaired_orig: list[str] = []
    if guard_only:
        notes.append("behavior-preserving refactor verified pass-to-pass without fabricating failing-on-base tests")
    elif diff.kind == "docs_only":
        notes.append(
            "documentation-only diff; existing suite and declared checks verified without new code test demands"
        )
    else:
        unloadable_repaired_all, unloadable_repaired_orig = _unloadable_base_repaired_tests(
            diff,
            changes,
            effective_base_texts=effective_base_texts,
            candidate_blobs=candidate_blobs,
            candidate_receipt=candidate_receipt,
            effective_base_receipt=effective_base_receipt,
            candidate_with_base_tests_receipt=candidate_with_base_tests_receipt,
        )
        # Behavior-changing code/mixed diff requires fail-to-pass proof on base_with_candidate_tests.
        if base_with_candidate_tests_receipt is None:
            unverified.append("base_with_candidate_tests replay receipt is missing")
        elif not base_with_candidate_tests_receipt.completed:
            unverified.append(
                f"base_with_candidate_tests replay did not complete "
                f"({base_with_candidate_tests_receipt.error or 'timeout'})"
            )
        elif (
            candidate_receipt is not None
            and candidate_receipt.completed
            and (candidate_receipt.exit_code == 0 or stable_failures)
        ):
            base_t_res = base_with_candidate_tests_receipt.results
            cand_res = candidate_receipt.results
            base_has_structured_collection_errors = (
                base_t_res is not None and not base_t_res.complete and bool(base_t_res.collection_errors)
            )
            if (
                base_t_res is not None
                and cand_res is not None
                and (base_t_res.complete or base_has_structured_collection_errors)
                and cand_res.complete
            ):
                cand_passed = set(cand_res.passed)
                base_failed = set(base_t_res.failed)
                base_passed = set(base_t_res.passed)
                base_uncollected = set(base_t_res.collection_errors)
                eb_res_f2p = (
                    effective_base_receipt.results
                    if (effective_base_receipt is not None and effective_base_receipt.completed)
                    else None
                )
                eb_passed_aliases = _expand_python_aliases(eb_res_f2p.passed) if eb_res_f2p is not None else set()
                eb_uncollected = set(eb_res_f2p.collection_errors) if eb_res_f2p is not None else set()
                new_base_uncollected = base_uncollected - eb_uncollected
                # Direct fail-to-pass: failed on effective base with candidate tests, passes on candidate.
                for tid in sorted(cand_passed):
                    if tid in base_failed or (base_failed and bool(_expand_python_aliases([tid]) & base_failed)):
                        fail_to_pass.append(tid)
                # Import-seam / unloadable credit: strictly requires `allow_import_seam=True`, NEW
                # collection errors attributable to the credited candidate test files/packages, and
                # causal reference to candidate-added product modules/symbols when blobs or output
                # diagnostics are available (never crediting unrelated files or vacuous tests).
                new_cand_passed = [
                    tid
                    for tid in sorted(cand_passed - base_passed)
                    if tid not in eb_passed_aliases
                    and not (eb_passed_aliases and bool(_expand_python_aliases([tid]) & eb_passed_aliases))
                ]
                if not fail_to_pass and allow_import_seam and new_base_uncollected and new_cand_passed:
                    combined_go_texts: dict[str, str] = dict(effective_base_texts or {})
                    if candidate_blobs is not None:
                        for rel_path, blob in candidate_blobs.items():
                            if rel_path == "go.mod" or rel_path.endswith("/go.mod"):
                                combined_go_texts[rel_path] = blob.decode("utf-8", errors="replace")
                    seam_go_modules = _parse_go_modules(combined_go_texts)
                    product_seam_names = _product_seam_identifiers(
                        diff.product_files, candidate_blobs, effective_base_texts
                    )
                    base_tail = base_with_candidate_tests_receipt.tail or ""
                    err_diags = base_t_res.collection_diagnostics or {}
                    suite_wide_errs = [err for err in new_base_uncollected if _is_suite_wide_collection_error(err)]
                    seam_tokens_cache: dict[str, set[str]] = {}
                    known_test_files = set(diff.test_files)
                    if candidate_blobs is not None:
                        known_test_files.update(
                            rel for rel in candidate_blobs if classify_diff({rel: "modified"}, roots=roots).test_files
                        )

                    attributed_seam_tests: list[str] = []
                    for tid in new_cand_passed:
                        matched_errs = [err for err in new_base_uncollected if _collection_error_matches_test(err, tid)]
                        used_suite_wide = False
                        blob_path = (
                            _resolve_test_blob_path(tid, candidate_blobs, diff.test_files, seam_go_modules)
                            if candidate_blobs is not None
                            else None
                        )
                        if not matched_errs:
                            if not suite_wide_errs:
                                continue
                            if candidate_blobs is not None and blob_path is None:
                                continue
                            matched_errs = suite_wide_errs
                            used_suite_wide = True

                        # Scope diagnostics strictly to matched error(s); never fall back to shared
                        # base_tail when collection_diagnostics is populated for any error in this replay.
                        if err_diags:
                            diag_text = "\n".join(
                                err_diags.get(e, "").strip() for e in matched_errs if err_diags.get(e)
                            ).strip()
                        else:
                            diag_text = base_tail

                        causal_seam_names = product_seam_names
                        if diag_text.strip():
                            if _SEAM_SYNTAX_ERROR_RE.search(diag_text) and not _missing_names_from_output(diag_text):
                                continue
                            missing_in_diag = _missing_names_from_output(diag_text)
                            causal_seam_names = missing_in_diag & product_seam_names
                            if not causal_seam_names:
                                continue
                            if used_suite_wide and blob_path is not None:
                                cited_files = _diag_referenced_files(diag_text)
                                cited_test_files = [
                                    rf
                                    for rf in cited_files
                                    if any(_same_file(tf, rf) for tf in known_test_files)
                                    or classify_diff({rf: "modified"}, roots=roots).test_files
                                ]
                                if cited_test_files and not any(_same_file(blob_path, rf) for rf in cited_test_files):
                                    continue
                        elif candidate_blobs is not None:
                            # Real replays with candidate_blobs fail closed when diagnostic output is absent.
                            continue

                        if candidate_blobs is not None and causal_seam_names:
                            if blob_path is None:
                                if any(tf in candidate_blobs for tf in diff.test_files):
                                    continue
                            else:
                                test_words = seam_tokens_cache.get(blob_path)
                                if test_words is None:
                                    raw_test_text = candidate_blobs[blob_path].decode("utf-8", errors="replace")
                                    test_words = _seam_tokens(_strip_comments_for_seam(raw_test_text, blob_path))
                                    seam_tokens_cache[blob_path] = test_words
                                if not (test_words & causal_seam_names):
                                    continue
                        attributed_seam_tests.append(tid)
                    if attributed_seam_tests:
                        fail_to_pass.extend(attributed_seam_tests)
                        notes.append(
                            "feature import-seam credit: new tests could not collect on base and pass on candidate"
                        )
                if not fail_to_pass:
                    support_files = _test_support_only_files(
                        diff,
                        changes,
                        eb_res_f2p,
                        cand_res,
                        effective_base_texts=effective_base_texts,
                        candidate_blobs=candidate_blobs,
                    )
                    if support_files and eb_res_f2p is not None:
                        eb_ran_failed = set(eb_res_f2p.failed) - set(eb_res_f2p.collection_errors)
                        support_flipped = [
                            tid
                            for tid in sorted(cand_passed)
                            if tid in eb_ran_failed
                            or (eb_ran_failed and bool(_expand_python_aliases([tid]) & eb_ran_failed))
                        ]
                        if support_flipped:
                            fail_to_pass.extend(support_flipped)
                            notes.append(
                                "test-support-only repair ("
                                + ", ".join(support_files[:5])
                                + "): changed support files define no tests and existing failing tests now pass"
                            )
                if not fail_to_pass and unloadable_repaired_all:
                    fail_to_pass.extend(unloadable_repaired_all)
                    notes.append(
                        "unloadable-base product repair: previously blocked original tests now load and pass: "
                        + ", ".join(unloadable_repaired_orig[:20])
                    )
                if not fail_to_pass:
                    if new_base_uncollected and not allow_import_seam:
                        failures.append(
                            "the candidate's tests failed to collect on the unfixed effective base "
                            "(import-seam credit disabled)"
                        )
                    elif new_base_uncollected:
                        failures.append(
                            "the candidate's tests failed to collect on the unfixed effective base "
                            "without attributable new product-seam tests"
                        )
                    else:
                        failures.append(
                            "the candidate's tests pass on the unfixed effective base (no fail-to-pass proof)"
                        )
            elif base_t_res is not None and not base_t_res.complete:
                unverified.append("base_with_candidate_tests replay reported incomplete per-test attribution")
            elif base_t_res is None and cand_res is not None:
                # Per-test runner produced structured results on candidate but none on base (e.g. pre-JSON load crash).
                if base_with_candidate_tests_receipt.exit_code == 0:
                    failures.append("the candidate's tests pass on the unfixed effective base (exit 0)")
                else:
                    unverified.append("base_with_candidate_tests replay failed to produce structured per-test results")
            elif cand_res is None and base_t_res is not None:
                # Per-test runner produced structured results on base but none on candidate (missing sidecar/report).
                unverified.append("candidate replay failed to produce structured per-test results")
            elif cand_res is None:
                # Exit-code-only fallback when runner cannot report per-test results on either tree.
                if base_with_candidate_tests_receipt.exit_code == 0:
                    failures.append("the candidate's tests pass on the unfixed effective base (exit 0)")
                else:
                    fail_to_pass.append("suite:exit_fail_to_pass")

    # 3. Original-test preservation on candidate_with_base_tests (with approved supersedes).
    if effective_base_receipt is not None and candidate_with_base_tests_receipt is not None:
        if not effective_base_receipt.completed or not candidate_with_base_tests_receipt.completed:
            unverified.append("original-test preservation replay did not complete")
        else:
            eb_res = effective_base_receipt.results
            cb_res = candidate_with_base_tests_receipt.results
            unloadable_preservation_ok = bool(
                unloadable_repaired_orig
                and eb_res is not None
                and cb_res is not None
                and cb_res.complete
                and not cb_res.collection_errors
            )
            if (
                eb_res is not None
                and cb_res is not None
                and cb_res.complete
                and (eb_res.complete or unloadable_preservation_ok)
            ):
                eb_passed = set(eb_res.passed)
                cb_failed = set(cb_res.failed)
                cb_passed_aliases = _expand_python_aliases(cb_res.passed)
                cb_failed_aliases = _expand_python_aliases(cb_res.failed)

                # Also check candidate's own suite for deleted/renamed/skipped original tests!
                cand_res = candidate_receipt.results if candidate_receipt and candidate_receipt.completed else None
                cand_passed_aliases = (
                    _expand_python_aliases(cand_res.passed)
                    if cand_res is not None and cand_res.complete
                    else cb_passed_aliases
                )

                go_modules = _parse_go_modules(effective_base_texts)
                pass_to_pass_seen: set[str] = set(pass_to_pass)
                superseded_matched_seen: set[str] = set(superseded_matched)
                superseded_failed: list[str] = []
                superseded_failed_seen: set[str] = set()
                regressed_seen: set[str] = set(regressed)
                for orig_test in sorted(eb_passed):
                    in_cb_pass = orig_test in cb_passed_aliases
                    in_cand_pass = orig_test in cand_passed_aliases
                    if in_cb_pass and in_cand_pass:
                        if orig_test not in pass_to_pass_seen:
                            pass_to_pass_seen.add(orig_test)
                            pass_to_pass.append(orig_test)
                        continue
                    orig_aliases = _expand_python_aliases([orig_test])
                    if not in_cb_pass:
                        in_cb_pass = bool(orig_aliases & cb_passed_aliases)
                    if not in_cand_pass:
                        in_cand_pass = bool(orig_aliases & cand_passed_aliases)
                    if in_cb_pass and in_cand_pass:
                        if orig_test not in pass_to_pass_seen:
                            pass_to_pass_seen.add(orig_test)
                            pass_to_pass.append(orig_test)
                        continue
                    in_cb_fail = orig_test in cb_failed_aliases or bool(orig_aliases & cb_failed_aliases)
                    if _matches_any_superseded(effective_superseded, orig_test, go_modules=go_modules):
                        if orig_test not in superseded_matched_seen:
                            superseded_matched_seen.add(orig_test)
                            superseded_matched.append(orig_test)
                        if (in_cb_fail or orig_test in cb_failed) and orig_test not in superseded_failed_seen:
                            superseded_failed_seen.add(orig_test)
                            superseded_failed.append(orig_test)
                        continue
                    if in_cb_fail or orig_test in cb_failed:
                        if orig_test not in regressed_seen:
                            regressed_seen.add(orig_test)
                            regressed.append(orig_test)
                    else:
                        lost.append(orig_test)

                # Any brand-new failure in candidate_with_base_tests not failing on effective base and not superseded.
                eb_failed = set(eb_res.failed)
                for failed_test in sorted(cb_failed - eb_failed - eb_passed):
                    if _matches_any_superseded(effective_superseded, failed_test, go_modules=go_modules):
                        if failed_test not in superseded_matched_seen:
                            superseded_matched_seen.add(failed_test)
                            superseded_matched.append(failed_test)
                        if failed_test not in superseded_failed_seen:
                            superseded_failed_seen.add(failed_test)
                            superseded_failed.append(failed_test)
                    elif failed_test not in regressed_seen:
                        regressed_seen.add(failed_test)
                        regressed.append(failed_test)

                if regressed:
                    failures.append(f"original tests regressed on candidate: {', '.join(regressed[:20])}")
                if lost:
                    failures.append(f"original tests lost (removed, renamed, or skipped): {', '.join(lost[:20])}")
                new_cb_collection_errors = sorted(set(cb_res.collection_errors) - set(eb_res.collection_errors))
                if new_cb_collection_errors:
                    failures.append(
                        f"original test suite had new collection/load errors on candidate: "
                        f"{', '.join(new_cb_collection_errors[:20])}"
                    )
                elif (
                    effective_base_receipt.exit_code == 0
                    and candidate_with_base_tests_receipt.exit_code != 0
                    and not superseded_failed
                    and not regressed
                    and not lost
                ):
                    failures.append(
                        f"original test suite exited nonzero ({candidate_with_base_tests_receipt.exit_code}) "
                        f"on candidate without superseded or attributed test failures"
                    )
            elif (
                changes.get("go.mod") == "added"
                and not guard_only
                and effective_base_paths is not None
                and not any(
                    path.endswith(".go")
                    or PurePosixPath(path).name in ("go.mod", "go.work")
                    or is_test_path(path, roots)
                    for path in effective_base_paths
                )
                and effective_base_receipt.exit_code == 1
                and eb_res is not None
                and not eb_res.aborted
                and eb_res.collection_errors == ("./...::[build failed]",)
                and "does not contain main module" in eb_res.collection_diagnostics.get("./...::[build failed]", "")
                and not (eb_res.passed or eb_res.failed or eb_res.skipped)
                and candidate_with_base_tests_receipt.exit_code == 0
                and cb_res == SuiteResults()
            ):
                notes.append("First Go module: no original tests on disk or in the original-test replay.")
            else:
                # Without complete per-test results, supersedes CANNOT waive a failing original suite!
                if superseded and candidate_with_base_tests_receipt.exit_code != 0:
                    failures.append(
                        "original tests failed and runner reported incomplete per-test results; "
                        "supersedes requires complete per-test attribution"
                    )
                elif effective_base_receipt.exit_code == 0 and candidate_with_base_tests_receipt.exit_code != 0:
                    failures.append(
                        f"original test suite passed on effective base and failed on candidate "
                        f"(exit {candidate_with_base_tests_receipt.exit_code})"
                    )
                elif (eb_res is not None and not eb_res.complete) or (cb_res is not None and not cb_res.complete):
                    unverified.append("original-test preservation replay reported incomplete per-test attribution")

    status: VerdictStatus
    if failures:
        status = "FAIL"
    elif unverified:
        status = "UNVERIFIED"
    elif diff.kind == "docs_only" and not has_explicit_checks:
        status = "DOCS_ONLY"
    else:
        status = "PASS"

    return ProofVerdict(
        status=status,
        diff_kind=diff.kind,
        guard_only=guard_only,
        fail_to_pass=tuple(dict.fromkeys(fail_to_pass)),
        pass_to_pass=tuple(dict.fromkeys(pass_to_pass)),
        superseded_matched=tuple(dict.fromkeys(superseded_matched)),
        regressed_tests=tuple(regressed),
        lost_tests=tuple(lost),
        failures=tuple(failures),
        unverified=tuple(unverified),
        notes=tuple(notes),
        doc_files=diff.doc_files,
        gap_map=gap_map,
    )
