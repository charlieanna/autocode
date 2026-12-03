"""Bounded edits to a pinned rejected report, before full validation.

This is an optional wire format, not a report validator or a source of authority.
The caller retains the raw response and validates the reconstructed complete report.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

try:
    from . import autocode_report_text_edits as text_edits
    from .autocode_util import atomic_json, file_hash, model_output_schema, validate_schema
except ImportError:
    import autocode_report_text_edits as text_edits
    from autocode_util import atomic_json, file_hash, model_output_schema, validate_schema

KEY = "repair_report"
META = "x-autocode-report-edits"
PLANNING_STAGES = frozenset({"requirements_gather", "draft_plan", "revise_plan"})
REVIEW_STAGES = frozenset({"tester", "review_completion", "review_checkpoint"})
STAGES = PLANNING_STAGES | REVIEW_STAGES
MAX_EDIT_VALUE_BYTES = 128 * 1024
RULE = (
    "BOUNDED REPORT EDITS. When the output schema offers repair_report, prefer that form for a small correction: "
    "return only repair_report with the exact rejected_report.sha256 and up to 32 edits. Each edit has op, path "
    'and value_json, a JSON-encoded string (use the literal string "null" for remove). Paths are nonempty '
    "arrays of object keys or array indices. "
    "Use add for an absent object field or array append; remove only an existing field/item; replace only an existing "
    "field/item. To add missing array items, use add at the original length and consecutive indices thereafter. "
    "Every path uses original array indices, before any removals; insertion before existing items, gaps and overlapping "
    "paths are forbidden. For an extra array item, remove the item instead of rewriting the array. "
    "The runner applies edits to the complete "
    "pinned rejected_report.content and then runs every ordinary schema, provenance, protected-contract and "
    "evidence check. This does not authorize changed requirements, approvals or invented execution. "
    "A complete corrected report is also accepted as the value of repair_report without sha256 or edits. "
    "Earlier instructions to return a complete report also permit this exact-bound edit form; it retains "
    "every unedited value.\n"
)


def starts_with_envelope(text: str) -> bool:
    """Whether raw malformed text begins with a ``repair_report`` wrapper."""
    if not isinstance(text, str):
        return False
    stripped = text.lstrip()
    if stripped.startswith("```"):
        newline = stripped.find("\n")
        stripped = stripped[newline + 1 :].lstrip() if newline >= 0 else ""
    return bool(re.match(r'^\{\s*"repair_report"\s*:', stripped))


def eligible(stage, source):
    return bool(
        stage in STAGES
        and not source.get("truncated")
        and not source.get("repair_response")
        and (
            source.get("format") == "json"
            and isinstance(source.get("content"), dict)
            and KEY not in source["content"]
            or text_edits.eligible(source)
        )
        and isinstance(source.get("sha256"), str)
        and len(source["sha256"]) == 64
    )


def instruction(stage, source):
    if not eligible(stage, source):
        return ""
    return text_edits.RULE if source.get("format") == "text" else RULE


def validation_schema(schema):
    if META not in schema:
        return schema
    original = copy.deepcopy(schema)
    metadata = original.pop(META)
    if isinstance(metadata, dict) and isinstance(metadata.get("original_schema"), dict):
        return copy.deepcopy(metadata["original_schema"])
    repair = original.get("properties", {}).get(KEY, {})
    branches = repair.get("anyOf") if isinstance(repair, dict) else None
    if isinstance(branches, list) and len(branches) == 2:
        report = copy.deepcopy(branches[1])
        if metadata["required"] is None:
            report.pop("required", None)
        else:
            report["required"] = metadata["required"]
        return report
    original["properties"].pop(KEY)
    if metadata["required"] is None:
        original.pop("required", None)
    else:
        original["required"] = metadata["required"]
    return original


def prepare(schema_path, source, stage):
    """Save an offer beside its pinned input; old/full-report schemas stay usable."""
    if not eligible(stage, source):
        return schema_path
    original = validation_schema(json.loads(Path(schema_path).read_text()))
    if (
        original.get("type") != "object"
        or not isinstance(original.get("properties"), dict)
        or KEY in original["properties"]
    ):
        return schema_path
    path = {
        "type": "array",
        "minItems": 1,
        "maxItems": 32,
        "items": {"anyOf": [{"type": "string"}, {"type": "integer", "minimum": 0}]},
    }
    edit = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "op": {"type": "string", "enum": ["add", "remove", "replace"]},
            "path": path,
            "value_json": {"type": "string", "maxLength": MAX_EDIT_VALUE_BYTES},
        },
        "required": ["op", "path", "value_json"],
    }
    text_mode = source.get("format") == "text"
    field = "text_edits" if text_mode else "edits"
    operations = text_edits.schema() if text_mode else {"type": "array", "minItems": 1, "maxItems": 32, "items": edit}
    patch = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "sha256": {"type": "string", "const": source["sha256"]},
            field: operations,
        },
        "required": ["sha256", field],
    }
    # OpenAI-compatible structured output requires every object property to be
    # required. Wrap either accepted report form under one required property so
    # the model can return a patch or a full corrected report without weakening
    # the wire schema or duplicating nullable placeholders across the report.
    offer = {
        "type": "object",
        "properties": {KEY: {"anyOf": [patch, original]}},
        "required": [KEY],
        "additionalProperties": False,
    }
    metadata = {
        "required": original.get("required"),
        "source_path": source["path"],
        "sha256": source["sha256"],
        "stage": stage,
        "format": source["format"],
    }
    target = Path(source["path"]).with_name(Path(source["path"]).stem + ".repair-edits.schema.json")
    wire_schema = model_output_schema(offer)
    metadata["original_schema"] = copy.deepcopy(original)
    wire_schema[META] = metadata
    atomic_json(target, wire_schema)
    return target


def _where(path) -> str:
    return json.dumps(path, ensure_ascii=False)


def _no_step(path, depth, current, part) -> str:
    """Why ``path[depth]`` cannot be taken from ``current``, naming what the report holds there.

    One sentence for every kind of miss, so a repair that guessed a path learns the actual shape:
    a live repair (2026-11-16) indexed an object by number and was told only that "insertion before
    existing array items is forbidden", then ran out of attempts."""
    at = f"Report edit path {_where(path)}: {_where(path[:depth]) if depth else 'the report'}"
    if isinstance(current, dict):
        fields = ", ".join(list(current)[:12]) or "none"
        if type(part) is int:
            return f"{at} is an object, not an array, so it has no index {part}; its fields are: {fields}"
        return f"{at} has no field {part!r}; its fields are: {fields}"
    if isinstance(current, list):
        if type(part) is int:
            return f"{at} is an array of {len(current)} items, so index {part} is out of range"
        return f"{at} is an array of {len(current)} items; address an item by its index, not {part!r}"
    kind = (
        "null"
        if current is None
        else "a boolean"
        if isinstance(current, bool)
        else "a string"
        if isinstance(current, str)
        else "a number"
    )
    return f"{at} is {kind}, which has no fields or items"


