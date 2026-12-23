"""Language taxonomy, test-path detection, and file-type-aware diff classification.

Pure stdlib module with zero legacy ``tools/`` imports. Consolidates the single
language table from ``tools/autocode_project_kinds.py`` together with file-type
diff routing (``empty`` / ``docs_only`` / ``mixed`` / ``code``) so pure documentation
diffs never trigger fabricated code-test demands.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

DiffKind = Literal["empty", "docs_only", "mixed", "code"]

# Pure documentation / prose suffixes. Config, scripts, and data fixtures (.json, .yaml,
# .toml, .sh, .txt) are intentionally excluded so product-loaded files still run tests.
DOC_SUFFIXES: frozenset[str] = frozenset({".md", ".markdown", ".mdx", ".rst", ".adoc", ".asciidoc"})

TEST_DIRS: frozenset[str] = frozenset({"tests", "__tests__", "__snapshots__", "testdata", "test_data"})
ROOT_TEST_DIRS: frozenset[str] = frozenset({"test", "spec", "t"})

GRADLE_FILES: tuple[str, ...] = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
_JVM_BUILD_DIRS: dict[str, tuple[str, ...]] = {
    "target": ("pom.xml",),
    "build": GRADLE_FILES,
    ".gradle": GRADLE_FILES,
}
_CMAKE_BUILD_DIRS: dict[str, tuple[str, ...]] = {"build": ("CMakeLists.txt",)}
PHPUNIT_CONFIGS: tuple[str, ...] = ("phpunit.xml", "phpunit.xml.dist", "phpunit.dist.xml")
_PHPUNIT_ROOTS: tuple[str, ...] = (*PHPUNIT_CONFIGS, "composer.json")
PERL_ROOTS: tuple[str, ...] = ("cpanfile", "Makefile.PL", "Build.PL")


def _xunit(suffix: str) -> tuple[str, ...]:
    return (rf".*Tests?\.{suffix}", rf"Test[A-Z_]\w*\.{suffix}")


@dataclass(frozen=True, slots=True)
class Language:
    """Single-source language specification for test detection, runners, manifests, and byproducts."""

    name: str
    suffixes: tuple[str, ...]
    test_names: tuple[str, ...] = ()
    root_test_names: tuple[str, ...] = ()
    support_names: tuple[str, ...] = ()
    collected: str | None = None
    targets: str | None = None
    shown: str = ""
    runners: tuple[str, ...] = ()
    per_test: tuple[str, ...] = ()
    manifests: tuple[str, ...] = ()
    lockfiles: dict[str, str] = field(default_factory=dict)
    run_files: dict[str, tuple[str, ...]] = field(default_factory=dict)
    cache_dirs: tuple[str, ...] = ()
    bytecode_suffixes: tuple[str, ...] = ()
    test_prerequisites: tuple[str, ...] = ()
    build_dirs: dict[str, tuple[str, ...]] = field(default_factory=dict)


LANGUAGES: tuple[Language, ...] = (
    Language(
        "python",
        (".py", ".pyi"),
        test_names=(r"tests\.py", r"test_.*\.py", r".*_tests?\.py"),
        root_test_names=(r"test\.py",),
        support_names=(r"conftest\.py",),
        collected=r"(test_.*|.*_test)\.py",
        targets=r"(tests|test_.*|.*_tests?)\.py",
        shown="Python",
        runners=("pytest", "unittest"),
        per_test=("pytest", "unittest"),
        manifests=("pyproject.toml", "setup.py", "setup.cfg"),
        lockfiles={"uv.lock": "pyproject.toml", "poetry.lock": "pyproject.toml", "pdm.lock": "pyproject.toml"},
        cache_dirs=("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"),
        bytecode_suffixes=(".pyc", ".pyo"),
    ),
    Language(
        "go",
        (".go",),
        test_names=(r".*_test\.go",),
        collected=r".*_test\.go",
        shown="Go",
        runners=("go",),
        per_test=("go",),
        manifests=("go.mod",),
        lockfiles={"go.sum": "go.mod"},
        test_prerequisites=("go.mod", "go.sum"),
    ),
    Language(
        "ruby",
        (".rb",),
        test_names=(r".*_(spec|test)\.rb", r"test_.*\.rb"),
        collected=r".*_spec\.rb",
        shown="RSpec",
        runners=("rspec",),
        per_test=("rspec", "minitest"),
        manifests=("Gemfile",),
        lockfiles={"Gemfile.lock": "Gemfile"},
    ),
    Language(
        "javascript",
        (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"),
        test_names=(r".*\.(test|spec)\.[cm]?[jt]sx?",),
        root_test_names=(r"tests?\.[cm]?[jt]sx?",),
        support_names=(r".*\.snap",),
        collected=r".*\.(test|spec)\.[cm]?[jt]sx?",
        shown="JavaScript or TypeScript",
        runners=("node", "jest", "vitest", "mocha"),
        per_test=("node", "vitest", "jest", "mocha"),
        manifests=("package.json",),
        lockfiles={
            "package-lock.json": "package.json",
            "npm-shrinkwrap.json": "package.json",
            "yarn.lock": "package.json",
            "pnpm-lock.yaml": "package.json",
            "bun.lock": "package.json",
            "bun.lockb": "package.json",
        },
    ),
    Language(
        "rust",
        (".rs",),
        per_test=("cargo",),
        manifests=("Cargo.toml",),
        lockfiles={"Cargo.lock": "Cargo.toml"},
        build_dirs={"target": ("Cargo.toml",)},
    ),
    Language(
        "java",
        (".java",),
        test_names=_xunit("java"),
        manifests=("pom.xml", *GRADLE_FILES),
        build_dirs=_JVM_BUILD_DIRS,
    ),
    Language("kotlin", (".kt", ".kts"), test_names=_xunit("kt"), build_dirs=_JVM_BUILD_DIRS),
    Language("scala", (".scala",), test_names=_xunit("scala"), build_dirs=_JVM_BUILD_DIRS),
    Language("swift", (".swift",), test_names=_xunit("swift")),
    Language("csharp", (".cs",), test_names=_xunit("cs")),
    Language("shell", (".sh",), test_names=(r"test_.*\.sh",), root_test_names=(r"tests?\.sh",)),
    Language("c", (".c", ".h"), root_test_names=(r"tests?\.c",), build_dirs=_CMAKE_BUILD_DIRS),
    Language("cpp", (".cc", ".cpp", ".hpp"), root_test_names=(r"tests?\.(cc|cpp)",), build_dirs=_CMAKE_BUILD_DIRS),
    Language(
        "php",
        (".php",),
        test_names=(r".*Test\.php",),
        manifests=("composer.json",),
        lockfiles={"composer.lock": "composer.json"},
        run_files={".phpunit.result.cache": _PHPUNIT_ROOTS},
        build_dirs={".phpunit.cache": _PHPUNIT_ROOTS},
    ),
    Language("objective-c", (".m", ".mm")),
    Language("elixir", (".ex", ".exs")),
    Language("erlang", (".erl",)),
    Language("haskell", (".hs",)),
    Language("ocaml", (".ml",)),
    Language("lua", (".lua",)),
    Language("perl", (".pl", ".pm", ".t"), test_names=(r".*\.t",), manifests=PERL_ROOTS),
    Language("dart", (".dart",)),
    Language("zig", (".zig",)),
)

BY_NAME: dict[str, Language] = {lang.name: lang for lang in LANGUAGES}


def _whole(patterns: Iterable[str]) -> re.Pattern[str]:
    return re.compile("^(" + "|".join(patterns) + ")$")


CODE_SUFFIXES: frozenset[str] = frozenset(suffix for lang in LANGUAGES for suffix in lang.suffixes)
TEST_FILE_RE: re.Pattern[str] = _whole(p for lang in LANGUAGES for p in lang.test_names)
ROOT_TEST_FILE_RE: re.Pattern[str] = _whole(p for lang in LANGUAGES for p in lang.root_test_names)
TEST_ROLE_RE: re.Pattern[str] = _whole(p for lang in LANGUAGES for p in (*lang.test_names, *lang.support_names))
MANIFESTS: tuple[str, ...] = tuple(dict.fromkeys(m for lang in LANGUAGES for m in lang.manifests))
CACHE_DIRS: frozenset[str] = frozenset(name for lang in LANGUAGES for name in lang.cache_dirs)
BYTECODE_SUFFIXES: tuple[str, ...] = tuple(dict.fromkeys(s for lang in LANGUAGES for s in lang.bytecode_suffixes))
PER_TEST_RUNNERS: frozenset[str] = frozenset(runner for lang in LANGUAGES for runner in lang.per_test)
RUNNER_LANGUAGE: dict[str, str] = {runner: lang.name for lang in LANGUAGES for runner in lang.runners}
ALL_TEST_PREREQUISITES: frozenset[str] = frozenset(p for lang in LANGUAGES for p in lang.test_prerequisites)

_PROJECT_MANIFESTS: frozenset[str] = frozenset(m for lang in LANGUAGES if lang.name != "python" for m in lang.manifests)
_JS_TEST_CALL_RE = re.compile(
    r"\b(?:it|test)\s*(?:\.(?:only|skip|todo|concurrent))?\s*(?:\.each\s*\([^)]*\)\s*)?\(\s*(['\"])((?:\\.|(?!\1)[^\n])+)\1"
)
_RUBY_IT_CALL_RE = re.compile(r"\b(?:it|specify|example)\s+(['\"])((?:\\.|(?!\1)[^\n])+)\1")
_PARAMETERS_RE = re.compile(r"\[.*\]$", re.DOTALL)


def is_test_file(path: str) -> bool:
    """Whether ``path`` is a test file by filename in any supported language."""
    name = PurePosixPath(path).name
    return bool(TEST_FILE_RE.match(name) or (name == path and ROOT_TEST_FILE_RE.match(name)))


def project_roots(paths: Iterable[str]) -> frozenset[str]:
    """Subdirectories containing a non-Python project manifest (e.g. ``web/package.json``)."""
    found = (PurePosixPath(p) for p in paths)
    return frozenset(str(p.parent) for p in found if p.name in _PROJECT_MANIFESTS and len(p.parts) > 1)


def is_test_path(path: str, roots: frozenset[str] = frozenset()) -> bool:
    """True when ``path`` belongs to the test suite or test support files rather than product code."""
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    directories = parts[:-1]
    if any(part in TEST_DIRS for part in directories) or (directories and directories[0] in ROOT_TEST_DIRS):
        return True
    if path.startswith("src/test/") or "/src/test/" in path:
        return True
    if TEST_ROLE_RE.match(parts[-1]) or (not directories and ROOT_TEST_FILE_RE.match(parts[-1])):
        return True
    if not roots or parts[-1].endswith((".py", ".pyi")):
        return False
    tops = [depth for depth in range(1, len(parts)) if "/".join(parts[:depth]) in roots]
    return any(
        parts[top] in ROOT_TEST_DIRS if top < len(directories) else bool(ROOT_TEST_FILE_RE.match(parts[top]))
        for top in tops
    )


def test_rule(paths: Iterable[str]) -> Callable[[str], bool]:
    """Return a path predicate incorporating nested project roots discovered in ``paths``."""
    roots = project_roots(paths)
    if not roots:
        return is_test_path
    return lambda path: is_test_path(path, roots)


def is_doc_path(path: str, roots: frozenset[str] = frozenset()) -> bool:
    """True for pure documentation files (never test files or test fixtures)."""
    return PurePosixPath(path).suffix.lower() in DOC_SUFFIXES and not is_test_path(path, roots)


@dataclass(frozen=True, slots=True)
class DiffClassification:
    """File-type-aware partition of a diff's changed paths."""

    kind: DiffKind
    doc_files: tuple[str, ...]
    code_files: tuple[str, ...]
    product_files: tuple[str, ...]
    test_files: tuple[str, ...]


