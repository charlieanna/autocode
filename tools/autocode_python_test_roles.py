"""Pinned Python product/test roles, independent of filename hints.

Only positive original runtime ownership removes a protected entry. Unknown
unchanged entries stay protected; an unknown changed entry grants no overlay.
"""

from __future__ import annotations

import ast
import hashlib
import posixpath
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

try:
    from . import autocode_project_kinds as project_kinds
    from . import autocode_python_packaging as packaging
    from . import autocode_python_test_roots as test_roots
    from . import autocode_python_tests as python_tests
except ImportError:
    import autocode_project_kinds as project_kinds
    import autocode_python_packaging as packaging
    import autocode_python_test_roots as test_roots
    import autocode_python_tests as python_tests

VERSION = 8
PRODUCT, TEST, AMBIGUOUS = "product", "test", "ambiguous"
TEST_DIRS = project_kinds.TEST_DIRS
ROOT_TEST_DIRS = project_kinds.ROOT_TEST_DIRS


def _packages(paths):
    """Directories that are regular Python packages (they hold an ``__init__.py``)."""
    return frozenset(str(PurePosixPath(path).parent) for path in paths if PurePosixPath(path).name == "__init__.py")


def _test_tree(path, packages=frozenset()):
    """A path under a test directory.

    ``tests/`` and the like count at any depth. ``test/`` and ``spec/`` count where they would be a top-level
    import name: at the repository root, or directly under a directory that is not a Python package, such as
    a project kept one directory down (``docutils/test/`` beside ``docutils/docutils/``, #2944). Inside a
    package (``django/test/``) they stay a possible product subpackage.
    """
    parts = PurePosixPath(path).parts
    if any(part in TEST_DIRS for part in parts[:-1]):
        return True
    return any(
        parts[index] in ROOT_TEST_DIRS and (index == 0 or "/".join(parts[:index]) not in packages)
        for index in range(len(parts) - 1)
    )


def _declares(source):
    try:
        nodes = ast.parse(source).body
    except (SyntaxError, TypeError, ValueError):
        return False
    assertion_oracle = any(
        isinstance(node, ast.Import) and any(alias.name == "unittest" for alias in node.names) for node in nodes
    ) and any(isinstance(node, ast.Assert) for node in nodes)
    return (
        assertion_oracle
        or python_tests.unittest_package(source)
        or any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test")
            or isinstance(node, ast.ClassDef)
            and node.name.startswith("Test")
            and any(
                isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test")
                for child in node.body
            )
            for node in nodes
        )
    )


_TYPING_MODULES = frozenset({"typing", "typing_extensions"})
_TYPE_PARAM_NODES = tuple(
    cls for name in ("TypeVar", "ParamSpec", "TypeVarTuple") if (cls := getattr(ast, name, None)) is not None
)
_NAMED_BINDERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, *_TYPE_PARAM_NODES)


def _bound_names(tree, targets=None):
    """Count every static binding or rebinding of each identifier in ``tree`` (or only ``targets``)."""
    counts = Counter()
    for node in ast.walk(tree):
        node_type = type(node)
        if node_type is ast.Name:
            if isinstance(node.ctx, (ast.Store, ast.Del)) and (targets is None or node.id in targets):
                counts[node.id] += 1
        elif node_type in _NAMED_BINDERS:
            if targets is None or node.name in targets:
                counts[node.name] += 1
        elif node_type is ast.arg:
            if targets is None or node.arg in targets:
                counts[node.arg] += 1
        elif node_type is ast.ExceptHandler and node.name:
            if targets is None or node.name in targets:
                counts[node.name] += 1
        elif node_type in (ast.Global, ast.Nonlocal):
            for name in node.names:
                if targets is None or name in targets:
                    counts[name] += 1
        elif node_type in (ast.MatchAs, ast.MatchStar) and node.name:
            if targets is None or node.name in targets:
                counts[node.name] += 1
        elif node_type is ast.MatchMapping and node.rest:
            if targets is None or node.rest in targets:
                counts[node.rest] += 1
        elif node_type is ast.Import:
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                if targets is None or name in targets:
                    counts[name] += 1
        elif node_type is ast.ImportFrom:
            for alias in node.names:
                if alias.name != "*":
                    name = alias.asname or alias.name
                    if targets is None or name in targets:
                        counts[name] += 1
        elif (
            node_type is ast.Attribute
            and node.attr == "TYPE_CHECKING"
            and type(node.value) is ast.Name
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and (targets is None or node.value.id in targets)
        ):
            # Rebinding ``typing.TYPE_CHECKING = True`` invalidates trusting that module name.
            counts[node.value.id] += 1
    return counts


