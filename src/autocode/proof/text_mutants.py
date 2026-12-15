"""Deterministic first-order token mutants for Go, JS/TS, Rust, Ruby, Java/Kotlin, C/C++, and PHP.

Pure stdlib module with zero legacy ``tools/`` imports (imports only ``Mutant`` and
``scaled_limit`` from ``.mutants``). Lexes code vs strings/comments/regex/raw-strings/heredocs
so operators mutate only genuine code bytes without altering line counts.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from .mutants import Mutant, scaled_limit

OPERATORS: tuple[str, ...] = (
    "negate_condition",
    "swap_bound",
    "negate_equality",
    "swap_logic",
    "swap_arithmetic",
    "flip_boolean",
    "constant_return",
    "drop_call",
)

LANGUAGES: dict[str, str] = {
    ".go": "go",
    **{suffix: "js" for suffix in (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")},
    ".rs": "rs",
    ".rb": "rb",
    **{suffix: "java" for suffix in (".java", ".kt", ".kts")},
    **{suffix: "c" for suffix in (".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp")},
    ".php": "php",
}

DISPLAY_CHARS = 60
REGEX_AFTER: set[int] = set(b"(,=:[!&|?{};+-*%<>~^")
REGEX_KEYWORDS: tuple[bytes, ...] = (
    b"return",
    b"typeof",
    b"case",
    b"do",
    b"else",
    b"in",
    b"of",
    b"void",
    b"yield",
    b"await",
)
RUBY_REGEX_KEYWORDS: frozenset[bytes] = frozenset(
    (b"return", b"when", b"if", b"elsif", b"unless", b"while", b"until", b"and", b"or", b"not", b"then", b"do")
    + (b"else", b"in", b"puts", b"p")
)
WORD = re.compile(rb"[A-Za-z0-9_$]")
SPACED: dict[str, dict[bytes, bytes]] = {
    "swap_bound": {b"<": b"<=", b"<=": b"<", b">": b">=", b">=": b">"},
    "negate_equality": {b"==": b"!=", b"!=": b"==", b"===": b"!==", b"!==": b"==="},
    "swap_logic": {b"&&": b"||", b"||": b"&&"},
    "swap_arithmetic": {b"+": b"-", b"-": b"+"},
}
SPACED_TOKEN = re.compile(rb"(?<=[ \t])(===|!==|==|!=|<=|>=|&&|\|\||<|>|\+|-)(?=[ \t])")
BOOLEAN = re.compile(rb"(?<![A-Za-z0-9_$.])(true|false)(?![A-Za-z0-9_$])")
GO_IF = re.compile(rb"^(\s*(?:\}\s*else\s+)?if\s+)(.+?)(\s*\{\s*)$")
JS_IF = re.compile(rb"^\s*(?:\}\s*)?(?:else\s+)?if\s*\(")
RUST_IF = re.compile(rb"^(\s*(?:\}\s*else\s+)?if\s+)(?!let\b)(.+?)(\s*\{\s*)$")
RUBY_IF = re.compile(rb"^(\s*(?:if|elsif|unless)\s+)(.+?)(\s+then)?\s*$")
RETURN = re.compile(rb"^(\s*return\s+)(.+?)(;?\s*)$")
CALL = re.compile(rb"^(\s*)((?:await\s+)?[A-Za-z_$][A-Za-z0-9_$]*(?:\??\.[A-Za-z_$][A-Za-z0-9_$]*)*\(.*\));?\s*$")
RUST_CALL = re.compile(rb"^(\s*)([A-Za-z_][A-Za-z0-9_]*(?:(?:\.|::)[A-Za-z_][A-Za-z0-9_]*)*\(.*\));\s*$")
RUBY_CALL = re.compile(rb"^(\s*)(@{0,2}[A-Za-z_][A-Za-z0-9_]*[!?]?(?:&?\.[A-Za-z_][A-Za-z0-9_]*[!?]?)*\(.*\))\s*$")
C_CALL = re.compile(rb"^(\s*)(\$?[A-Za-z_][A-Za-z0-9_$]*(?:(?:\.|->|\?->|::)\$?[A-Za-z_][A-Za-z0-9_$]*)*\(.*\));\s*$")
CALLS: dict[str, re.Pattern[bytes]] = {
    "go": CALL,
    "js": CALL,
    "rs": RUST_CALL,
    "rb": RUBY_CALL,
    "java": C_CALL,
    "c": C_CALL,
    "php": C_CALL,
}
C_RETURNS: dict[str, bytes] = {"c": b"0"}
RUST_DECLARATION = re.compile(
    rb"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:fn|impl|where|struct|enum|trait|type|use|mod|extern|unsafe\s+fn|async\s+fn)\b"
)
RUST_CLOSURE_BEFORE: set[int] = set(b"(,=")
COMMENTS: dict[str, tuple[bytes, ...]] = {
    "go": (b"//", b"/*"),
    "js": (b"//", b"/*"),
    "rs": (b"//", b"/*"),
    "rb": (b"#",),
    "java": (b"//", b"/*"),
    "c": (b"//", b"/*"),
    "php": (b"//", b"/*", b"#"),
}
HEREDOC = re.compile(rb"<<([~-]?)(['\"`]?)([A-Za-z_][A-Za-z0-9_]*)\2")
PERCENT = re.compile(rb"%[qQwWiIrsx]?([(\[{<|!/^])")
PAIRS: dict[int, int] = {ord("("): ord(")"), ord("["): ord("]"), ord("{"): ord("}"), ord("<"): ord(">")}
STATEMENT_END: set[int] = set(b"{};)]\"'`") | set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")
RUBY_STATEMENT_END: set[int] = STATEMENT_END | set(b"|!?")
NOT_VALUES: set[bytes] = {b"nil", b"true", b"false", b"undefined", b"null", b"iota"}


@dataclass(frozen=True)
class _Site:
    operator: str
    start: int
    end: int
    replacement: bytes
    shown: bytes = b""


def language(path: str) -> str | None:
    """Language key (``go``, ``js``, ``rs``, ``rb``, ``java``, ``c``, ``php``) or ``None``."""
    dot = path.rfind(".")
    return LANGUAGES.get(path[dot:].lower()) if dot > path.rfind("/") else None


def text_mutants(
    path: str,
    source_bytes: bytes,
    changed_lines_in: Iterable[int],
    limit: int | None = None,
) -> tuple[list[Mutant], list[str]]:
    """Generate at most ``limit`` deterministic token mutants for ``path`` on ``changed_lines_in``."""
    kind = language(path)
    if kind is None:
        return [], [f"{path}: not a source file of a language this module mutates"]
    if path.endswith((".d.ts", ".d.mts", ".d.cts")):
        return [], [f"{path}: a type declaration has no runtime behavior to mutate"]
    try:
        source_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return [], [f"{path}: is not valid UTF-8; no mutants"]
    if b"\r" in source_bytes.replace(b"\r\n", b""):
        return [], [
            f"{path}: has a carriage return without a line feed, which git does not count as a line break; no mutants"
        ]
    lines = sorted(set(changed_lines_in))
    if not lines:
        return [], []
    if limit is None:
        limit = scaled_limit(len(lines))
    code = _code_mask(source_bytes, kind)
    starts = [0] + [index + 1 for index, byte in enumerate(source_bytes) if byte == 0x0A]
    wanted = set(lines)
    numbered: list[tuple[int, int, _Site]] = []
    for number in range(1, len(starts) + 1):
        if number not in wanted:
            continue
        begin = starts[number - 1]
        end = starts[number] - 1 if number < len(starts) else len(source_bytes)
        text = source_bytes[begin:end].rstrip(b"\r")
        ordinals: dict[str, int] = {}
        for site in _sites(kind, source_bytes, code, starts, number, begin, text):
            ordinals[site.operator] = ordinals.get(site.operator, 0) + 1
            numbered.append((number, ordinals[site.operator], site))
    numbered.sort(key=lambda row: (row[2].start, OPERATORS.index(row[2].operator)))
    digest = hashlib.sha256(source_bytes).hexdigest()
    chosen: list[Mutant] = []
    for number, ordinal, site in _spread(numbered):
        if len(chosen) >= limit:
            break
        chosen.append(
            Mutant(
                id=f"{path}:{number}:{site.operator}:{ordinal}",
                path=path,
                line=number,
                end_line=number,
                operator=site.operator,
                before=_display(source_bytes[site.start : site.end]),
                after=_display(site.shown or site.replacement),
                start=site.start,
                end=site.end,
                replacement=site.replacement,
                source_sha256=digest,
            )
        )
    notes: list[str] = []
    if len(numbered) > limit:
        notes.append(f"{path}: {len(numbered)} mutation sites on the changed lines; {len(chosen)} were chosen")
    chosen.sort(key=lambda mutant: (mutant.line, OPERATORS.index(mutant.operator), mutant.start))
    return chosen, notes


def _sites(
    kind: str,
    body: bytes,
    code: list[bool],
    starts: list[int],
    number: int,
    begin: int,
    text: bytes,
) -> Iterator[_Site]:
    shape = bytes(byte if code[begin + index] else 0 for index, byte in enumerate(text))
    if not shape.strip(b" \t\0") or not shape.strip(b" \t")[:1].strip(b"\0"):
        return
    if kind == "rs" and RUST_DECLARATION.match(shape):
        return
    yield from _condition(kind, text, shape, begin)
    for match in SPACED_TOKEN.finditer(shape):
        token = match.group(1)
        operator = next(name for name, table in SPACED.items() if token in table)
        if operator == "swap_arithmetic" and _beside_string(text, match.start(), match.end()):
            continue
        if kind == "rb" and token == b"===":
            continue
        if kind == "rs" and token == b"||" and _opens_closure(shape, match.start()):
            continue
        yield _Site(operator, begin + match.start(), begin + match.end(), SPACED[operator][token])
    for match in BOOLEAN.finditer(shape):
        flipped = b"false" if match.group(1) == b"true" else b"true"
        yield _Site("flip_boolean", begin + match.start(), begin + match.end(), flipped)
    statement = _without_comment(kind, text, shape)
    if not _balanced(statement):
        return
    returned = RETURN.match(statement)
    if returned:
        yield from _return(kind, text, returned, begin)
    call = CALLS[kind].match(statement)
    if call and _ends_statement(kind, body, code, starts, number):
        dropped = text[call.start(2) : len(statement.rstrip())]
        start = begin + call.start(2)
        yield _Site("drop_call", start, start + len(dropped), b" " * len(dropped), b"(removed)")


def _without_comment(kind: str, text: bytes, shape: bytes) -> bytes:
    code_end = len(shape.rstrip(b" \t\0"))
    tail = text[code_end:].lstrip(b" \t")
    return shape[:code_end] if tail.startswith(COMMENTS[kind]) else shape


def _opens_closure(shape: bytes, start: int) -> bool:
    before = shape[:start].rstrip(b" \t")
    return (
        not before or before[-1] in RUST_CLOSURE_BEFORE or bool(re.search(rb"(?<![A-Za-z0-9_])(move|return)$", before))
    )


def _condition(kind: str, text: bytes, shape: bytes, begin: int) -> Iterator[_Site]:
    if kind == "rb":
        match = RUBY_IF.match(_without_comment(kind, text, shape))
        if not match or not _balanced(match.group(2)) or re.search(rb"(?:^|\s)(?:do|then)(?:\s|$)", match.group(2)):
            return
        condition = text[match.start(2) : match.end(2)]
        yield _Site("negate_condition", begin + match.start(2), begin + match.end(2), b"!(" + condition + b")")
        return
    if kind in ("go", "rs"):
        match = (GO_IF if kind == "go" else RUST_IF).match(shape)
        if not match or b";" in match.group(2) or not _balanced(match.group(2)):
            return
        condition = text[match.start(2) : match.end(2)]
        yield _Site("negate_condition", begin + match.start(2), begin + match.end(2), b"!(" + condition + b")")
        return
    match = JS_IF.match(shape)
    if not match:
        return
    opening = match.end() - 1
    closing = _closing(shape, opening)
    if closing is None:
        return
    condition = text[opening + 1 : closing]
    if condition.strip():
        yield _Site("negate_condition", begin + opening + 1, begin + closing, b"!(" + condition + b")")


def _return(kind: str, text: bytes, match: re.Match[bytes], begin: int) -> Iterator[_Site]:
    value = text[match.start(2) : match.end(2)].rstrip()
    if kind == "rs":
        if value.rstrip(b";").strip() not in (b"Default::default()", b"()"):
            end = begin + match.start(2) + len(value.rstrip(b";").rstrip())
            yield _Site("constant_return", begin + match.start(2), end, b"Default::default()")
        return
    if kind == "rb":
        shape = match.group(2)
        if value != b"nil" and not re.search(rb"\s(?:if|unless|while|until|rescue)\s", b" " + shape + b" "):
            yield _Site("constant_return", begin + match.start(2), begin + match.start(2) + len(value), b"nil")
        return
    if kind in ("java", "c", "php"):
        constant = C_RETURNS.get(kind)
        value = value.rstrip(b";").rstrip()
        if constant and value and value.lower() not in (constant, b"null", b"nullptr", b"0"):
            yield _Site("constant_return", begin + match.start(2), begin + match.start(2) + len(value), constant)
        return
    if kind == "js":
        if value not in NOT_VALUES and value != b"void 0":
            yield _Site("constant_return", begin + match.start(2), begin + match.start(2) + len(value), b"undefined")
        return
    last = value.rsplit(b",", 1)[-1]
    offset = len(value) - len(last)
    name = last.strip()
    if re.fullmatch(rb"[A-Za-z_][A-Za-z0-9_]*", name) and name not in NOT_VALUES:
        start = begin + match.start(2) + offset + (len(last) - len(last.lstrip()))
        yield _Site("constant_return", start, start + len(name), b"nil")


def _ends_statement(kind: str, body: bytes, code: list[bool], starts: list[int], number: int) -> bool:
    index = starts[number - 1] - 1
    while index >= 0:
        byte = body[index]
        if byte in b" \t\r\n" or not code[index]:
            index -= 1
            continue
        return byte in (RUBY_STATEMENT_END if kind == "rb" else STATEMENT_END)
    return True


def _beside_string(text: bytes, start: int, end: int) -> bool:
    before, after = text[:start].rstrip()[-1:], text[end:].lstrip()[:1]
    return before in (b'"', b"'", b"`") or after in (b'"', b"'", b"`")


def _balanced(text: bytes) -> bool:
    depth = 0
    for byte in text:
        if byte in b"([{":
            depth += 1
        elif byte in b")]}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _closing(text: bytes, opening: int) -> int | None:
    depth = 0
    for index in range(opening, len(text)):
        if text[index] in b"([{":
            depth += 1
        elif text[index] in b")]}":
            depth -= 1
            if depth == 0:
                return index if text[index] == ord(")") else None
    return None


def _code_mask(body: bytes, kind: str) -> list[bool]:
    if kind == "rs":
        return _rust_mask(body)
    if kind == "rb":
        return _ruby_mask(body)
    mask = [True] * len(body)
    index, size = 0, len(body)

    def mark(start: int, stop: int) -> None:
        for position in range(start, min(stop, size)):
            mask[position] = False

    while index < size:
        byte = body[index]
        pair = body[index : index + 2]
        if pair == b"//":
            stop = body.find(b"\n", index)
            stop = size if stop < 0 else stop
            mark(index, stop)
            index = stop
        elif pair == b"/*":
            stop = body.find(b"*/", index + 2)
            stop = size if stop < 0 else stop + 2
            mark(index, stop)
            index = stop
        elif byte == ord("`"):
            stop = _quoted(body, index, b"`", escapes=(kind == "js"), lines=True)
            mark(index, stop)
            index = stop
        elif byte in b"\"'":
            stop = _quoted(body, index, bytes([byte]), escapes=True, lines=False)
            mark(index, stop)
            index = stop
        elif kind == "php" and byte == ord("#") and body[index + 1 : index + 2] != b"[":
            stop = body.find(b"\n", index)
            stop = size if stop < 0 else stop
            mark(index, stop)
            index = stop
        elif kind == "js" and byte == ord("/") and _regex_start(body, mask, index, REGEX_KEYWORDS):
            regex_stop = _regex_end(body, index)
            if regex_stop is None:
                index += 1
                continue
            mark(index, regex_stop)
            index = regex_stop
        else:
            index += 1
    return mask


def _rust_mask(body: bytes) -> list[bool]:
    mask = [True] * len(body)
    index, size = 0, len(body)

    def mark(start: int, stop: int) -> None:
        for position in range(start, min(stop, size)):
            mask[position] = False

    while index < size:
        byte, pair = body[index], body[index : index + 2]
        word_before = index > 0 and WORD.fullmatch(body[index - 1 : index])
        raw = None if word_before else re.match(rb'b?r(#*)"', body[index : index + 300])
        if pair == b"//":
            stop = body.find(b"\n", index)
            stop = size if stop < 0 else stop
        elif pair == b"/*":
            depth, stop = 1, index + 2
            while stop < size and depth:
                if body[stop : stop + 2] == b"/*":
                    depth, stop = depth + 1, stop + 2
                elif body[stop : stop + 2] == b"*/":
                    depth, stop = depth - 1, stop + 2
                else:
                    stop += 1
        elif raw:
            closing = b'"' + raw.group(1)
            found = body.find(closing, index + raw.end())
            stop = size if found < 0 else found + len(closing)
        elif byte == ord('"'):
            stop = _quoted(body, index, b'"', escapes=True, lines=True)
        elif byte == ord("'"):
            char_stop = _rust_char(body, index)
            if char_stop is None:
                index += 1
                continue
            stop = char_stop
        else:
            index += 1
            continue
        mark(index, stop)
        index = stop
    return mask


def _rust_char(body: bytes, start: int) -> int | None:
    if body[start + 1 : start + 2] == b"\\":
        stop = body.find(b"'", start + 2)
        newline = body.find(b"\n", start)
        return None if stop < 0 or (0 <= newline < stop) else stop + 1
    lead = body[start + 1] if start + 1 < len(body) else 0x0A
    width = 1 if lead < 0x80 else 2 if lead >> 5 == 0b110 else 3 if lead >> 4 == 0b1110 else 4
    if lead != 0x0A and body[start + 1 + width : start + 2 + width] == b"'":
        return start + 2 + width
    return None


def _ruby_mask(body: bytes) -> list[bool]:
    mask = [True] * len(body)
    index, size = 0, len(body)
    heredocs: list[tuple[bytes, bool]] = []

    def mark(start: int, stop: int) -> None:
        for position in range(start, min(stop, size)):
            mask[position] = False

    while index < size:
        byte = body[index]
        at_line_start = index == 0 or body[index - 1] == ord("\n")
        if byte == ord("\n") and heredocs:
            stop = _heredoc_end(body, index + 1, heredocs)
            heredocs = []
            mark(index + 1, stop)
            index = stop
            continue
        heredoc = HEREDOC.match(body, index) if byte == ord("<") else None
        if (
            heredoc
            and (heredoc.group(1) or heredoc.group(2) or heredoc.group(3).isupper())
            and _value_position(body, index)
        ):
            heredocs.append((heredoc.group(3), bool(heredoc.group(1))))
            mark(index, heredoc.end())
            index = heredoc.end()
            continue
        percent = PERCENT.match(body, index) if byte == ord("%") else None
        if percent and _value_position(body, index) and body[percent.end() : percent.end() + 1] not in (b" ", b"="):
            stop = _delimited(body, percent.end() - 1)
        elif at_line_start and body.startswith(b"=begin", index):
            found = re.compile(rb"^=end\b.*$", re.M).search(body, index)
            stop = size if found is None else found.end()
        elif byte == ord("#"):
            stop = body.find(b"\n", index)
            stop = size if stop < 0 else stop
        elif byte in b'"`':
            stop = _ruby_string(body, index)
        elif byte == ord("'"):
            stop = _quoted(body, index, b"'", escapes=True, lines=True)
        elif byte == ord("/") and _regex_start(body, mask, index, RUBY_REGEX_KEYWORDS):
            regex_stop = _regex_end(body, index)
            if regex_stop is None:
                index += 1
                continue
            stop = regex_stop
        else:
            index += 1
            continue
        mark(index, stop)
        index = stop
    return mask


def _value_position(body: bytes, index: int) -> bool:
    previous = index - 1
    while previous >= 0 and body[previous] in b" \t":
        previous -= 1
    if previous < 0 or body[previous] in b"\r\n(,=[{|&!?:;+-*/<>~^":
        return True
    return previous < index - 1 and WORD.fullmatch(body[previous : previous + 1]) is not None


def _heredoc_end(body: bytes, start: int, heredocs: Sequence[tuple[bytes, bool]]) -> int:
    index = start
    for terminator, indented in heredocs:
        while index < len(body):
            stop = body.find(b"\n", index)
            stop = len(body) if stop < 0 else stop
            line = body[index:stop].rstrip(b"\r")
            index = stop + 1
            if (line.strip() if indented else line) == terminator:
                break
    return min(index - 1, len(body)) if index <= len(body) else len(body)


def _ruby_string(body: bytes, start: int) -> int:
    quote, index = body[start], start + 1
    while index < len(body):
        byte = body[index]
        if byte == ord("\\"):
            index += 2
            continue
        if body[index : index + 2] == b"#{":
            depth, index = 1, index + 2
            while index < len(body) and depth:
                depth += {ord("{"): 1, ord("}"): -1}.get(body[index], 0)
                index += 1
            continue
        if byte == quote:
            return index + 1
        index += 1
    return len(body)


def _delimited(body: bytes, opening: int) -> int:
    open_byte = body[opening]
    close_byte = PAIRS.get(open_byte, open_byte)
    depth, index = 1, opening + 1
    while index < len(body):
        byte = body[index]
        if byte == ord("\\"):
            index += 2
            continue
        if byte == close_byte:
            depth -= 1
            if depth == 0:
                return index + 1
        elif byte == open_byte and close_byte != open_byte:
            depth += 1
        index += 1
    return len(body)


def _quoted(body: bytes, start: int, quote: bytes, *, escapes: bool, lines: bool) -> int:
    index = start + 1
    while index < len(body):
        byte = body[index]
        if escapes and byte == ord("\\"):
            index += 2
            continue
        if byte == quote[0]:
            return index + 1
        if byte == ord("\n") and not lines:
            return index
        index += 1
    return len(body)


def _regex_start(body: bytes, mask: list[bool], index: int, keywords: Iterable[bytes]) -> bool:
    previous = index - 1
    while previous >= 0 and body[previous] in b" \t":
        previous -= 1
    if previous < 0 or body[previous] in b"\r\n":
        return True
    if not mask[previous]:
        return False
    if body[previous] in REGEX_AFTER:
        return True
    word_end = previous + 1
    while previous >= 0 and WORD.fullmatch(body[previous : previous + 1]):
        previous -= 1
    return body[previous + 1 : word_end] in set(keywords)


def _regex_end(body: bytes, start: int) -> int | None:
    index, in_class = start + 1, False
    while index < len(body) and body[index] != ord("\n"):
        byte = body[index]
        if byte == ord("\\"):
            index += 2
            continue
        if byte == ord("["):
            in_class = True
        elif byte == ord("]"):
            in_class = False
        elif byte == ord("/") and not in_class:
            index += 1
            while index < len(body) and WORD.fullmatch(body[index : index + 1]):
                index += 1
            return index
        index += 1
    return None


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


def _display(data: bytes) -> str:
    text = " ".join(data.decode("utf-8", "replace").split())
    return text if len(text) <= DISPLAY_CHARS else text[: DISPLAY_CHARS - 3] + "..."
