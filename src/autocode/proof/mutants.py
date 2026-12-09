"""Deterministic first-order AST mutants of a Python file's changed lines.

Pure stdlib module with zero legacy ``tools/`` imports. Every generated mutant:
- Replaces exact byte spans of one AST node, preserving comments, formatting, and line numbers.
- Parses and compiles cleanly under Python without changing the file's line count.
- Verifies that the mutated AST matches the exact intended operator transformation.
- Binds every mutant to the SHA-256 of the source bytes it was generated from.
"""

from __future__ import annotations

import ast
import codecs
import copy
import hashlib
import io
import re
import tokenize
import warnings
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

OPERATORS: tuple[str, ...] = (
    "negate_condition",
    "swap_bound",
    "drop_branch",
    "constant_return",
    "shift_bound",
    "constant_assignment",
    "swap_tuple_assignment",
    "drop_call",
    "none_assignment",
    "skip_loop",
    "drop_import",
    "never_catch",
    "drop_raise",
    "none_context",
    "none_update",
    "none_keyword",
    "none_entry",
    "none_element",
)
STATEMENT_OPERATORS: frozenset[str] = frozenset(OPERATORS[OPERATORS.index("drop_call") :])
WHOLE_STATEMENT: frozenset[str] = frozenset({"drop_import", "drop_raise"})
PER_FILE_LIMIT = 6
SCALED_PER_FILE_CAP = 24
SCALED_PER_FILE_LINES = 20

DISPLAY_CHARS = 60
NEWLINE = re.compile(rb"\r\n|\r|\n")
LONE_CR = re.compile(rb"\r(?!\n)")
IDENTIFIER = re.compile(rb"[A-Za-z0-9_\x80-\xff]")
UNBUILT = (RecursionError, ValueError, MemoryError)
UTF8_COMPATIBLE = ("utf-8", "utf-8-sig", "ascii")
BOM = b"\xef\xbb\xbf"
COMPARISON = re.compile(rb"<=|>=|<|>")
COMMENT = re.compile(rb"#[^\r\n]*")
SWAPS: dict[type[ast.cmpop], tuple[type[ast.cmpop], bytes]] = {
    ast.Lt: (ast.LtE, b"<="),
    ast.LtE: (ast.Lt, b"<"),
    ast.Gt: (ast.GtE, b">="),
    ast.GtE: (ast.Gt, b">"),
}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def scaled_limit(changed_line_count: int) -> int:
    """Per-file mutant limit scaling cleanly with changed lines up to ``SCALED_PER_FILE_CAP``."""
    if changed_line_count <= SCALED_PER_FILE_LINES:
        return PER_FILE_LIMIT
    extra = (changed_line_count - SCALED_PER_FILE_LINES + SCALED_PER_FILE_LINES - 1) // SCALED_PER_FILE_LINES
    return min(SCALED_PER_FILE_CAP, PER_FILE_LIMIT + extra)


def _keyword(body: bytes, start: int, word: bytes) -> bool:
    end = start + len(word)
    return body.startswith(word, start) and not IDENTIFIER.fullmatch(body[end : end + 1])


@dataclass(frozen=True)
class Mutant:
    """Exact byte-span mutation record bound to ``source_sha256``."""

    id: str
    path: str
    line: int
    end_line: int
    operator: str
    before: str
    after: str
    start: int
    end: int
    replacement: bytes
    source_sha256: str


_DetailValue = int | float | str | bool | bytes | None


@dataclass(frozen=True)
class _Site:
    operator: str
    start: int
    end: int
    replacement: bytes
    target: ast.AST
    detail: _DetailValue
    shown: bytes = b""


def apply(source: bytes, mutant: Mutant) -> bytes:
    """Return ``source`` with ``mutant`` applied; refuses mismatched source bytes."""
    if hashlib.sha256(source).hexdigest() != mutant.source_sha256:
        raise ValueError(f"{mutant.path} is not the file its mutants were made from")
    return source[: mutant.start] + mutant.replacement + source[mutant.end :]