def _type_checking_guards(tree, source=None):
    """Module-top-level unshadowed bindings for ``TYPE_CHECKING`` and ``typing`` modules."""
    if source is not None and source.isascii() and "TYPE_CHECKING" not in source:
        return set(), set()
    candidate_names, candidate_modules = set(), set()
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name in _TYPING_MODULES:
                    candidate_modules.add(alias.asname or alias.name)
        elif isinstance(statement, ast.ImportFrom) and statement.level == 0 and statement.module in _TYPING_MODULES:
            for alias in statement.names:
                if alias.name == "TYPE_CHECKING":
                    candidate_names.add(alias.asname or alias.name)
    if not candidate_names and not candidate_modules:
        return set(), set()
    counts = _bound_names(tree, candidate_names | candidate_modules)
    return (
        {name for name in candidate_names if counts[name] == 1},
        {name for name in candidate_modules if counts[name] == 1},
    )


def _is_type_checking_test(node, type_checking_names, typing_modules):
    """True when ``node`` statically evaluates to ``typing.TYPE_CHECKING`` (always ``False`` at runtime)."""
    if isinstance(node, ast.Name):
        return node.id in type_checking_names
    if isinstance(node, ast.Attribute):
        return node.attr == "TYPE_CHECKING" and isinstance(node.value, ast.Name) and node.value.id in typing_modules
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return any(_is_type_checking_test(value, type_checking_names, typing_modules) for value in node.values)
        if isinstance(node.op, ast.Or):
            return all(_is_type_checking_test(value, type_checking_names, typing_modules) for value in node.values)
    return False


def _runtime_nodes(tree, type_checking_names, typing_modules):
    """Yield AST nodes outside unshadowed ``if TYPE_CHECKING:`` bodies while walking tests and ``orelse``."""
    if not type_checking_names and not typing_modules:
        yield from ast.walk(tree)
        return
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, ast.If) and _is_type_checking_test(node.test, type_checking_names, typing_modules):
            stack.append(node.test)
            stack.extend(reversed(node.orelse))
        else:
            stack.extend(reversed(list(ast.iter_child_nodes(node))))


_SIMPLE_BLOCK_STMTS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.With, ast.AsyncWith)
_LOOP_STMTS = (ast.For, ast.AsyncFor, ast.While)
_TRY_STMTS = tuple(cls for cls in (ast.Try, getattr(ast, "TryStar", None)) if cls is not None)
_MATCH_STMT = getattr(ast, "Match", None)


def _statement_nodes(tree, type_checking_names, typing_modules):
    """Yield statement AST nodes outside unshadowed ``if TYPE_CHECKING:`` bodies without walking expressions."""
    has_guards = bool(type_checking_names or typing_modules)
    stack = list(reversed(tree.body))
    while stack:
        node = stack.pop()
        yield node
        node_type = type(node)
        if node_type is ast.If:
            if node.orelse:
                stack.extend(reversed(node.orelse))
            if node.body and not (
                has_guards and _is_type_checking_test(node.test, type_checking_names, typing_modules)
            ):
                stack.extend(reversed(node.body))
        elif node_type in _SIMPLE_BLOCK_STMTS:
            if node.body:
                stack.extend(reversed(node.body))
        elif node_type in _LOOP_STMTS:
            if node.orelse:
                stack.extend(reversed(node.orelse))
            if node.body:
                stack.extend(reversed(node.body))
        elif node_type in _TRY_STMTS:
            if node.finalbody:
                stack.extend(reversed(node.finalbody))
            if node.orelse:
                stack.extend(reversed(node.orelse))
            for handler in reversed(node.handlers):
                if handler.body:
                    stack.extend(reversed(handler.body))
            if node.body:
                stack.extend(reversed(node.body))
        elif _MATCH_STMT is not None and node_type is _MATCH_STMT:
            for case in reversed(node.cases):
                if case.body:
                    stack.extend(reversed(case.body))


