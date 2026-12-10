"""Stdlib-only JSON-RPC 2.0 MCP server for clean-core AutoCode (Track B3).

Speaks newline-delimited JSON-RPC 2.0 over stdin/stdout with zero external dependencies
and zero legacy ``tools/`` imports. Exposes the 7 core tools:
- ``autocode_start``
- ``autocode_status``
- ``autocode_respond``
- ``autocode_changes``
- ``autocode_evidence``
- ``autocode_runs``
- ``autocode_verify``

Engine, model, and budget configuration come strictly from server construction (CLI flags),
never from agent tool arguments.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

from autocode.loop import PlanError, StateTransitionError
from autocode.worktree import WorktreeError

from .agent_step import AgentStepService

PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-06-18", "2025-03-26", "2024-11-05")
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

MCP_INSTRUCTIONS = (
    "AutoCode clean-core MCP server. Start a run with autocode_start (unattended or plan_only; "
    "pass requirements_file if an outer agent already settled requirements). Check progress with "
    "autocode_status. Pass exact user decisions (approve_plan with the exact SHA-256 token, "
    "answer, resume, or stop) through autocode_respond. Inspect diffs via autocode_changes, "
    "verified PR receipts via autocode_evidence, or verify an edited workspace against an "
    "approved plan via autocode_verify."
)

TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "autocode_start",
        "description": "Start a clean-core AutoCode run (unattended or plan_only) in an isolated worktree.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["brief"],
            "properties": {
                "brief": {"type": "string", "description": "Task request in the user's words."},
                "mode": {"type": "string", "enum": ["unattended", "plan_only"]},
                "workspace": {
                    "type": "string",
                    "description": "Project repository root (defaults to server workspace).",
                },
                "requirements_file": {"type": "string", "description": "Optional --requirements-file JSON path."},
                "run_dir": {"type": "string", "description": "Optional explicit run directory path."},
                "base_ref": {"type": "string", "description": "Git base ref (default HEAD)."},
            },
        },
    },
    {
        "name": "autocode_status",
        "description": "Read the 4-state status, pending questions/plan approval token, and next command for a run.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["run_dir"],
            "properties": {
                "run_dir": {"type": "string"},
                "include_plan": {"type": "boolean"},
            },
        },
    },
    {
        "name": "autocode_respond",
        "description": "Submit a user decision (approve_plan, answer, resume, stop) to a clean-core run.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["run_dir", "action"],
            "properties": {
                "run_dir": {"type": "string"},
                "action": {"type": "string", "enum": ["approve_plan", "answer", "resume", "stop"]},
                "token": {"type": "string"},
                "answers": {"type": "array", "items": {"type": "string"}},
                "detail": {"type": "string"},
            },
        },
    },
    {
        "name": "autocode_changes",
        "description": "Read-only unified Git diff and changed file paths for a run workspace.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["run_dir"],
            "properties": {
                "run_dir": {"type": "string"},
            },
        },
    },
    {
        "name": "autocode_evidence",
        "description": "Read the source-tree-pinned PR verification receipt and Markdown body for a run.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["run_dir"],
            "properties": {
                "run_dir": {"type": "string"},
            },
        },
    },
    {
        "name": "autocode_runs",
        "description": "List v2 and saved-v1 AutoCode runs across workspace roots with bucket counts.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "workspace": {"type": "string"},
                "needs_only": {"type": "boolean"},
                "show_all": {"type": "boolean"},
            },
        },
    },
    {
        "name": "autocode_verify",
        "description": "Run unified deterministic proof + read-only second-vendor Verifier against an approved plan.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["plan_run_dir"],
            "properties": {
                "plan_run_dir": {"type": "string"},
                "workspace": {"type": "string"},
                "base_commit": {"type": "string"},
                "branch_name": {"type": "string"},
            },
        },
    },
)


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = json.dumps(payload, indent=2, sort_keys=True) if not isinstance(payload, str) else payload
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": payload if isinstance(payload, Mapping) else {"message": text},
        "isError": is_error,
    }


class MCPServer:
    """Clean-core JSON-RPC 2.0 dispatcher over ``AgentStepService``."""

    def __init__(self, *, service: AgentStepService, default_workspace: Path) -> None:
        self.service = service
        self.default_workspace = Path(default_workspace).resolve()

    def _call_tool(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        try:
            if name == "autocode_start":
                brief = str(args.get("brief") or "").strip()
                if not brief:
                    return _tool_result({"error": "brief must be non-empty"}, is_error=True)
                ws = Path(str(args["workspace"])).resolve() if args.get("workspace") else self.default_workspace
                mode_raw = str(args.get("mode") or "unattended").strip()
                if mode_raw not in ("unattended", "plan_only"):
                    return _tool_result({"error": f"invalid mode {mode_raw!r}"}, is_error=True)
                req_file = Path(str(args["requirements_file"])).resolve() if args.get("requirements_file") else None
                rdir = Path(str(args["run_dir"])).resolve() if args.get("run_dir") else None
                base_ref = str(args.get("base_ref") or "HEAD")
                out = self.service.start(
                    project_root=ws,
                    task=brief,
                    mode="plan_only" if mode_raw == "plan_only" else "unattended",
                    requirements_file=req_file,
                    run_dir=rdir,
                    base_ref=base_ref,
                )
                return _tool_result(out)

            if name == "autocode_status":
                rdir_raw = str(args.get("run_dir") or "").strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir is required"}, is_error=True)
                include_plan = bool(args.get("include_plan", True))
                return _tool_result(self.service.status(Path(rdir_raw), include_plan=include_plan))

            if name == "autocode_respond":
                rdir_raw = str(args.get("run_dir") or "").strip()
                action = str(args.get("action") or "").strip()
                if not rdir_raw or not action:
                    return _tool_result({"error": "run_dir and action are required"}, is_error=True)
                raw_answers = args.get("answers") or ()
                if not isinstance(raw_answers, (list, tuple)) or not all(isinstance(x, str) for x in raw_answers):
                    return _tool_result({"error": "answers must be a list of strings"}, is_error=True)
                out = self.service.respond(
                    Path(rdir_raw),
                    action=action,
                    token=str(args["token"]) if args.get("token") is not None else None,
                    answers=list(raw_answers),
                    detail=str(args.get("detail") or ""),
                )
                return _tool_result(out)

            if name == "autocode_changes":
                rdir_raw = str(args.get("run_dir") or "").strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir is required"}, is_error=True)
                return _tool_result(self.service.changes(Path(rdir_raw)))

            if name == "autocode_evidence":
                rdir_raw = str(args.get("run_dir") or "").strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir is required"}, is_error=True)
                return _tool_result(self.service.evidence(Path(rdir_raw)))

            if name == "autocode_runs":
                ws = Path(str(args["workspace"])).resolve() if args.get("workspace") else self.default_workspace
                needs_only = bool(args.get("needs_only", False))
                show_all = bool(args.get("show_all", True))
                return _tool_result(self.service.runs([ws], needs_only=needs_only, show_all=show_all))

            if name == "autocode_verify":
                pdir = str(args.get("plan_run_dir") or "").strip()
                if not pdir:
                    return _tool_result({"error": "plan_run_dir is required"}, is_error=True)
                ws = Path(str(args["workspace"])).resolve() if args.get("workspace") else self.default_workspace
                base_commit = str(args.get("base_commit") or "HEAD")
                branch_name = str(args.get("branch_name") or "")
                out = self.service.verify(
                    plan_run_dir=Path(pdir),
                    workspace=ws,
                    base_commit=base_commit,
                    branch_name=branch_name,
                )
                return _tool_result(out, is_error=not bool(out["passed"]))

            return _tool_result({"error": f"unknown tool: {name!r}"}, is_error=True)
        except (PlanError, StateTransitionError, WorktreeError, ValueError, FileNotFoundError, RuntimeError) as error:
            return _tool_result({"error": str(error)}, is_error=True)

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC message; return response dict or ``None`` for notifications."""
        if not isinstance(msg, Mapping):
            return _rpc_error(None, INVALID_REQUEST, "JSON-RPC request must be an object")
        req_id = msg.get("id")
        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return _rpc_error(req_id, INVALID_REQUEST, "missing method")

        # Notifications carry no id and receive no response.
        if "id" not in msg:
            return None

        params = msg.get("params") or {}
        if not isinstance(params, Mapping):
            return _rpc_error(req_id, INVALID_PARAMS, "params must be an object")

        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or "")
            negotiated = client_ver if client_ver in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return _rpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "autocode-clean-core", "version": "2.0.0"},
                    "instructions": MCP_INSTRUCTIONS,
                },
            )
        if method == "ping":
            return _rpc_result(req_id, {})
        if method == "tools/list":
            return _rpc_result(req_id, {"tools": list(TOOL_DEFINITIONS)})
        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(tool_args, Mapping):
                return _rpc_error(req_id, INVALID_PARAMS, "tools/call requires string 'name' and object 'arguments'")
            return _rpc_result(req_id, self._call_tool(tool_name, tool_args))
        return _rpc_error(req_id, METHOD_NOT_FOUND, f"unsupported method: {method}")


def serve_stdio(
    server: MCPServer,
    *,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> int:
    """Serve newline-delimited JSON-RPC 2.0 requests over ``stdin``/``stdout`` until EOF."""
    inp = sys.stdin if stdin is None else stdin
    out = sys.stdout if stdout is None else stdout
    for raw_line in inp:
        line = raw_line.strip()
        if not line:
            continue
        try:
            decoded = json.loads(line)
        except ValueError as err:
            resp: dict[str, Any] | None = _rpc_error(None, PARSE_ERROR, f"invalid JSON: {err}")
        else:
            resp = server.handle_message(decoded)
        if resp is not None:
            out.write(json.dumps(resp, separators=(",", ":")) + "\n")
            out.flush()
    return 0
