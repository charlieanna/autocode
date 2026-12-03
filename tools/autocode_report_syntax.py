"""Remove bounded syntax defects from complete reports without changing any JSON value.

Three defects are corrected: a trailing comma before a closing delimiter, a duplicated
object separator (``},","status"`` or ``},""status"`` where ``},"status"`` was meant),
and a single unclosed ``}`` or ``]`` delimiter when only one placement is valid.

This is syntax normalization, never report acceptance. Missing values, separators,
wrappers and ambiguous closing delimiters remain model repairs. The caller preserves the
exact response and runs every ordinary schema, provenance and evidence check.
"""

from __future__ import annotations

import json
import re

try:
    from .autocode_report_bounds import MAX_REPORT_BYTES
except ImportError:
    from autocode_report_bounds import MAX_REPORT_BYTES

MAX_COMMAS = 32
MAX_STRAY = 4
TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|(?P<comma>,)(?=[ \t\r\n]*[}\]])', re.DOTALL)
# A duplicated separator between a nested object's close and the key that follows it:
# `},"status"` written as `},","status"` or `},""status"`. Only the stray text between
# the two groups is removed, so no key, value or structural delimiter changes.
STRAY_SEPARATOR = re.compile(r'(\}\s*,\s*)"(?:\s*,)?\s*(")')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate report key")
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError("Nonfinite report number")


def trailing_commas(text: str) -> tuple[dict, list[int]] | None:
    """Return one complete object and removed Unicode offsets, or decline the correction."""
    if len(text.encode("utf-8")) > MAX_REPORT_BYTES:
        return None
    offsets: list[int] = []
    for match in TOKENS.finditer(text):
        if match.group("comma") is None:
            continue
        before = text[: match.start()].rstrip()
        if not before or before[-1] in "{[:," or len(offsets) == MAX_COMMAS:
            return None
        offsets.append(match.start())
    if not offsets:
        return None
    parts, start = [], 0
    for offset in offsets:
        parts.append(text[start:offset])
        start = offset + 1
    corrected = "".join([*parts, text[start:]])
    try:
        value = json.loads(corrected, object_pairs_hook=_unique, parse_constant=_nonfinite)
    except (ValueError, RecursionError):
        return None
    return (value, offsets) if isinstance(value, dict) else None


def stray_object_separators(text: str) -> tuple[dict, list[int]] | None:
    """Return one complete object and the removed Unicode offsets, or decline the correction.

    No string mask decides what is editable: the defect desyncs any quote pairing, and a
    string value cannot contain this shape unescaped anyway. The bound and the requirement
    that the correction yield exactly one object are what keep it narrow; a correction that
    changed meaning still fails the caller's ordinary schema and evidence checks.
    """
    if len(text.encode("utf-8")) > MAX_REPORT_BYTES:
        return None
    offsets: list[int] = []
    parts, start = [], 0
    for index, match in enumerate(STRAY_SEPARATOR.finditer(text)):
        if index == MAX_STRAY:
            return None
        first, last = match.end(1), match.start(2)
        parts.append(text[start:first])
        offsets.extend(range(first, last))
        start = last
    if not offsets:
        return None
    parts.append(text[start:])
    try:
        value = json.loads("".join(parts), object_pairs_hook=_unique, parse_constant=_nonfinite)
    except (ValueError, RecursionError):
        return None
    return (value, offsets) if isinstance(value, dict) else None


def _resolve_ref(subschema: dict, root_schema: dict) -> dict:
    seen: set[str] = set()
    current: object = subschema
    while isinstance(current, dict) and isinstance(current.get("$ref"), str):
        ref = current["$ref"]
        if ref in seen or not ref.startswith("#/"):
            break
        seen.add(ref)
        target: object = root_schema
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, dict) or part not in target:
                target = None
                break
            target = target[part]
        if not isinstance(target, dict):
            break
        merged = {k: v for k, v in current.items() if k != "$ref"}
        current = {**target, **merged} if merged else target
    return current if isinstance(current, dict) else {}