def changed_lines(file_hunks: Sequence[Mapping[str, Any]] | None) -> dict[str, frozenset[int]]:
    """Map ``{path: frozenset(line_numbers)}`` from diff hunk records."""
    lines: dict[str, set[int]] = {}
    for item in file_hunks or ():
        numbers = lines.setdefault(str(item["path"]), set())
        for hunk in item.get("hunks") or ():
            numbers.update(range(int(hunk["start"]), int(hunk["end"]) + 1))
    return {path: frozenset(numbers) for path, numbers in lines.items()}


def python_mutants(
    path: str,
    source_bytes: bytes,
    changed_lines_in: Iterable[int],
    limit: int | None = None,
) -> tuple[list[Mutant], list[str]]:
    """Generate at most ``limit`` verified AST mutants for ``path`` on ``changed_lines_in``."""
    if path.endswith(".pyi"):
        return [], [f"{path}: a type stub has no runtime behavior to mutate"]
    if not path.endswith(".py"):
        return [], [f"{path}: not a Python source file"]
    lines = sorted(set(changed_lines_in))
    if limit is None:
        limit = scaled_limit(len(lines))
    try:
        encoding = tokenize.detect_encoding(io.BytesIO(source_bytes).readline)[0]
    except SyntaxError:
        return [], [f"{path}: its encoding cannot be read (not UTF-8, or a bad declaration); no mutants"]
    if _codec(encoding) not in UTF8_COMPATIBLE:
        return [], [f"{path}: declares the {encoding} encoding; only UTF-8 files are mutated"]
    body = source_bytes[len(BOM) :] if source_bytes.startswith(BOM) else source_bytes
    prefix = len(source_bytes) - len(body)
    try:
        body.decode("utf-8")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(body)
    except UnicodeDecodeError:
        return [], [f"{path}: is not valid UTF-8; no mutants"]
    except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
        return [], [f"{path}: does not parse with this Python ({type(error).__name__}); no mutants"]
    if not lines:
        return [], []
    if LONE_CR.search(body):
        return [], [
            f"{path}: has a carriage return without a line feed, which git does not count as a line break; no mutants"
        ]
    starts = [0] + [match.end() for match in NEWLINE.finditer(body)]
    notes: list[str] = []
    sites = sorted(
        _sites(tree, body, starts, lines, notes, path),
        key=lambda site: (site.start, OPERATORS.index(site.operator), site.end, site.replacement),
    )

    sited = {bisect_right(starts, site.start) for site in sites if site.operator not in STATEMENT_OPERATORS}
    sites = [
        site
        for site in sites
        if site.operator not in STATEMENT_OPERATORS or bisect_right(starts, site.start) not in sited
    ]
    ordinals: dict[tuple[int, str], int] = {}
    numbered: list[tuple[int, int, _Site]] = []
    for site in sites:
        line = bisect_right(starts, site.start)
        ordinals[(line, site.operator)] = ordinals.get((line, site.operator), 0) + 1
        numbered.append((line, ordinals[(line, site.operator)], site))
    parents: dict[int, ast.AST] = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    digest = hashlib.sha256(source_bytes).hexdigest()
    chosen: list[Mutant] = []
    seen: set[tuple[int, int, str]] = set()
    for line, ordinal, site in _spread(numbered):
        if len(chosen) >= limit:
            break
        if site.start and IDENTIFIER.fullmatch(body[site.start - 1 : site.start]):
            site = replace(site, replacement=b" " + site.replacement)
        try:
            problem, key = _check(tree, body, site, parents)
        except UNBUILT as error:
            problem, key = f"could not be checked ({type(error).__name__})", None
        if problem:
            notes.append(f"{path}:{line}: {site.operator} {problem}; skipped")
            continue
        if key is None or key in seen:
            continue
        seen.add(key)
        chosen.append(
            Mutant(
                id=f"{path}:{line}:{site.operator}:{ordinal}",
                path=path,
                line=line,
                end_line=bisect_right(starts, max(site.start, site.end - 1)),
                operator=site.operator,
                before=_display(body[site.start : site.end]),
                after=_display(site.shown or site.replacement),
                start=prefix + site.start,
                end=prefix + site.end,
                replacement=site.replacement,
                source_sha256=digest,
            )
        )
    if len(numbered) > limit:
        notes.append(f"{path}: {len(numbered)} mutation sites on the changed lines; {len(chosen)} were chosen")
    chosen.sort(key=lambda mutant: (mutant.line, OPERATORS.index(mutant.operator), mutant.start))
    return chosen, notes