def _imports(path, source):
    """Literal ordinary imports only; computed imports do not prove exclusion."""
    if source.isascii() and "import" not in source:
        return set(), False
    try:
        tree = ast.parse(source)
    except (SyntaxError, TypeError, ValueError):
        return set(), True
    modules, uncertain = set(), False
    parent = list(PurePosixPath(path).parent.parts)
    type_checking_names, typing_modules = _type_checking_guards(tree, source)
    need_expressions = not source.isascii() or "__import__" in source or "import_module" in source
    nodes = (
        _runtime_nodes(tree, type_checking_names, typing_modules)
        if need_expressions
        else _statement_nodes(tree, type_checking_names, typing_modules)
    )
    for node in nodes:
        node_type = type(node)
        if node_type is ast.Import:
            modules.update(alias.name for alias in node.names)
        elif node_type is ast.ImportFrom:
            if node.level > len(parent):
                uncertain = True
                continue
            prefix = parent[: len(parent) - node.level + 1] if node.level else []
            prefix += (node.module or "").split(".") if node.module else []
            module = ".".join(prefix)
            if module:
                modules.add(module)
            modules.update(".".join([*prefix, alias.name]) for alias in node.names if alias.name != "*")
        elif (
            need_expressions
            and node_type is ast.Call
            and (
                isinstance(node.func, ast.Name)
                and node.func.id in ("__import__", "import_module")
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module"
            )
        ):
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                modules.add(node.args[0].value)
            else:
                uncertain = True
    return modules, uncertain


def _cached_declares(path, read_fn, declares_cache):
    if declares_cache is not None and path in declares_cache:
        return declares_cache[path]
    result = _declares(read_fn(path))
    if declares_cache is not None:
        declares_cache[path] = result
    return result


def _cached_imports(path, source_fn, imports_cache):
    if imports_cache is not None and path in imports_cache:
        return imports_cache[path]
    result = _imports(path, source_fn(path))
    if imports_cache is not None:
        imports_cache[path] = result
    return result


def _runtime_reach(paths, read, hint, ownership, potential, *, imports_cache=None):
    if not potential:
        return set(), False
    aliases = {}
    for path in paths:
        if path.endswith(".py"):
            module = path[:-3].replace("/", ".").removesuffix(".__init__")
            aliases.setdefault(module, set()).add(path)
            aliases.setdefault(PurePosixPath(path).stem, set()).add(path)
            for package, directory in ownership.aliases:
                if str(PurePosixPath(path).parent) == directory:
                    leaf = PurePosixPath(path).stem
                    logical = package if leaf == "__init__" else package + "." + leaf
                    aliases.setdefault(logical, set()).add(path)
    queue = [path for path in paths if path.endswith(".py") and (not hint(path) or ownership.contains(path))]
    seen, reached, uncertain = set(), set(), False
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        modules, dynamic = _cached_imports(path, read, imports_cache)
        uncertain |= dynamic
        for module in modules:
            targets = aliases.get(module, set())
            if len(targets) > 1 and targets & potential:
                uncertain = True
            if len(targets) == 1:
                target = next(iter(targets))
                reached.add(target)
                queue.append(target)
    return reached, uncertain