def _parent(root, path):
    current = root
    for depth, part in enumerate(path[:-1]):
        if (
            isinstance(current, dict)
            and isinstance(part, str)
            and part in current
            or isinstance(current, list)
            and type(part) is int
            and 0 <= part < len(current)
        ):
            current = current[part]
        else:
            raise ValueError(_no_step(path, depth, current, part))
    return current, path[-1]


def _bad_target(path, op, parent, key) -> str:
    """Why ``op`` cannot act at ``path``, whose parent exists."""
    if op not in ("add", "remove", "replace"):
        return f"Report edit path {_where(path)}: unknown operation {op!r}; use add, remove or replace"
    if isinstance(parent, list) and type(key) is int:
        if op == "add":
            return (
                f"Report edit path {_where(path)}: add at index {key} of an array of {len(parent)} items would "
                f"insert before existing array items, which is forbidden; append at index {len(parent)}, or "
                "replace the existing item"
            )
        return (
            f"Report edit path {_where(path)}: {op} needs an existing item, and the array has {len(parent)} "
            f"items, so index {key} is out of range"
        )
    return _no_step(path, len(path) - 1, parent, key)


def _schema_is_prose_string(schema, path) -> bool:
    """Whether ``schema`` declares ``path`` as a plain string property (no enum/const)."""
    node = schema
    for part in path:
        if isinstance(part, str) and isinstance(node, dict) and node.get("type") == "object":
            node = (node.get("properties") or {}).get(part)
        elif type(part) is int and part >= 0 and isinstance(node, dict) and node.get("type") == "array":
            node = node.get("items")
        else:
            return False
    return isinstance(node, dict) and node.get("type") == "string" and "enum" not in node and "const" not in node