def _owns_keys(value: object, subschema: object, root_schema: dict) -> bool:
    """Verify recursive object-key ownership without checking leaf value types."""
    if isinstance(subschema, bool):
        return subschema
    if not isinstance(subschema, dict):
        return True
    subschema = _resolve_ref(subschema, root_schema)
    branches = subschema.get("allOf")
    if isinstance(branches, list) and not all(_owns_keys(value, branch, root_schema) for branch in branches):
        return False
    for combinator in ("anyOf", "oneOf"):
        branches = subschema.get(combinator)
        if isinstance(branches, list) and not any(_owns_keys(value, branch, root_schema) for branch in branches):
            return False
    if isinstance(value, dict):
        schema_type = subschema.get("type")
        if schema_type is not None:
            allowed = {schema_type} if isinstance(schema_type, str) else set(schema_type)
            if "object" not in allowed:
                return False
        required = subschema.get("required")
        if isinstance(required, list) and any(req not in value for req in required if isinstance(req, str)):
            return False
        raw_props = subschema.get("properties")
        props = raw_props if isinstance(raw_props, dict) else {}
        additional = subschema.get("additionalProperties", True)
        for key, child in value.items():
            if key in props:
                if not _owns_keys(child, props[key], root_schema):
                    return False
            elif additional is False or (
                isinstance(additional, dict) and not _owns_keys(child, additional, root_schema)
            ):
                return False
        return True
    if isinstance(value, list):
        schema_type = subschema.get("type")
        if schema_type is not None:
            allowed = {schema_type} if isinstance(schema_type, str) else set(schema_type)
            if "array" not in allowed:
                return False
        items = subschema.get("items")
        if isinstance(items, dict):
            return all(_owns_keys(item, items, root_schema) for item in value)
        return True
    return True


def unclosed_delimiter(text: str, schema: dict | None = None) -> tuple[dict, list[dict]] | None:
    """Recover one complete JSON object missing a single ``}`` or ``]`` when unambiguous."""
    if len(text.encode("utf-8")) > MAX_REPORT_BYTES:
        return None
    stripped = text.lstrip()
    if not stripped or stripped[0] != "{":
        return None
    stack: list[str] = []
    boundaries: list[tuple[int, str]] = []
    in_string = False
    escaped = False
    started = False
    implicit_closer: str | None = None
    implicit_limit: int | None = None
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            elif ord(char) < 0x20:
                return None
            continue
        if started and not stack:
            if not char.isspace():
                return None
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            started = True
            stack.append("}")
        elif char == "[":
            stack.append("]")
        elif char == ",":
            if len(stack) >= 2 and implicit_closer is None:
                boundaries.append((index, stack[-1]))
        elif char in "}]":
            if len(stack) >= 2 and implicit_closer is None and stack[-1] == char:
                boundaries.append((index, stack[-1]))
            if stack and stack[-1] == char:
                stack.pop()
            elif implicit_closer is None and len(stack) >= 2 and stack[-2] == char:
                implicit_closer = stack[-1]
                implicit_limit = index
                boundaries.append((index, implicit_closer))
                stack.pop()
                stack.pop()
            else:
                return None
    if in_string:
        return None
    if implicit_closer is not None:
        if stack:
            return None
        closer = implicit_closer
        offsets = [
            pos for pos, kind in boundaries if kind == closer and (implicit_limit is None or pos <= implicit_limit)
        ]
    else:
        if len(stack) != 1:
            return None
        closer = stack[0]
        offsets = [pos for pos, kind in boundaries if kind == closer]
        offsets.append(len(text))
    candidates: dict[str, tuple[dict, int]] = {}
    for pos in offsets:
        repaired = text[:pos] + closer + text[pos:]
        try:
            parsed = json.loads(repaired, object_pairs_hook=_unique, parse_constant=_nonfinite)
        except (ValueError, RecursionError):
            continue
        if not isinstance(parsed, dict):
            continue
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        candidates.setdefault(canonical, (parsed, pos))
    viable = [
        (parsed, pos) for parsed, pos in candidates.values() if schema is None or _owns_keys(parsed, schema, schema)
    ]
    if len(viable) != 1:
        return None
    value, pos = viable[0]
    return value, [{"offset": pos, "text": closer}]