@dataclass(frozen=True)
class Roles:
    roles: dict[str, str]
    metadata: dict[str, str]
    unsupported: str
    original_products: frozenset[str]
    candidate_sources: dict[str, str | None]
    original_test_links: dict[str, str]
    eligible_test_links: frozenset[str]
    candidate_links: dict[str, str | None]

    # The caller's test-path rule with the original tree's own projects (``_rooted``): which paths the
    # inventory took for tests before it read them. Path-only readers of one tree ask this, never the bare rule.
    test_path: Callable[[str], bool] = project_kinds.is_test_path
    # Changed paths whose original product/test ownership is ambiguous, settled deterministically as BOTH
    # test and product (#4095): their declared tests run in the proof as tests, and their changed lines still
    # need product changed-line evidence, so an ambiguous file never escapes product evidence. The decision
    # and its reason are recorded here and in the proof's evidence; the run never asks a person about it.
    settlements: dict[str, str] = field(default_factory=dict)

    def role(self, path):
        return self.roles.get(path, AMBIGUOUS)

    def protected(self, path):
        return path not in self.original_products

    def partition(self, paths):
        tests = [path for path in paths if self.role(path) == TEST or path in self.settlements]
        sources = [path for path in paths if self.role(path) == PRODUCT or path in self.settlements]
        ambiguous = [path for path in paths if self.role(path) == AMBIGUOUS and path not in self.settlements]
        return tests, sources, ambiguous

    def is_test(self, path):
        role = self.role(path)
        if role == AMBIGUOUS:
            if path in self.settlements:
                return True
            raise ValueError(f"Python product/test ownership is ambiguous for changed path {path}")
        return role == TEST

    def is_product(self, path):
        """Whether ``path``'s changed lines need product changed-line evidence. A settled ambiguous changed
        path does (it is both test and product); an unsettled ambiguous entry grants no product authority."""
        role = self.role(path)
        if role == AMBIGUOUS:
            return path in self.settlements
        return role == PRODUCT

    def test_member(self, path):
        """Non-raising test membership for the proof's partition reads: a test, or a settled ambiguous
        changed path (whose declared tests run as tests). ``is_test`` stays the raising protection probe."""
        return self.role(path) == TEST or path in self.settlements

    def settlement_note(self, changes):
        """The proof's recorded decision for ambiguous changed paths settled as both test and product (#4095),
        or "" when none. One answer the proof reads, so the run never asks a person about its own machinery."""
        settled = sorted(path for path in changes if path in self.settlements)
        if not settled:
            return ""
        return (
            "Settled ambiguous Python product/test ownership as both test and product for: "
            + ", ".join(settled)
            + ". "
            + self.settlements[settled[0]]
        )

    def selectors(self, paths):
        """Keep original collector identities when their linked oracle bytes change."""
        selected = set(paths)
        selected.update(
            alias
            for alias, endpoint in self.original_test_links.items()
            if endpoint in selected
            and alias in self.eligible_test_links
            and self.role(alias) == self.role(endpoint) == TEST
        )
        return sorted(selected)


def _endpoint(path, paths, links):
    seen = set()
    while path in links:
        if path in seen:
            return None
        seen.add(path)
        target = links[path]
        if not isinstance(target, str) or PurePosixPath(target).is_absolute():
            return None
        path = posixpath.normpath(posixpath.join(str(PurePosixPath(path).parent), target))
        if path.startswith("../") or ".git" in PurePosixPath(path).parts or path not in paths:
            return None
    return path