def classify_diff(
    changes: Mapping[str, str],
    *,
    roots: frozenset[str] = frozenset(),
    known_test_files: frozenset[str] = frozenset(),
) -> DiffClassification:
    """Classify changed files into ``empty``, ``docs_only``, ``mixed``, or ``code``."""
    if not changes:
        return DiffClassification("empty", (), (), (), ())
    doc_files: list[str] = []
    code_files: list[str] = []
    product_files: list[str] = []
    test_files: list[str] = []
    for path in sorted(changes):
        if is_doc_path(path, roots):
            doc_files.append(path)
        else:
            code_files.append(path)
            if path in known_test_files or is_test_path(path, roots):
                test_files.append(path)
            else:
                product_files.append(path)
    kind: DiffKind
    if doc_files and not code_files:
        kind = "docs_only"
    elif doc_files and code_files:
        kind = "mixed"
    else:
        kind = "code"
    return DiffClassification(
        kind=kind,
        doc_files=tuple(doc_files),
        code_files=tuple(code_files),
        product_files=tuple(product_files),
        test_files=tuple(test_files),
    )


def strip_test_parameters(test_id: str) -> str:
    """Remove trailing runner parameter suffixes ``[...]``, including multiline payloads."""
    return _PARAMETERS_RE.sub("", str(test_id))