def _plain_text(parent, key, op, path, text, schema=None):
    """The text itself, when an edit sets a text field with text that is not JSON.

    value_json is JSON, so new text needs its own quotes (``"\\"new summary\\""``). Models often
    send the bare text instead: a 2026-11-11 Requirements repair removed seven requirements
    correctly and lost the whole attempt, and another two minutes, to a bare-text summary. The
    field already holds text (or the stage schema declares the added property as plain string), so
    the text can only mean itself; the complete report still passes every check. Anything else that
    is not JSON (text for a list or number, a broken quoted string, an added field whose type is
    unknown) stays refused, with the fix in the message.
    """
    if not text.lstrip().startswith('"'):
        if op == "replace" and (
            isinstance(parent, dict)
            and isinstance(key, str)
            and isinstance(parent.get(key), str)
            or isinstance(parent, list)
            and type(key) is int
            and 0 <= key < len(parent)
            and isinstance(parent[key], str)
        ):
            return text
        if (
            op == "add"
            and isinstance(parent, dict)
            and isinstance(key, str)
            and key not in parent
            and _schema_is_prose_string(schema, path)
        ):
            return text
    raise ValueError(
        f"Report edit {op} {json.dumps(path)} has value_json that is not JSON: value_json is one JSON value, "
        'so text needs its own quotes ("\\"new text\\""), and remove uses "null"'
    )


def _patch_validation_schema(patch_schema):
    """Relax wire-only value_json requirement on remove edits during patch decoding."""
    relaxed = copy.deepcopy(patch_schema)
    edits = (relaxed.get("properties") or {}).get("edits") if isinstance(relaxed, dict) else None
    item = edits.get("items") if isinstance(edits, dict) else None
    props = item.get("properties") if isinstance(item, dict) else None
    if isinstance(item, dict) and isinstance(props, dict) and "value_json" in props:
        props["value_json"] = {"anyOf": [copy.deepcopy(props["value_json"]), {"type": "null"}]}
        if isinstance(item.get("required"), list):
            item["required"] = [key for key in item["required"] if key != "value_json"]
    return relaxed


def apply(base, edits, schema=None):
    """Apply disjoint edits against original indices; append and then remove array items last."""
    result = copy.deepcopy(base)
    seen = []
    removals = {}
    additions = {}
    for edit in edits:
        path, op = edit["path"], edit["op"]
        undecoded = None
        if "value_json" in edit and "value" not in edit:
            encoded = edit["value_json"]
            if op == "remove" and encoded is None:
                value = None
            elif not isinstance(encoded, str) or len(encoded.encode("utf-8")) > MAX_EDIT_VALUE_BYTES:
                raise ValueError("Report edit value_json must be a bounded JSON string")
            else:
                try:
                    value = json.loads(encoded)
                except (json.JSONDecodeError, TypeError):
                    value, undecoded = None, encoded
        elif "value" in edit and "value_json" not in edit:
            # Reports already saved with the previous wire schema keep working.
            value = edit["value"]
        elif op == "remove" and "value_json" not in edit and "value" not in edit:
            value = None
        else:
            raise ValueError("Report edit must contain exactly one of value_json or legacy value")
        if not path or any(type(part) not in (str, int) or type(part) is int and part < 0 for part in path):
            raise ValueError("Report edits require a nonempty typed path")
        if any(path[: len(old)] == old or old[: len(path)] == path for old in seen):
            raise ValueError("Report edit paths overlap")
        seen.append(path)
        parent, key = _parent(result, path)
        if undecoded is not None:
            value = _plain_text(parent, key, op, path, undecoded, schema=schema)
        if isinstance(parent, dict) and isinstance(key, str):
            exists = key in parent
            if op == "add" and exists:
                raise ValueError(f"Report edit path {_where(path)}: add needs an absent field; use replace for {key!r}")
            if op in ("remove", "replace") and not exists:
                fields = ", ".join(list(parent)[:12]) or "none"
                raise ValueError(
                    f"Report edit path {_where(path)}: {op} needs an existing field, and {key!r} is absent; "
                    f"the fields there are: {fields}"
                )
            if op == "remove":
                if value is not None:
                    raise ValueError("Report remove edit must have null value")
                del parent[key]
            elif op in ("add", "replace"):
                parent[key] = copy.deepcopy(value)
            else:
                raise ValueError(_bad_target(path, op, parent, key))
        elif isinstance(parent, list) and type(key) is int and key >= len(parent) and op == "add":
            additions.setdefault(id(parent), (parent, {}))[1][key] = copy.deepcopy(value)
        elif isinstance(parent, list) and type(key) is int and 0 <= key < len(parent) and op in ("replace", "remove"):
            if op == "replace":
                parent[key] = copy.deepcopy(value)
            else:
                if value is not None:
                    raise ValueError("Report remove edit must have null value")
                # Keep every later path bound to the pinned source's indices.
                # Overlap checks above forbid edits inside a removed item.
                removals.setdefault(id(parent), (parent, []))[1].append(key)
        else:
            raise ValueError(_bad_target(path, op, parent, key))
    for parent, items in additions.values():
        indices = sorted(items)
        if indices != list(range(len(parent), len(parent) + len(indices))):
            raise ValueError("Report array additions must use consecutive indices starting at the original length")
        parent.extend(items[index] for index in indices)
    for parent, indices in removals.values():
        for index in sorted(indices, reverse=True):
            del parent[index]
    return result