def _classify(
    paths,
    read,
    hint,
    ownership,
    links,
    *,
    original_tests=None,
    roots=frozenset(),
    imports_cache=None,
    declares_cache=None,
):
    def source(path):
        endpoint = _endpoint(path, paths, links)
        return read(endpoint) if endpoint is not None else ""

    def declared_at(path):
        endpoint = _endpoint(path, paths, links)
        return _cached_declares(endpoint, read, declares_cache) if endpoint is not None else False

    packages = _packages(paths)

    def tree(path):
        return _test_tree(path, packages) or test_roots.under(path, roots)

    potential = {p for p in paths if p.endswith(".py") and hint(p) and not tree(p) and not ownership.contains(p)}
    reached, dynamic = _runtime_reach(paths, source, hint, ownership, potential, imports_cache=imports_cache)
    runtime_targets = {_endpoint(path, paths, links) for path in paths if ownership.contains(path) or path in reached}
    oracle_targets = {
        endpoint
        for path in links
        if hint(path)
        and (endpoint := _endpoint(path, paths, links)) is not None
        and endpoint not in runtime_targets
        and not dynamic
        and (original_tests is None or endpoint in original_tests)
        and _cached_declares(endpoint, read, declares_cache)
    }
    result = {}
    for path in paths:
        if not path.endswith(".py") or not hint(path):
            result[path] = TEST if hint(path) else PRODUCT
            continue
        test_root = tree(path) or PurePosixPath(path).name == "conftest.py"
        if test_root and not (ownership.contains(path) or path in reached):
            result[path] = TEST
            continue
        declared = declared_at(path)
        if path in reached and PurePosixPath(path).name == "tests.py" and not ownership.contains(path):
            # "tests" is also a product noun: jinja2/tests.py holds the template tests, as functions named
            # test_odd, and the package imports it. An application's own tests are imported by nothing.
            result[path] = PRODUCT
        elif ownership.contains(path) or path in reached:
            result[path] = AMBIGUOUS if declared or test_root else PRODUCT
        elif test_root or declared and not dynamic:
            result[path] = TEST
        else:
            result[path] = AMBIGUOUS
    for path in links:
        endpoint = _endpoint(path, paths, links)
        if endpoint is None:
            # Code that leads to no file cannot be read. A fixture (a linked directory, a dangling link) is
            # data by its place, as a regular file of no Python name is.
            code = PurePosixPath(path).suffix in project_kinds.CODE_SUFFIXES
            result[path] = AMBIGUOUS if code else TEST if hint(path) else PRODUCT
        elif endpoint in oracle_targets:
            result[path] = result[endpoint] = TEST
        elif result.get(endpoint) == PRODUCT:
            declared = _cached_declares(endpoint, read, declares_cache)
            if declared or PurePosixPath(path).name == "conftest.py":
                result[path] = result[endpoint] = AMBIGUOUS
            else:
                result[path] = PRODUCT
        elif result.get(endpoint) == TEST:
            result[path] = TEST if hint(path) and not ownership.contains(path) else AMBIGUOUS
        else:
            result[path] = AMBIGUOUS
    for path in links:
        if result.get(_endpoint(path, paths, links)) == AMBIGUOUS:
            result[path] = AMBIGUOUS
    runtime = {path for path in paths if ownership.contains(path) or path in reached}
    runtime.update(path for path in links if _endpoint(path, paths, links) in runtime)
    return result, runtime


def _rooted(hint, paths):
    """``hint``, with the tests of the projects the original tree holds below its root (``web/test/``
    beside ``web/package.json``): autocode_project_kinds.is_test_path with the tree's own project roots.
    A manifest the change adds names no such project."""
    rule = project_kinds.test_rule(paths)
    return hint if rule is project_kinds.is_test_path else lambda path: hint(path) or rule(path)


def _module_names(path):
    """Every dotted name ``path`` can be imported by, from any directory above it on ``sys.path``
    (``src/pkg/core.py`` is ``pkg.core`` in a src layout). A standard-library name is the library's."""
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    names = (".".join(parts[index:]) for index in range(len(parts)))
    return {name for name in names if name and name.split(".")[0] not in sys.stdlib_module_names}


def _test_roots(paths, read, ownership, links, *, imports_cache=None):
    """The directories the original tree's pytest configuration names as its test paths
    (autocode_python_test_roots), where nothing ships from them and no code outside them imports them.

    A directory the project calls its tests is a test tree as ``tests/`` is, so a test kept there is a
    test beside product code that imports by computed name. One that ships a package, or that code
    elsewhere imports by any name (``testpaths = ["src", "tests"]`` for doctests), stays under the rule
    by name."""
    declared = test_roots.declared(paths, read, links)
    if not declared.directories:
        return frozenset(), declared.configs

    def source(path):
        endpoint = _endpoint(path, paths, links)
        return read(endpoint) if endpoint is not None else ""

    imports = {} if imports_cache is None else imports_cache
    kept = set()
    for root in sorted(declared.directories):
        inside = {path for path in paths if test_roots.under(path, {root})}
        if any(ownership.contains(path) for path in inside):
            continue
        names = set().union(*(_module_names(path) for path in inside if path.endswith(".py")))
        outside = (path for path in paths if path.endswith(".py") and path not in inside)
        if not any(names & _cached_imports(path, source, imports)[0] for path in outside):
            kept.add(root)
    return frozenset(kept), declared.configs