def _codec(encoding: str) -> str:
    try:
        return codecs.lookup(encoding).name
    except LookupError:
        return encoding


def _display(data: bytes) -> str:
    text = " ".join(data.decode("utf-8", "replace").split())
    return text if len(text) <= DISPLAY_CHARS else text[: DISPLAY_CHARS - 3] + "..."


def _touches(lines: list[int], first: int, last: int) -> bool:
    index = bisect_left(lines, first)
    return index < len(lines) and lines[index] <= last


def _guard(test: ast.AST) -> bool:
    names = {node.id for node in ast.walk(test) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(test) if isinstance(node, ast.Attribute)}
    constants = {node.value for node in ast.walk(test) if isinstance(node, ast.Constant)}
    return "TYPE_CHECKING" in names or ("__name__" in names and "__main__" in constants)


def _inert(block: Sequence[ast.stmt]) -> bool:
    return all(
        isinstance(statement, ast.Pass)
        or (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant))
        for statement in block
    )


def _pad(new: bytes, old: bytes, *, expression: bool) -> bytes:
    breaks = NEWLINE.findall(old)
    if not breaks:
        return new
    return (b"(" + new + b"".join(breaks) + b")") if expression else new + b"".join(breaks)


def _constant(value: ast.expr) -> tuple[_DetailValue, bytes]:
    if isinstance(value, ast.Constant):
        literal = value.value
        if isinstance(literal, bool):
            return (not literal), repr(not literal).encode()
        if isinstance(literal, (int, float)):
            return (0, b"0") if literal else (1, b"1")
        if isinstance(literal, str):
            return ("", b'""') if literal else ("x", b'"x"')
    return None, b"None"


def _name_uses(tree: ast.Module) -> tuple[set[str], set[str], set[int]]:
    eager: set[str] = set()
    lazy: set[str] = set()
    local: set[int] = set()

    def visit(node: ast.AST, deferred: bool) -> None:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            (lazy if deferred else eager).add(node.id)
        if deferred and isinstance(node, (ast.Import, ast.ImportFrom)):
            local.add(id(node))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for field_name, value in ast.iter_fields(node):
                inner = deferred or field_name == "body"
                for child in value if isinstance(value, list) else [value]:
                    if isinstance(child, ast.AST):
                        visit(child, inner)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, deferred)

    visit(tree, False)
    return eager, lazy, local


def _import_site(node: ast.Import | ast.ImportFrom, uses: tuple[set[str], set[str], set[int]]) -> bool:
    if isinstance(node, ast.ImportFrom) and node.module == "__future__":
        return False
    names = {alias.asname or alias.name.split(".")[0] for alias in node.names}
    eager, lazy, local = uses
    if "*" in names:
        return False
    if id(node) in local:
        return bool(names & (eager | lazy))
    return bool(names & lazy) and not (names & eager)