def python_module_matches(owner: str, path: str) -> bool:
    """True when a dotted Python module/class owner belongs to ``path``."""
    if not path.endswith(".py") or not owner:
        return False
    module_parts = tuple(p for p in path[:-3].removesuffix("/__init__").split("/") if p)
    owner_parts = tuple(p for p in owner.split(".") if p)
    if not module_parts or not owner_parts or len(owner_parts) != owner.count(".") + 1:
        return False
    for end in range(1, len(owner_parts) + 1):
        if owner_parts[end - 1] != module_parts[-1]:
            continue
        n = min(end, len(module_parts))
        if owner_parts[end - n : end] == module_parts[-n:]:
            return True
    return False


def declared_test_names(path: str, text: str) -> list[str]:
    """Test names statically declared in ``path``'s bytes, in source order."""
    suffix = PurePosixPath(path).suffix
    if suffix == ".go":
        found = re.findall(r"^\s*func\s+((?:Test|Example|Fuzz)(?![a-z])\w*)\s*\(", text, re.M)
    elif suffix == ".py":
        found = re.findall(r"^\s*(?:async\s+)?def\s+(test\w*)\s*\(", text, re.M)
    elif suffix in (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"):
        found = [m[1].replace("\\'", "'").replace('\\"', '"') for m in _JS_TEST_CALL_RE.findall(text)]
    elif suffix == ".rb":
        found = re.findall(r"^\s*def\s+(test_\w+)", text, re.M) + [m[1] for m in _RUBY_IT_CALL_RE.findall(text)]
    elif suffix == ".rs":
        found = re.findall(r"#\[(?:\w+::)?test[^\]]*\]\s*(?:async\s+)?fn\s+(\w+)\s*\(", text)
    else:
        found = []
    return list(dict.fromkeys(name for name in found if name.strip()))


def declared_test_ids(path: str, text: str) -> list[str]:
    """Synthetic runner IDs for each test statically declared in ``path``."""
    names = declared_test_names(path, text)
    if path.endswith(".go"):
        directory = str(PurePosixPath(path).parent)
        container = "." if directory in ("", ".") else directory
        return [f"{container}::{name}" for name in names]
    return [f"{path}::{name}" for name in names]


def belongs_to_test_file(test_id: str, path: str) -> bool:
    """True if runner test ID ``test_id`` originates from test file ``path``."""
    clean = strip_test_parameters(test_id)
    if "::" in clean:
        container = clean.split("::", 1)[0].strip().removeprefix("./")
        if container and (container == path or path.endswith("/" + container)):
            return True
        if path.endswith(".py") and not container.endswith(".py") and "/" not in container:
            clean = clean.replace("::", ".")
        else:
            return False
    if path.endswith(".py") and "." in clean:
        return python_module_matches(clean.rsplit(".", 1)[0], path)
    return False