def build(
    paths,
    read,
    hint,
    *,
    candidates=None,
    links=None,
    candidate_links=None,
    imports_cache=None,
    declares_cache=None,
):
    """Freeze original roles before overlaying only added/changed test definitions.

    ``read`` reads the pinned original tree. Candidate metadata cannot relax
    original ownership, and existing ambiguous entries cannot become tests just
    because the candidate adds a declaration. Deleted paths retain original roles.
    """
    paths = frozenset(paths)
    links = links or {}
    hint = _rooted(hint, paths)
    manifest = read("pyproject.toml") if "pyproject.toml" in paths else None
    ownership = (
        packaging.Ownership(reason="executable or legacy setup configuration is not interpreted")
        if "setup.py" in paths or "setup.cfg" in paths
        else packaging.declared(manifest)
    )
    original_imports = {} if imports_cache is None else imports_cache
    original_declares = {} if declares_cache is None else declares_cache
    roots, configs = _test_roots(paths, read, ownership, links, imports_cache=original_imports)
    if roots:
        named = hint
        hint = lambda path: named(path) or test_roots.under(path, roots)  # noqa: E731
    roles, runtime = _classify(
        paths,
        read,
        hint,
        ownership,
        links,
        roots=roots,
        imports_cache=original_imports,
        declares_cache=original_declares,
    )
    # Code links whose bytes the original tree does not hold (absolute, or leading out of it): ambiguous only
    # because nothing could be read, so they carry no claim about the original's tests (_classify).
    unread = {
        path
        for path in links
        if _endpoint(path, paths, links) is None and PurePosixPath(path).suffix in project_kinds.CODE_SUFFIXES
    }
    original_products = frozenset(path for path in runtime if roles[path] == PRODUCT)
    original_test_links = {
        path: endpoint
        for path in links
        if hint(path)
        and roles.get(path) == TEST
        and (endpoint := _endpoint(path, paths, links)) is not None
        and roles.get(endpoint) == TEST
    }
    candidates = candidates or {}
    current_paths = (paths | candidates.keys()) - {path for path, source in candidates.items() if source is None}
    current_links = {
        path: target
        for path, target in {**links, **(candidate_links or {})}.items()
        if target is not None and path in current_paths
    }
    if candidates:
        candidate_imports = {
            path: value
            for path, value in original_imports.items()
            if path not in candidates and path not in links and path not in current_links
        }
        candidate_declares = {
            path: value
            for path, value in original_declares.items()
            if path not in candidates and path not in links and path not in current_links
        }
        current, runtime = _classify(
            current_paths,
            lambda p: candidates.get(p, read(p) if p in paths else ""),
            hint,
            ownership,
            current_links,
            original_tests={path for path, role in roles.items() if role == TEST},
            roots=roots,
            imports_cache=candidate_imports,
            declares_cache=candidate_declares,
        )
        for path, role in current.items():
            old = roles.get(path)
            if old is None:
                roles[path] = role
            elif old == TEST and path in candidates and path not in runtime:
                continue  # Removing declarations cannot erase an original oracle.
            elif path in unread and candidates.get(path) is not None and path not in current_links:
                # The change put readable code where the original had only a link out of the tree (a live run,
                # 2026-11-17: the person replaced a link to a sibling directory with the file itself). That code
                # is the first reading of the path, so its own role holds, except that it becomes a test only
                # where the path is one.
                roles[path] = role if role == PRODUCT or hint(path) else AMBIGUOUS
            elif path in candidates and (old == AMBIGUOUS or old != role):
                roles[path] = AMBIGUOUS
    metadata = {"pyproject.toml": hashlib.sha256(manifest.encode()).hexdigest()} if manifest is not None else {}
    metadata.update(configs)
    eligible = frozenset(
        alias
        for alias, endpoint in original_test_links.items()
        if alias in current_links and _endpoint(alias, current_paths, current_links) == endpoint
    )
    # #4095: a changed path whose ownership is ambiguous is settled deterministically as both test and
    # product, recorded here so the proof reads one answer and the run never asks a person about its own
    # machinery. An unchanged ambiguous entry stays protected and unsettled (is_test still refuses it).
    # Code links whose bytes the tree does not hold (a link to nothing) are excepted: nothing can be read,
    # so no role can be settled and the proof rightly refuses them rather than running an empty test.
    unreadable = {
        path
        for path in current_links
        if _endpoint(path, current_paths, current_links) is None
        and PurePosixPath(path).suffix in project_kinds.CODE_SUFFIXES
    }
    settlements = {
        path: (
            "Python product/test ownership is ambiguous for this changed path; settled as both test and "
            "product so its declared tests run in the proof as tests and its changed lines still need "
            "product changed-line evidence (no gate is relaxed)."
        )
        for path, source in candidates.items()
        if source is not None and roles.get(path) == AMBIGUOUS and path not in unreadable
    }
    return Roles(
        roles,
        metadata,
        ownership.reason,
        original_products,
        dict(candidates),
        original_test_links,
        eligible,
        dict(candidate_links or {}),
        hint,
        settlements,
    )