def _load_time(
    tree: ast.Module,
    guarded: set[int],
) -> tuple[set[int], dict[str, list[tuple[int, int]]], set[int]]:
    level: set[int] = set()
    reads: dict[str, list[tuple[int, int]]] = {}
    calls: set[str] = set()
    anywhere = (0, 0)

    def visit(node: ast.AST, record: set[int], position: tuple[int, int] | None) -> None:
        if id(node) in guarded:
            return
        if isinstance(node, ast.stmt):
            record.add(id(node))
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            reads.setdefault(node.id, []).append(position or (node.lineno, node.col_offset))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            calls.add(node.func.id)
        if isinstance(node, (*FUNCTIONS, ast.Lambda)):
            arguments = node.args
            decorators: Sequence[ast.expr] = node.decorator_list if isinstance(node, FUNCTIONS) else ()
            for part in (*decorators, *arguments.defaults, *arguments.kw_defaults):
                if part is not None:
                    visit(part, record, position)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, record, position)

    visit(tree, level, None)
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        statement.name: statement for statement in tree.body if isinstance(statement, FUNCTIONS)
    }
    called: set[int] = set()
    done: set[str] = set()
    while pending := (calls & functions.keys()) - done:
        for name in sorted(pending):
            done.add(name)
            for statement in functions[name].body:
                visit(statement, called, anywhere)
    return level, reads, called


def _breaks_loading(
    node: ast.Assign | ast.AnnAssign | ast.AugAssign,
    level: set[int],
    reads: dict[str, list[tuple[int, int]]],
    called: set[int],
) -> bool:
    if id(node) in called:
        return True
    if id(node) not in level:
        return False
    targets: list[ast.AST] = list(node.targets) if isinstance(node, ast.Assign) else [node.target]
    names = {
        inner.id
        for target in targets
        for inner in ast.walk(target)
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store)
    }
    after = (node.end_lineno or node.lineno, node.end_col_offset or node.col_offset)
    return any(place == (0, 0) or place >= after for name in names for place in reads.get(name, ()))


def _node_lineno(node: ast.AST) -> int:
    return int(getattr(node, "lineno", 0))


def _node_end_lineno(node: ast.AST) -> int:
    end = getattr(node, "end_lineno", None)
    return int(end) if isinstance(end, int) else _node_lineno(node)


def _node_col(node: ast.AST) -> int:
    return int(getattr(node, "col_offset", 0))


def _node_end_col(node: ast.AST) -> int:
    end = getattr(node, "end_col_offset", None)
    return int(end) if isinstance(end, int) else _node_col(node)


