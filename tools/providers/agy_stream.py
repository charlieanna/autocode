"""Translate one headless ``agy --input-format stream-json --output-format stream-json`` stage into Codex events.

The built-in Antigravity provider (``providers/agy.py``) launches every stage as::

    python -I agy_stream.py [--schema PATH] [--raw PATH] [--report PATH] -- AGY --model MODEL ...

This program reads the stage prompt from its inherited standard input, sends it to Antigravity CLI as one
``stream-json`` user event (avoiding argv length limits), optionally passes a Gemini-compatible copy of
``--schema`` via ``--json-schema``, and writes only Codex-shaped rows to standard output, one JSON object
per line: ``thread.started``, ``turn.started``, ``item.started``/``item.updated``/``item.completed`` and
one terminal ``turn.completed`` or ``turn.failed`` (an ``error`` row before an authentication failure).

- Antigravity CLI's ``stream-json`` rows are ``init``, ``step_update`` (``user_input``, ``agent_response``,
  ``tool``, ``finish``, ``checkpoint``) and one ``result`` carrying ``status``, ``response``, optional
  ``structured_output``, ``error`` and ``usage``.
- A ``run_command`` tool call reports its exit code in Antigravity CLI's own anchored output header
  (``Created At: ...\\nCompleted At: ...\\nCommand exited with code N.``). The exit code is taken only
  when the tool step finishes with ``state == "DONE"``, carries no tool error, and starts with that header;
  denied, interrupted or unheaded commands record ``exit_code: null`` so no evidence check accepts them.
- Native file-read calls (``read_file``, ``view_file``) and search calls (``grep_search``) are mapped to
  ``Read`` / ``Grep`` ``tool_call`` items with full paths in ``display_input`` so code-citation verification
  reads them directly. When ``stream-json`` truncates long ``tool_info.parameters`` strings at 512 characters
  with ``…``, the full tool arguments are recovered from Antigravity CLI's own ``transcript_full.jsonl``.
- ``--schema PATH`` is sanitized before ``agy --json-schema`` by stripping empty-string entries from
  ``enum`` arrays (preserving the allowed values in ``description``), because Google's Gemini function
  declaration API rejects empty strings inside ``enum``; AutoCode still validates the returned report
  against the full original schema locally.
- The report is taken from ``result.structured_output`` when it is a JSON object, else parsed from the
  final message text. ``--report PATH`` receives it atomically once the turn completes.
- Nothing is ever written to standard error: the runner merges it into the stage's event log, where one
  non-JSON line would defeat the output-cap check.

Standard library only; it imports nothing from AutoCode, so it runs under ``python -I``.
Reviewer rule: a change to what these rows mean bumps ``providers.agy.ADAPTER``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPORT_ITEM = "structured_output"
RESULT_TEXT_ITEM = "result_text"
ITEM_PREFIX = "item_"
THROTTLE_SECONDS = 2.0
ITEM_TEXT_LIMIT = 16 * 1024
OUTPUT_LIMIT = 64 * 1024  # head and tail of a command's output each
RESULT_TEXT_LIMIT = 64 * 1024
RAW_LIMIT = 64 * 1024 * 1024
STDERR_LIMIT = 16 * 1024
DISPLAY_LIMIT = 200
SHELL_TOOL = "run_command"
READ_TOOLS = frozenset({"read_file", "view_file"})
GREP_TOOLS = frozenset({"grep_search"})
FILE_TOOLS = {
    "write_file": "add",
    "write_to_file": "add",
    "edit_file": "update",
    "replace_file_content": "update",
    "multi_replace_file_content": "update",
    "sed_file": "update",
    "notebook_edit": "update",
}
PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "file_path", "path")
DISPLAY_KEYS = (
    ("Path", "path"),
    ("DirectoryPath", "path"),
    ("SearchDirectory", "path"),
    ("SearchPath", "path"),
    ("Pattern", "pattern"),
    ("Query", "query"),
    ("Url", "url"),
    ("file_path", "file_path"),
    ("path", "path"),
    ("pattern", "pattern"),
    ("query", "query"),
    ("url", "url"),
    ("description", "description"),
)
UNKNOWN_EXIT = "Antigravity CLI did not report a completed exit code for this command"
_TRUNCATED_OUTPUT = re.compile(
    r"\AThe tool's output was truncated due to being too long\."
    r" You can find the full output in a file at file://[^\r\n]+\r?\n\r?\n"
    r"Here is a preview with the middle of the output truncated:\r?\n"
)
_CMD_HEADER = re.compile(
    r"\A(?:The tool's output was truncated due to being too long\."
    r" You can find the full output in a file at file://[^\r\n]+\r?\n\r?\n"
    r"Here is a preview with the middle of the output truncated:\r?\n)?"
    r"(?:Created At: [^\r\n]*\r?\nCompleted At: [^\r\n]*\r?\n)?"
    r"Command exited with code (\d+)\.\r?\n"
    r"(?:\r?\n(?:Command output:\r?\n|No output from the command\.?\r?\n?))?"
)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_FENCED = re.compile(r"\A```[A-Za-z]*\s*\n(.*)\n```\Z", re.DOTALL)
_AUTH = re.compile(
    r"(?i)please sign in|authentication required|not authenticated|unauthenticated|permission_denied|\b401\b|\b403\b"
)
_QUOTA = re.compile(
    r"(?i)ai credits balance is too low|credits balance|quota|exhausted your capacity|usage limit|credit limit"
)
_RATE_LIMIT = re.compile(r"(?i)\b429\b|rate limit")
_NOTICES = re.compile(r"(?i)^(warning: --mode |fetching available models)")
_SAFE_SESSION = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_ELLIPSIS = "\u2026"
TRANSCRIPT_FLUSH_RETRIES = 3
TRANSCRIPT_FLUSH_DELAY = 0.02


def _default_agy_home() -> Path:
    root = os.environ.get("HOME") or str(Path.home())
    return Path(root) / ".gemini" / "antigravity-cli"


def _has_truncated_param(params: dict) -> bool:
    return any(isinstance(value, str) and value.endswith(_ELLIPSIS) for value in params.values())


def _args_match_truncated(stream_params: dict, full_args: dict) -> bool:
    for key, value in stream_params.items():
        full_val = full_args.get(key)
        if isinstance(value, str) and value.endswith(_ELLIPSIS):
            if not isinstance(full_val, str) or not full_val.startswith(value[:-1]):
                return False
        elif full_val != value:
            return False
    return True


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _first_str(mapping: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def bound(text: str, limit: int = OUTPUT_LIMIT) -> str:
    """The first and last ``limit`` characters of ``text``, with what was left out in between."""
    if len(text) <= 2 * limit:
        return text
    return f"{text[:limit]}\n[… {len(text) - 2 * limit} characters omitted …]\n{text[-limit:]}"


def _prefix_bytes(text: str, limit: int) -> str:
    return text.encode("utf-8")[:limit].decode("utf-8", "ignore")


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def _completed(identifier: str, kind: str, text: str) -> dict:
    return {"type": "item.completed", "item": {"id": identifier, "type": kind, "text": text}}


def report_object(text: str) -> dict | None:
    """The report in a final message: one JSON object, bare or as the whole message in one fenced block."""
    body = text.strip()
    fenced = _FENCED.match(body)
    if fenced:
        body = fenced.group(1).strip()
    if not body.startswith("{"):
        return None
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def sanitize_schema(node: Any) -> Any:
    """Return a Gemini-API-compatible copy of ``node`` for ``agy --json-schema``.

    Google's Gemini function-declaration validator rejects empty strings inside ``enum`` arrays
    (HTTP 400 ``INVALID_ARGUMENT: enum[0]: cannot be empty``). Removing such ``enum`` constraints
    on the wire copy while recording the allowed values in ``description`` lets ``agy`` accept
    bound stage schemas; AutoCode still validates the finished report against the full original schema.
    """
    if isinstance(node, list):
        return [sanitize_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {key: sanitize_schema(value) for key, value in node.items()}
    enum = out.get("enum")
    if isinstance(enum, list) and any(item == "" for item in enum):
        out.pop("enum")
        non_empty = [str(item) for item in enum if item != ""]
        note = (
            'Must be "" (empty string) or one of: ' + ", ".join(non_empty) + "."
            if non_empty
            else 'Must be an empty string ("").'
        )
        prior = out.get("description")
        out["description"] = f"{prior} {note}".strip() if isinstance(prior, str) and prior.strip() else note
    return out


def usage_of(raw: Any) -> dict | None:
    """Antigravity CLI's ``result.usage`` in Codex terms.

    In Antigravity CLI 1.5, ``input_tokens`` is uncached (fresh) input tokens and ``cache_read_tokens``
    is reported separately (``input_tokens + output_tokens == total_tokens``). AutoCode's Codex usage
    contract sets ``input_tokens`` to total input (``fresh + cached``), alongside ``fresh_input_tokens``
    and ``cached_input_tokens``.
    """
    if not isinstance(raw, dict):
        return None
    fresh = _count(raw.get("input_tokens"))
    cached = _count(raw.get("cache_read_tokens"))
    out = _count(raw.get("output_tokens"))
    thinking = _count(raw.get("thinking_tokens"))
    usage: dict[str, int] = {}
    if fresh is not None:
        usage["fresh_input_tokens"] = fresh
        if cached is not None:
            usage["cached_input_tokens"] = cached
            usage["input_tokens"] = fresh + cached
        else:
            usage["input_tokens"] = fresh
    if out is not None:
        usage["output_tokens"] = out
    if thinking is not None:
        usage["reasoning_output_tokens"] = thinking
    return usage or None


def parse_command_output(
    raw_output: str, *, failed: bool, error_message: str = ""
) -> tuple[int | None, str, str | None]:
    """Extract ``(exit_code, clean_output, unknown_reason)`` from a ``run_command`` tool step."""
    if failed:
        output = raw_output
        if error_message and error_message not in output:
            output = f"{output}\n{error_message}" if output else error_message
        return None, output, error_message or UNKNOWN_EXIT
    match = _CMD_HEADER.match(raw_output)
    if match:
        code = int(match.group(1))
        body = raw_output[match.end() :]
        return code, body, None
    return None, raw_output, UNKNOWN_EXIT


def stderr_reason(tail: str) -> str:
    """What Antigravity CLI said on standard error, without startup notices or session ids."""
    lines = []
    for line in _ANSI.sub("", tail or "").splitlines():
        stripped = line.strip()
        if not stripped or _NOTICES.match(stripped):
            continue
        lines.append(stripped)
    return _UUID.sub("<session>", " ".join(lines))[-500:]


class Translator:
    """Antigravity CLI stream-json rows in, Codex rows out. Tests drive it without processes."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        agy_home: Path | None = None,
    ) -> None:
        self.clock = clock
        self.session_id: str | None = None
        self.ignored_lines = 0
        self.answer: str | None = None  # the completed report text, once the turn succeeds
        self._agy_home = agy_home
        self._next = 0
        self._mixed = False
        self._result: dict | None = None
        self._text: dict = self._new_text()
        self._text_step: int | None = None
        self._final = ""
        self._tools: dict[str, dict] = {}
        self._truncated_tools: set[str] = set()
        self._transcript_offset = 0
        self._transcript_by_step: dict[int, list[Any]] = {}
        self._transcript_calls: list[list[Any]] = []

    # -- input ---------------------------------------------------------------------------------

    def feed_line(self, line: str) -> list[dict]:
        if not line.strip():
            return []
        try:
            row = json.loads(line)
        except ValueError:
            self.ignored_lines += 1
            return []
        if not isinstance(row, dict):
            self.ignored_lines += 1
            return []
        return self.feed(row)

    def feed(self, row: dict) -> list[dict]:
        kind = row.get("event")
        if kind == "init":
            return self._on_init(row)
        if kind == "step_update":
            return self._on_step_update(_dict(row.get("step_update")))
        if kind == "result":
            self._result = _dict(row.get("result"))
            cid = self._result.get("conversation_id")
            if self.session_id is None and isinstance(cid, str) and cid:
                self.session_id = cid
            return []
        return []

    def _new_id(self) -> str:
        identifier = f"{ITEM_PREFIX}{self._next}"
        self._next += 1
        return identifier

    @staticmethod
    def _new_text() -> dict:
        return {"id": None, "text": "", "sent": 0, "at": None}

    def _on_init(self, row: dict) -> list[dict]:
        session = row.get("conversation_id")
        if not isinstance(session, str) or not session:
            return []
        if self.session_id is None:
            self.session_id = session
            return [{"type": "thread.started", "thread_id": session}, {"type": "turn.started"}]
        if session != self.session_id:
            self._mixed = True
        return []

    def _on_step_update(self, update: dict) -> list[dict]:
        step_type = update.get("step_type")
        if step_type == "agent_response":
            return self._on_agent_response(update)
        if step_type == "tool":
            return self._on_tool(update)
        return []

    def _on_agent_response(self, update: dict) -> list[dict]:
        step_index = update.get("step_index") if type(update.get("step_index")) is int else None
        piece = update.get("text_delta")
        state = update.get("state")
        rows: list[dict] = []
        if step_index is not None and self._text_step is not None and step_index != self._text_step:
            rows += self._close_text()
            self._final = ""
        if step_index is not None and self._text_step != step_index:
            self._text_step = step_index
            if not self._text["text"]:
                self._final = ""
        if isinstance(piece, str) and piece:
            rows += self._grow(piece)
        if state == "DONE":
            rows += self._close_text()
        return rows

    def _grow(self, piece: str) -> list[dict]:
        entry = self._text
        entry["text"] += piece
        self._final += piece
        rows: list[dict] = []
        while len(entry["text"].encode("utf-8")) > ITEM_TEXT_LIMIT:
            head = _prefix_bytes(entry["text"], ITEM_TEXT_LIMIT)
            rows.append(_completed(entry["id"] or self._new_id(), "agent_message", head))
            entry.update(id=None, text=entry["text"][len(head) :], sent=0, at=None)
        if entry["text"] and entry["id"] is None:
            entry["id"] = self._new_id()
        now = self.clock()
        if (
            entry["id"]
            and len(entry["text"]) > entry["sent"]
            and (entry["at"] is None or now - entry["at"] >= THROTTLE_SECONDS)
        ):
            entry["at"], entry["sent"] = now, len(entry["text"])
            rows.append(
                {"type": "item.updated", "item": {"id": entry["id"], "type": "agent_message", "text": entry["text"]}}
            )
        return rows

    def _close_text(self) -> list[dict]:
        entry, self._text = self._text, self._new_text()
        if not entry["text"]:
            return []
        return [_completed(entry["id"] or self._new_id(), "agent_message", entry["text"])]

    def _transcript_dir(self) -> Path | None:
        if not isinstance(self.session_id, str) or not _SAFE_SESSION.fullmatch(self.session_id):
            return None
        home = self._agy_home if self._agy_home is not None else _default_agy_home()
        return home / "brain" / self.session_id / ".system_generated" / "logs"

    def _read_transcript_delta(self) -> None:
        logs_dir = self._transcript_dir()
        if logs_dir is None:
            return
        transcript = logs_dir / "transcript_full.jsonl"
        with contextlib.suppress(OSError):
            if transcript.is_symlink() or not transcript.is_file():
                return
            with transcript.open("rb") as handle:
                handle.seek(self._transcript_offset)
                chunk = handle.read()
        if not chunk:
            return
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return
        self._transcript_offset += cut + 1
        for raw_line in chunk[: cut + 1].decode("utf-8", "replace").splitlines():
            if not raw_line.strip():
                continue
            try:
                entry = json.loads(raw_line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("type") != "PLANNER_RESPONSE":
                continue
            base = entry.get("step_index")
            calls = entry.get("tool_calls")
            if type(base) is not int or not isinstance(calls, list):
                continue
            for offset, call in enumerate(calls, 1):
                if not isinstance(call, dict):
                    continue
                call_name = call.get("name")
                call_args = call.get("args")
                if not isinstance(call_name, str) or not isinstance(call_args, dict):
                    continue
                record: list[Any] = [base, call_name, call_args, False]
                self._transcript_by_step[base + offset] = record
                self._transcript_calls.append(record)

    def _match_transcript(self, step_index: Any, name: str, params: dict) -> dict | None:
        self._read_transcript_delta()
        if type(step_index) is int:
            exact = self._transcript_by_step.get(step_index)
            if exact is not None and not exact[3] and exact[1] == name and _args_match_truncated(params, exact[2]):
                exact[3] = True
                return {**params, **exact[2]}
        for record in self._transcript_calls:
            base, call_name, call_args, claimed = record
            if claimed or call_name != name:
                continue
            if type(step_index) is int and base >= step_index:
                continue
            if _args_match_truncated(params, call_args):
                record[3] = True
                return {**params, **call_args}
        return None

    def _resolve_params(self, step_index: Any, name: str, params: dict, *, wait_for_flush: bool) -> tuple[dict, bool]:
        if not _has_truncated_param(params):
            return params, False
        matched = self._match_transcript(step_index, name, params)
        if matched is not None:
            return matched, False
        if wait_for_flush:
            logs_dir = self._transcript_dir()
            if logs_dir is not None and logs_dir.parent.exists():
                for _ in range(TRANSCRIPT_FLUSH_RETRIES):
                    time.sleep(TRANSCRIPT_FLUSH_DELAY)
                    matched = self._match_transcript(step_index, name, params)
                    if matched is not None:
                        return matched, False
        return params, True

    def _build_tool(self, name: str, params: dict, *, identifier: str | None = None) -> dict:
        if identifier is None:
            identifier = self._new_id()
        if name == SHELL_TOOL:
            command = params.get("CommandLine") if isinstance(params.get("CommandLine"), str) else ""
            return {"id": identifier, "type": "command_execution", "command": command}
        if name in FILE_TOOLS:
            path = _first_str(params, PATH_KEYS)
            return {"id": identifier, "type": "file_change", "changes": [{"path": path, "kind": FILE_TOOLS[name]}]}
        if name in READ_TOOLS:
            path = _first_str(params, PATH_KEYS)
            tool: dict[str, Any] = {"id": identifier, "type": "tool_call", "name": "Read"}
            if path:
                tool["display_input"] = {"file_path": path}
            return tool
        if name in GREP_TOOLS:
            tool = {"id": identifier, "type": "tool_call", "name": "Grep"}
            shown: dict[str, str] = {}
            path = _first_str(params, ("SearchPath", "Path", "path"))
            if path:
                shown["path"] = path
            query = _first_str(params, ("Query", "pattern", "query"))
            if query:
                shown["pattern"] = query[:DISPLAY_LIMIT]
            if shown:
                tool["display_input"] = shown
            return tool
        tool = {"id": identifier, "type": "tool_call", "name": name}
        shown = {}
        for src_key, dst_key in DISPLAY_KEYS:
            if dst_key in shown:
                continue
            value = params.get(src_key)
            if isinstance(value, str) and value.strip():
                shown[dst_key] = value if dst_key in ("path", "file_path") else value[:DISPLAY_LIMIT]
        if shown:
            tool["display_input"] = shown
        return tool

    def _on_tool(self, update: dict) -> list[dict]:
        step_index = update.get("step_index")
        key = str(step_index) if type(step_index) is int else f"tool_{self._next}"
        state = str(update.get("state") or "")
        info = _dict(update.get("tool_info"))
        name = str(update.get("tool_name") or info.get("name") or "tool")
        params = _dict(info.get("parameters"))
        rows: list[dict] = []
        if state == "ACTIVE":
            if key in self._tools:
                return []
            rows += self._close_text()
            self._final = ""
            self._text_step = None
            resolved, still_truncated = self._resolve_params(step_index, name, params, wait_for_flush=False)
            tool = self._build_tool(name, resolved)
            self._tools[key] = tool
            if still_truncated:
                self._truncated_tools.add(key)
            rows.append({"type": "item.started", "item": {**tool, "status": "in_progress"}})
            return rows
        if state in ("DONE", "ERROR", "CANCELED", "FAILED"):
            popped = self._tools.pop(key, None)
            was_truncated = key in self._truncated_tools
            self._truncated_tools.discard(key)
            if popped is None:
                rows += self._close_text()
                self._final = ""
                self._text_step = None
                resolved, _ = self._resolve_params(step_index, name, params, wait_for_flush=True)
                tool = self._build_tool(name, resolved)
            elif was_truncated:
                resolved, still_truncated = self._resolve_params(step_index, name, params, wait_for_flush=True)
                tool = popped if still_truncated else self._build_tool(name, resolved, identifier=popped["id"])
            else:
                tool = popped
            err_msg = _dict(info.get("error")).get("message")
            error_text = err_msg if isinstance(err_msg, str) else ""
            failed = state != "DONE" or bool(error_text)
            if tool["type"] == "command_execution":
                given_out = info.get("output")
                raw_out: str = given_out if isinstance(given_out, str) else ""
                if not failed and type(step_index) is int and step_index >= 0 and _TRUNCATED_OUTPUT.match(raw_out):
                    logs_dir = self._transcript_dir()
                    if logs_dir is not None:
                        step_file = logs_dir.parent / "steps" / str(step_index) / "output.txt"
                        with contextlib.suppress(OSError):
                            if not step_file.is_symlink() and step_file.is_file():
                                size = step_file.stat().st_size
                                if size <= 4 * OUTPUT_LIMIT:
                                    raw_out = step_file.read_text(encoding="utf-8", errors="replace")
                                else:
                                    with step_file.open("rb") as handle:
                                        head_b = handle.read(2 * OUTPUT_LIMIT)
                                        handle.seek(max(0, size - 2 * OUTPUT_LIMIT))
                                        tail_b = handle.read(2 * OUTPUT_LIMIT)
                                    raw_out = (
                                        head_b.decode("utf-8", "replace") + "\n" + tail_b.decode("utf-8", "replace")
                                    )
                exit_code, clean_out, unknown = parse_command_output(raw_out, failed=failed, error_message=error_text)
                item: dict[str, Any] = {
                    **tool,
                    "exit_code": exit_code,
                    "aggregated_output": bound(clean_out),
                    "status": "completed" if exit_code == 0 else "failed",
                }
                if unknown is not None:
                    item["exit_code_unknown"] = unknown
                rows.append({"type": "item.completed", "item": item})
                return rows
            rows.append({"type": "item.completed", "item": {**tool, "status": "failed" if failed else "completed"}})
            return rows
        return []

    # -- the terminal row ----------------------------------------------------------------------

    def _flush(self) -> list[dict]:
        rows = self._close_text()
        for tool in self._tools.values():
            rows.append({"type": "item.completed", "item": {**tool, "status": "failed"}})
        self._tools.clear()
        self._truncated_tools.clear()
        return rows

    def _terminal(self, exit_code: int, error: dict | None = None) -> dict:
        result = self._result or {}
        duration = result.get("duration_seconds")
        duration_ms = (
            int(round(duration * 1000))
            if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration >= 0
            else None
        )
        values = {
            "type": "turn.failed" if error else "turn.completed",
            "error": error,
            "usage": usage_of(result.get("usage")),
            "agy": {
                key: value
                for key, value in {
                    "session_id": self.session_id,
                    "status": result.get("status"),
                    "num_turns": _count(result.get("num_turns")),
                    "duration_ms": duration_ms,
                    "exit_code": exit_code,
                }.items()
                if value is not None and (not error or key in ("status", "exit_code"))
            },
        }
        return {key: value for key, value in values.items() if value is not None}

    def start_failure(self, executable: str, error: BaseException) -> dict:
        message = f"Antigravity CLI could not start at {executable}: {error}"[:500]
        return {"type": "turn.failed", "error": {"code": "provider_start_failed", "message": message}}

    def finish(self, exit_code: int, *, stderr_tail: str = "", terminated: bool = False) -> tuple[list[dict], int]:
        """The rows that end the stage and the translator's exit code (first match wins)."""
        failing = exit_code or 1
        said = stderr_reason(stderr_tail)
        result = self._result
        if self._mixed:
            message = "Antigravity CLI reported more than one conversation; the stage is uncertain"
            return self._flush() + [self._terminal(1, {"code": "session_changed", "message": message})], 1
        if result is not None and result.get("status") == "SUCCESS":
            rows = self._flush()
            structured = result.get("structured_output")
            given_response = result.get("response")
            response_text: str = given_response if isinstance(given_response, str) else ""
            report = (
                structured
                if isinstance(structured, dict)
                else (report_object(response_text) or report_object(self._final))
            )
            if report is not None:
                self.answer = _compact(report)
                rows.append(_completed(REPORT_ITEM, "agent_message", self.answer))
            else:
                fallback = (response_text or self._final).strip()
                if fallback:
                    self.answer = fallback[:RESULT_TEXT_LIMIT]
                    rows.append(_completed(RESULT_TEXT_ITEM, "agent_message", self.answer))
            return rows + [self._terminal(exit_code)], 0
        error_text = ""
        if result is not None:
            raw_error = result.get("error")
            error_text = str(raw_error or said or "no reason given")[:1000]
        elif said:
            error_text = said[:1000]
        if error_text and _AUTH.search(error_text):
            status_code = 403 if re.search(r"(?i)\b403\b|permission_denied", error_text) else 401
            message = (
                f"Antigravity CLI authentication failed ({error_text}); run `agy` in a terminal to sign in, then resume"
            )
            failure = {"code": "authentication_failed", "message": message}
            rejected = {
                "type": "error",
                "error": {"name": "AuthError", "message": message, "data": {"statusCode": status_code}},
            }
            return self._flush() + [rejected, self._terminal(exit_code, failure)], failing
        if error_text and _QUOTA.search(error_text):
            cleaned = re.sub(r"(?i)resource[_ ]exhausted", "", error_text).strip()
            failure = {"code": "usage_limit_reached", "message": f"Antigravity quota reached: {cleaned}"}
            return self._flush() + [self._terminal(exit_code, failure)], failing
        if error_text and _RATE_LIMIT.search(error_text):
            failure = {"code": "rate_limit_exceeded", "message": f"Antigravity API rate limit (429): {error_text}"}
            return self._flush() + [self._terminal(exit_code, failure)], failing
        if self.session_id is None and (result is None or not result.get("conversation_id")):
            message = f"Antigravity CLI exited {exit_code} before starting a session: {error_text or 'no output'}"
            return [self._terminal(exit_code, {"code": "provider_start_failed", "message": message})], failing
        if result is not None:
            status = str(result.get("status") or "ERROR")
            failure = {"code": "provider_error", "message": f"Antigravity CLI {status}: {error_text}"}
            return self._flush() + [self._terminal(exit_code, failure)], failing
        message = (
            f"Antigravity CLI stream ended without a result row (exit {exit_code}); the attempt is incomplete; "
            "review saved work before recovery."
        )
        rows = self._flush()
        rows.append(self._terminal(exit_code, {"code": "incomplete_turn", "message": message}))
        return rows, 143 if terminated else failing


# -- the process ---------------------------------------------------------------------------------


class _ArgumentError(Exception):
    pass


class _Sidecar:
    """The raw Antigravity rows, for people reading a stage after the fact."""

    def __init__(self, path: str | None) -> None:
        self.path = Path(path) if path else None
        self.size = 0
        self.handle: Any = None

    def write(self, row: dict) -> None:
        if self.path is None:
            return
        data = (_compact(row) + "\n").encode("utf-8")
        if self.size + len(data) > RAW_LIMIT:
            self.path = None
            return
        try:
            if self.handle is None:
                self.handle = self.path.open("ab")
            self.handle.write(data)
            self.handle.flush()
        except OSError:
            self.path = None
            return
        self.size += len(data)

    def close(self) -> None:
        if self.handle is not None:
            with contextlib.suppress(OSError):
                self.handle.close()


def _emit(row: dict) -> None:
    sys.stdout.write(_compact(row) + "\n")
    sys.stdout.flush()


def _parse(arguments: list[str]) -> tuple[dict[str, str], list[str]]:
    if "--" not in arguments:
        raise _ArgumentError("missing -- before the agy command line")
    split = arguments.index("--")
    head, agy = arguments[:split], arguments[split + 1 :]
    options: dict[str, str] = {}
    index = 0
    while index < len(head):
        name = head[index]
        if name not in ("--schema", "--raw", "--report") or name in options or index + 1 >= len(head):
            raise _ArgumentError(f"unexpected argument {name!r}")
        options[name] = head[index + 1]
        index += 2
    if not agy or "stream-json" not in agy:
        raise _ArgumentError("the agy command line must ask for --output-format stream-json")
    return options, agy


def _prepare_schema(schema_path: str, temp_dir: Path) -> Path:
    raw = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    cleaned = sanitize_schema(raw)
    out = temp_dir / "schema.json"
    out.write_text(_compact(cleaned), encoding="utf-8")
    return out


def _run(arguments: list[str]) -> int:
    options, command = _parse(arguments)
    prompt = sys.stdin.buffer.read().decode("utf-8", "replace")
    payload = (_compact({"event": "user", "message": {"content": prompt}}) + "\n").encode("utf-8")
    translator = Translator()
    raw = _Sidecar(options.get("--raw"))
    try:
        with tempfile.TemporaryDirectory(prefix="autocode-agy-schema-") as temp_name:
            launch_cmd = list(command)
            if options.get("--schema"):
                sanitized = _prepare_schema(options["--schema"], Path(temp_name))
                launch_cmd += ["--json-schema", str(sanitized)]
            try:
                child = subprocess.Popen(
                    launch_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as error:
                _emit(translator.start_failure(launch_cmd[0], error))
                raw.write({"type": "exit", "code": None, "error": str(error)[:500]})
                return 127 if isinstance(error, FileNotFoundError) else 126
            code = _supervise(child, payload, translator, raw)
            if code == 0 and translator.answer is not None and options.get("--report"):
                _write_report(Path(options["--report"]), translator.answer)
            return code
    finally:
        raw.close()


def _write_report(path: Path, text: str) -> None:
    """The completed answer, replaced whole so a reader never sees half of it."""
    partial = path.with_name(f".{path.name}.partial")
    partial.write_text(text + "\n", encoding="utf-8")
    partial.replace(path)


def _supervise(child: subprocess.Popen, payload: bytes, translator: Translator, raw: _Sidecar) -> int:
    tail = bytearray()
    terminated: list[int] = []
    err_stream = child.stderr
    in_stream = child.stdin
    assert err_stream is not None
    assert in_stream is not None

    def feed_stdin() -> None:
        with contextlib.suppress(BaseException):
            in_stream.write(payload)
            in_stream.flush()
        with contextlib.suppress(BaseException):
            in_stream.close()

    def drain() -> None:
        with contextlib.suppress(BaseException):  # a reader failure must never print to the event log
            for chunk in iter(lambda: err_stream.read(4096), b""):
                tail.extend(chunk)
                del tail[:-STDERR_LIMIT]

    def stop(signum: int, _frame: Any) -> None:
        terminated.append(signum)
        with contextlib.suppress(OSError):
            child.terminate()

    feeder = threading.Thread(target=feed_stdin, daemon=True)
    reader = threading.Thread(target=drain, daemon=True)
    feeder.start()
    reader.start()
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            signal.signal(getattr(signal, name), stop)
    try:
        assert child.stdout is not None
        for line in child.stdout:
            text = line.decode("utf-8", "replace")
            try:
                row = json.loads(text)
            except ValueError:
                if text.strip():
                    translator.ignored_lines += 1
                continue
            if not isinstance(row, dict):
                translator.ignored_lines += 1
                continue
            raw.write(row)
            for event in translator.feed(row):
                _emit(event)
        code = child.wait()
    except BaseException:
        with contextlib.suppress(OSError):
            child.kill()
        raise
    feeder.join(timeout=5)
    reader.join(timeout=5)
    if code < 0:
        code = 128 - code
    stderr_text = _ANSI.sub("", bytes(tail).decode("utf-8", "replace"))
    rows, exit_code = translator.finish(code, stderr_tail=stderr_text, terminated=bool(terminated))
    for event in rows:
        _emit(event)
    raw.write({"type": "stderr", "text": stderr_text})
    raw.write({"type": "exit", "code": code})
    return 143 if terminated else exit_code


def main(argv: list[str] | None = None) -> int:
    """Run one stage; every outcome, including this program's own failure, ends in one terminal row."""
    warnings.simplefilter("ignore")
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        return _run(arguments)
    except _ArgumentError as error:
        code, message = 2, f"agy_stream: {error}"
    except BaseException as error:  # noqa: BLE001 - one terminal row, never a traceback on stderr
        code, message = 70, f"agy_stream: {type(error).__name__}: {error}"
    with contextlib.suppress(BaseException):
        _emit({"type": "turn.failed", "error": {"code": "adapter_error", "message": message[:500]}})
    return code


if __name__ == "__main__":
    sys.exit(main())