def expand(value, record):
    """Expand only an offered, source-bound response; caller validates all semantics."""
    if not isinstance(value, dict):
        return value
    bare_patch = set(value) == {"sha256", "edits"}
    if KEY not in value and not bare_patch:
        return value
    schema = json.loads(Path(record["schema"]).read_text())
    meta = schema.get(META)
    if not record.get("report_only") or not isinstance(meta, dict) or meta.get("stage") not in STAGES:
        raise ValueError("Report edits were not offered for this attempt")
    if str(record.get("stage", "")).removesuffix("_report_repair") != meta["stage"]:
        raise ValueError("Report edits belong to a different stage")
    if not bare_patch and set(value) != {KEY}:
        raise ValueError("Report edits cannot be mixed with a full report")
    offered = schema["properties"][KEY]
    branches = offered.get("anyOf") if isinstance(offered, dict) else None
    if bare_patch:
        if (
            meta.get("format") != "json"
            or schema.get("required") != [KEY]
            or set(schema["properties"]) != {KEY}
            or not isinstance(branches, list)
            or len(branches) != 2
            or not isinstance(branches[0], dict)
            or set(branches[0].get("properties", {})) != {"sha256", "edits"}
            or set(branches[0].get("required", [])) != {"sha256", "edits"}
        ):
            raise ValueError("Bare report edits require the offered JSON patch protocol")
        # Normalize only the missing transport wrapper. The loader keeps the
        # original raw response; every existing patch and full-report gate follows.
        value = {KEY: value}
    if isinstance(branches, list) and len(branches) == 2:
        patch_schema = branches[0]
        try:
            validate_schema(value[KEY], _patch_validation_schema(patch_schema))
        except ValueError:
            if isinstance(value[KEY], dict) and set(value[KEY]) & set(patch_schema.get("properties", {})):
                # A malformed patch must never fall back to a full report.
                raise
            # Decode the transport before the ordinary loader validates the
            # complete report. Its schema compatibility checks authenticate
            # legacy criterion text against the approved contract, adopt bound
            # identity and normalize absent optional fields. Validating against
            # the generation schema here would bypass those existing rules.
            if not isinstance(value[KEY], dict):
                raise ValueError("A full repaired report must be an object") from None
            return value[KEY]
    else:
        # Saved reports from the earlier root-level patch schema remain valid.
        validate_schema(value[KEY], _patch_validation_schema(offered))
    source = Path(meta["source_path"])
    if source.is_symlink() or not source.is_file() or file_hash(source) != meta["sha256"]:
        raise ValueError("Pinned rejected report changed before applying edits")
    if value[KEY]["sha256"] != meta["sha256"]:
        raise ValueError("Report edits do not name the exact rejected source")
    text = source.read_text()
    if meta.get("format") == "text":
        if not text_edits.eligible({"format": "text", "content": text}):
            raise ValueError("Text edits require a complete malformed JSON source")
        result = text_edits.apply(text, value[KEY]["text_edits"])
        if KEY in result:
            raise ValueError("Text edits cannot reconstruct another repair envelope")
        return result
    base = json.loads(text)
    if not isinstance(base, dict) or KEY in base:
        raise ValueError("Report edits do not name the exact rejected object")
    return apply(base, value[KEY]["edits"], schema=validation_schema(schema))