def _sites(
    tree: ast.Module,
    body: bytes,
    starts: list[int],
    lines: list[int],
    notes: list[str],
    path: str,
) -> Iterator[_Site]:
    excluded: set[int] = set()
    uses = _name_uses(tree)
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _guard(node.test):
            guarded.update(id(inner) for statement in node.body for inner in ast.walk(statement))
        roots: list[ast.AST | None] = [node] if isinstance(node, ast.JoinedStr) else []
        roots += [getattr(node, name, None) for name in ("annotation", "returns")]
        for root in roots:
            if isinstance(root, ast.AST):
                excluded.update(id(inner) for inner in ast.walk(root))
    level, reads, called = _load_time(tree, guarded)
    enclosing: dict[int, ast.stmt] = {}
    for statement in ast.walk(tree):
        if isinstance(statement, ast.stmt):
            enclosing.update((id(inner), statement) for inner in ast.walk(statement) if not isinstance(inner, ast.stmt))

    def loads(statement: ast.stmt | None) -> bool:
        if statement is None or (id(statement) not in level and id(statement) not in called):
            return False
        if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            return _breaks_loading(statement, level, reads, called)
        return True

    def offset(line: int, column: int) -> int:
        return starts[line - 1] + column

    def span(node: ast.AST) -> tuple[int, int]:
        return offset(_node_lineno(node), _node_col(node)), offset(_node_end_lineno(node), _node_end_col(node))

    def statement_start(statement: ast.stmt) -> int:
        decorators = getattr(statement, "decorator_list", None)
        if decorators:
            first_dec = decorators[0]
            return body.rfind(b"@", 0, offset(_node_lineno(first_dec), _node_col(first_dec)))
        return offset(_node_lineno(statement), _node_col(statement))

    def own_line(node: ast.AST) -> bool:
        ln = _node_lineno(node)
        return not body[starts[ln - 1] : offset(ln, _node_col(node))].strip()

    def node_sites(node: ast.AST) -> Iterator[_Site]:
        tests: list[ast.expr] = []
        if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)):
            tests.append(node.test)
        elif isinstance(node, ast.comprehension):
            tests.extend(node.ifs)
        elif isinstance(node, ast.match_case) and node.guard is not None:
            tests.append(node.guard)
        for test in tests:
            if (
                id(test) not in excluded
                and not _guard(test)
                and _touches(lines, _node_lineno(test), _node_end_lineno(test))
            ):
                start, end = span(test)
                yield _Site("negate_condition", start, end, b"not (" + body[start:end] + b")", test, None)
        if (
            isinstance(node, ast.Compare)
            and id(node) not in excluded
            and _touches(lines, _node_lineno(node), _node_end_lineno(node))
        ):
            operands: list[ast.expr] = [node.left, *node.comparators]
            for index, op in enumerate(node.ops):
                if type(op) not in SWAPS:
                    continue
                between_start = offset(_node_end_lineno(operands[index]), _node_end_col(operands[index]))
                between_end = offset(_node_lineno(operands[index + 1]), _node_col(operands[index + 1]))
                between = COMMENT.sub(lambda m: b" " * len(m.group()), body[between_start:between_end])
                found = list(COMPARISON.finditer(between))
                if len(found) != 1:
                    notes.append(f"{path}:{node.lineno}: comparison operator not located; skipped")
                    continue
                start, end = between_start + found[0].start(), between_start + found[0].end()
                yield _Site("swap_bound", start, end, SWAPS[type(op)][1], node, index)
            for index, operand in enumerate(operands):
                bounds = any(type(op) in SWAPS for op in node.ops[max(index - 1, 0) : index + 1])
                if bounds and isinstance(operand, ast.Constant) and type(operand.value) is int:
                    start, end = span(operand)
                    yield _Site("shift_bound", start, end, str(operand.value + 1).encode(), operand, None)
        if isinstance(node, ast.If) and not _guard(node.test):
            for branch in ("body", "orelse"):
                block: list[ast.stmt] = getattr(node, branch)
                block_start = statement_start(block[0]) if block else None
                if block_start is None or (branch == "orelse" and _keyword(body, block_start, b"elif")):
                    continue
                first = _node_lineno(node.test) if branch == "body" else bisect_right(starts, block_start)
                if _inert(block) or not _touches(lines, first, _node_end_lineno(block[-1])):
                    continue
                end = span(block[-1])[1]
                yield _Site(
                    "drop_branch",
                    block_start,
                    end,
                    _pad(b"pass", body[block_start:end], expression=False),
                    node,
                    branch,
                )
        if (
            isinstance(node, ast.Return)
            and node.value is not None
            and _touches(lines, _node_lineno(node), _node_end_lineno(node))
        ):
            if isinstance(node.value, ast.Constant) and node.value.value is None:
                return
            constant, text = _constant(node.value)
            start, end = span(node.value)
            replacement = _pad(text, body[start:end], expression=True)
            yield _Site("constant_return", start, end, replacement, node.value, constant, text)
        if (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and isinstance(node.value, ast.Constant)
            and type(node.value.value) in (bool, int, float, str)
            and id(node.value) not in excluded
            and _touches(lines, _node_lineno(node.value), _node_end_lineno(node.value))
        ):
            constant, text = _constant(node.value)
            start, end = span(node.value)
            replacement = _pad(text, body[start:end], expression=True)
            yield _Site("constant_assignment", start, end, replacement, node.value, constant, text)
        if id(node) in guarded or id(node) in excluded:
            return
        if (
            isinstance(node, ast.ExceptHandler)
            and node.type is not None
            and not (isinstance(node.type, ast.Tuple) and not node.type.elts)
            and _touches(lines, _node_lineno(node), _node_end_lineno(node.type))
            and not loads(enclosing.get(id(node)))
        ):
            start, end = span(node.type)
            yield _Site("never_catch", start, end, _pad(b"()", body[start:end], expression=True), node.type, None)
        elements: list[tuple[ast.AST, ast.expr, str]] = []
        if isinstance(node, ast.Call):
            elements = [(item, item.value, "none_keyword") for item in node.keywords if item.arg is not None]
        elif isinstance(node, ast.Dict):
            pairs = zip(node.keys, node.values, strict=True)
            elements = [(key, value, "none_entry") for key, value in pairs if key is not None]
        elif isinstance(node, (ast.List, ast.Tuple)) and isinstance(node.ctx, ast.Load):
            elements = [(item, item, "none_element") for item in node.elts if not isinstance(item, ast.Starred)]
        for first_node, value_node, operator in elements:
            if not own_line(first_node) or not _touches(lines, _node_lineno(first_node), _node_end_lineno(value_node)):
                continue
            if loads(enclosing.get(id(node))):
                break
            if id(value_node) in excluded:
                continue
            if isinstance(value_node, ast.Constant) and value_node.value is None:
                continue
            constant, text = _constant(value_node)
            start, end = span(value_node)
            yield _Site(
                operator,
                start,
                end,
                _pad(text, body[start:end], expression=True),
                value_node,
                constant,
                text,
            )
        if not isinstance(node, ast.stmt) or not _touches(lines, _node_lineno(node), _node_end_lineno(node)):
            return
        if isinstance(node, (ast.Raise, ast.With, ast.AsyncWith, ast.AugAssign)) and loads(node):
            return
        if isinstance(node, ast.Raise) or (isinstance(node, (ast.Import, ast.ImportFrom)) and _import_site(node, uses)):
            start, end = span(node)
            operator = "drop_raise" if isinstance(node, ast.Raise) else "drop_import"
            yield _Site(operator, start, end, _pad(b"pass", body[start:end], expression=False), node, None)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if _touches(lines, _node_lineno(item.context_expr), _node_end_lineno(item.context_expr)):
                    start, end = span(item.context_expr)
                    replacement = _pad(b"None", body[start:end], expression=True)
                    yield _Site("none_context", start, end, replacement, item.context_expr, None)
            return
        if isinstance(node, ast.AugAssign) and not (isinstance(node.value, ast.Constant) and node.value.value is None):
            start, end = span(node.value)
            yield _Site("none_update", start, end, _pad(b"None", body[start:end], expression=True), node.value, None)
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, (ast.Call, ast.Await)):
            start, end = span(node.value)
            yield _Site("drop_call", start, end, _pad(b"None", body[start:end], expression=True), node.value, None)
        elif (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and node.value is not None
            and not isinstance(node.value, ast.Constant)
            and id(node.value) not in excluded
            and not _breaks_loading(node, level, reads, called)
        ):
            start, end = span(node.value)
            replacement = _pad(b"None", body[start:end], expression=True)
            yield _Site("none_assignment", start, end, replacement, node.value, None)
        elif (
            isinstance(node, (ast.For, ast.AsyncFor))
            and not _inert(node.body)
            and not (isinstance(node.iter, ast.Tuple) and not node.iter.elts)
        ):
            start, end = span(node.iter)
            yield _Site("skip_loop", start, end, _pad(b"()", body[start:end], expression=True), node.iter, None)
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(target := node.targets[0], ast.Tuple)
            and len(target.elts) >= 2
            and all(isinstance(element, ast.Name) for element in target.elts)
        ):
            first_elt = target.elts[0]
            second_elt = target.elts[1]
            if (
                isinstance(first_elt, ast.Name)
                and isinstance(second_elt, ast.Name)
                and first_elt.id != second_elt.id
                and first_elt.lineno == second_elt.lineno
                and _touches(lines, first_elt.lineno, second_elt.lineno)
            ):
                start, first_end = span(first_elt)
                second_start, end = span(second_elt)
                replacement = body[second_start:end] + body[first_end:second_start] + body[start:first_end]
                yield _Site("swap_tuple_assignment", start, end, replacement, target, None)

    for node in ast.walk(tree):
        try:
            yield from node_sites(node)
        except UNBUILT as error:
            notes.append(
                f"{path}:{getattr(node, 'lineno', '?')}: a mutation site could not be built ({type(error).__name__}); skipped"
            )