def proof_current(proof, protected_binding):
    """Old classification cannot grant current proof or skip independent validation."""
    context = proof.get("execution_context") or {}
    return (
        isinstance(context, dict)
        and type(context.get("test_role_policy")) is int
        and context["test_role_policy"] == VERSION
        and context.get("protected_test_binding") == protected_binding
    )


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else None


def _reference_text(value, limit=2048):
    # An overlong artifact locator is omitted, never shortened into another path.
    return value if isinstance(value, str) and len(value) <= limit else None


def _record_reference(value):
    record = value if isinstance(value, dict) else {}
    files = record.get("files")
    command = record.get("command")
    count = len(files) if isinstance(files, dict) else record.get("file_count")
    return {
        "binding_hash": _reference_text(record.get("binding_hash"), 128),
        "file_count": count if type(count) is int and 0 <= count <= 1_000_000_000 else None,
        "archive": _reference_text(record.get("root", record.get("archive"))),
        "inventory": _reference_text(record.get("inventory_path", record.get("inventory"))),
        "command_sha256": hashlib.sha256(command.encode()).hexdigest()
        if isinstance(command, str)
        else _reference_text(record.get("command_sha256"), 128),
    }


def correction_summary(event):
    """Bounded display references; never substitute for retained authority or evidence."""
    previous, current = _record_reference(event.get("previous")), _record_reference(event.get("current"))
    proof = event.get("previous_regression_proof", event.get("retired_proof")) or {}
    proof = proof if isinstance(proof, dict) else {}
    return {
        "kind": "protected_tests_roles_corrected",
        "actor": _text(event.get("actor"), 80),
        "at": _text(event.get("at"), 80),
        "reason": _text(event.get("reason"), 512),
        "base_commit": _text(event.get("base_commit"), 128),
        "previous": previous,
        "current": current,
        "same_command": previous["command_sha256"] == current["command_sha256"],
        "retired_proof": {
            key: _reference_text(proof.get(key), 2048 if key == "path" else 128)
            for key in ("path", "receipt_sha256", "source_revision", "verdict")
        },
        "meaning": "Historical inventory correction; fresh runner proof and independent verification remain required.",
    }


def latest_correction(events, binding_hash=None):
    for event in reversed(events or []):
        if (
            isinstance(event, dict)
            and event.get("kind") == "protected_tests_roles_corrected"
            and (binding_hash is None or (event.get("current") or {}).get("binding_hash") == binding_hash)
        ):
            return correction_summary(event)
    return None