def _spread(numbered: list[tuple[int, int, _Site]]) -> Iterator[tuple[int, int, _Site]]:
    queues: dict[str, list[tuple[int, int, _Site]]] = {
        operator: [row for row in numbered if row[2].operator == operator] for operator in OPERATORS
    }
    used: set[int] = set()
    while any(queues.values()):
        for operator in OPERATORS:
            queue = queues[operator]
            if not queue:
                continue
            index = next((position for position, row in enumerate(queue) if row[0] not in used), 0)
            row = queue.pop(index)
            used.add(row[0])
            yield row


def _check(
    tree: ast.Module,
    body: bytes,
    site: _Site,
    parents: dict[int, ast.AST],
) -> tuple[str | None, tuple[int, int, str] | None]:
    spliced = body[: site.start] + site.replacement + body[site.end :]
    if len(NEWLINE.findall(spliced)) != len(NEWLINE.findall(body)):
        return "would change the line count", None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            parsed = ast.parse(spliced)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return "does not parse", None
        try:
            compile(parsed, "<mutant>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return "does not compile", None
    holder: ast.AST | None = site.target
    while holder is not None and not isinstance(holder, ast.stmt):
        holder = parents.get(id(holder))
    if holder is None or len(parsed.body) != len(tree.body):
        return "changes more than its statement", None
    kind: type[ast.AST] = ast.Pass if site.operator in WHOLE_STATEMENT else type(holder)
    holder_pos = (_node_lineno(holder), _node_col(holder))
    twin = next(
        (
            node
            for node in ast.walk(parsed)
            if type(node) is kind and (_node_lineno(node), _node_col(node)) == holder_pos
        ),
        None,
    )
    if twin is None:
        return "changes more than its statement", None
    mutated = ast.dump(twin)
    if mutated != _intended(holder, site) or mutated == ast.dump(holder):
        return "does not make the intended change", None
    return None, (holder_pos[0], holder_pos[1], mutated)


def _intended(holder: ast.stmt, site: _Site) -> str:
    if site.operator in WHOLE_STATEMENT:
        return ast.dump(ast.Pass())
    clone = copy.deepcopy(holder)
    twin: Any = next(
        copied for original, copied in zip(ast.walk(holder), ast.walk(clone), strict=True) if original is site.target
    )
    if site.operator == "negate_condition":
        _replace(clone, twin, ast.UnaryOp(op=ast.Not(), operand=twin))
    elif site.operator == "swap_bound":
        assert isinstance(site.detail, int)
        twin.ops[site.detail] = SWAPS[type(twin.ops[site.detail])][0]()
    elif site.operator == "shift_bound":
        twin.value = twin.value + 1
    elif site.operator == "drop_branch":
        assert isinstance(site.detail, str)
        setattr(twin, site.detail, [ast.Pass()])
    elif site.operator in ("skip_loop", "never_catch"):
        _replace(clone, twin, ast.Tuple(elts=[], ctx=ast.Load()))
    elif site.operator == "swap_tuple_assignment":
        twin.elts[0], twin.elts[1] = twin.elts[1], twin.elts[0]
    else:
        _replace(clone, twin, ast.Constant(value=site.detail))
    return ast.dump(clone)


def _replace(tree: ast.AST, old: ast.AST, new: ast.AST) -> None:
    for parent in ast.walk(tree):
        for field_name, value in ast.iter_fields(parent):
            if value is old:
                setattr(parent, field_name, new)
                return
            if isinstance(value, list):
                for index, item in enumerate(value):
                    if item is old:
                        value[index] = new
                        return
    raise LookupError("mutation target not found")
