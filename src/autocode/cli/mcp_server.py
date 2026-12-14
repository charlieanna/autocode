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
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Any

from autocode.loop import PlanError, StateTransitionError
from autocode.worktree import WorktreeError

from .agent_step import AgentStepService, check_allowed_path

PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-06-18",)
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

MCP_INSTRUCTIONS = (
    "AutoCode clean-core MCP server. Start a run with autocode_start (unattended or plan_only; "
    "pass requirements_file if an outer agent already settled requirements). Check progress with "
    "autocode_status. Pass exact user decisions (approve_plan with the exact SHA-256 token, "
    "revise_plan with that token and feedback in detail, answer, resume, or stop) through autocode_respond. "
    "Inspect diffs via autocode_changes, "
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
        "description": "Submit a user decision (approve_plan, revise_plan with the current token and feedback in detail, answer, resume, stop) to a clean-core run.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["run_dir", "action"],
            "properties": {
                "run_dir": {"type": "string"},
                "action": {"type": "string", "enum": ["approve_plan", "revise_plan", "answer", "resume", "stop"]},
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


_TOOLS_BY_NAME: dict[str, dict[str, Any]] = {str(t["name"]): t for t in TOOL_DEFINITIONS}


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant not allowed: {token}")


def _strict_json_loads(raw: str) -> Any:
    return json.loads(raw, parse_constant=_reject_json_constant)


def _strict_json_dumps(payload: Any) -> str:
    return json.dumps(payload, separators=(",", ":"), allow_nan=False)


def _is_valid_mcp_id(value: Any) -> bool:
    """MCP / JSON-RPC request IDs must be string or non-bool integer (never null or bool)."""
    return isinstance(value, str) or (isinstance(value, int) and type(value) is not bool)


def _validate_tool_arguments(tool_def: Mapping[str, Any], args: Mapping[str, Any]) -> str | None:
    """Strictly validate ``args`` against ``tool_def['inputSchema']`` (exact JSON types, enums, no extras)."""
    schema = tool_def.get("inputSchema")
    if not isinstance(schema, Mapping):
        return None
    props = schema.get("properties")
    prop_map: Mapping[str, Any] = props if isinstance(props, Mapping) else {}
    if schema.get("additionalProperties") is False:
        extras = sorted(str(k) for k in args if k not in prop_map)
        if extras:
            return f"unexpected argument(s) for {tool_def['name']}: {', '.join(extras)}"
    required = schema.get("required") or ()
    for req_key in required:
        if req_key not in args:
            return f"missing required argument {req_key!r} for {tool_def['name']}"
    for key, val in args.items():
        ps = prop_map.get(key)
        if not isinstance(ps, Mapping):
            continue
        expected_type = ps.get("type")
        if expected_type == "string":
            if not isinstance(val, str):
                return f"argument {key!r} must be a string"
        elif expected_type == "boolean":
            if type(val) is not bool:
                return f"argument {key!r} must be a boolean"
        elif expected_type == "array":
            if not isinstance(val, list):
                return f"argument {key!r} must be an array"
            items = ps.get("items")
            if (
                isinstance(items, Mapping)
                and items.get("type") == "string"
                and not all(isinstance(el, str) for el in val)
            ):
                return f"argument {key!r} must be an array of strings"
        enum_vals = ps.get("enum")
        if isinstance(enum_vals, list) and val not in enum_vals:
            return f"argument {key!r} must be one of {enum_vals!r}"
    return None


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) if not isinstance(payload, str) else payload
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": payload if isinstance(payload, Mapping) else {"message": text},
        "isError": is_error,
    }


class MCPServer:
    """Clean-core JSON-RPC 2.0 dispatcher over ``AgentStepService``."""

    def __init__(
        self,
        *,
        service: AgentStepService,
        default_workspace: Path,
        allowed_roots: Sequence[Path] | None = None,
    ) -> None:
        self.service = service
        self.default_workspace = Path(default_workspace).resolve()
        roots = (
            tuple(dict.fromkeys([self.default_workspace, *(Path(r).resolve() for r in allowed_roots)]))
            if allowed_roots is not None
            else (self.default_workspace,)
        )
        self.allowed_roots: tuple[Path, ...] = roots
        # Bind server workspace & route policy onto the service so saved state can never escape operator roots (B3-01/B3-02).
        if self.service.allowed_roots is None:
            self.service.allowed_roots = self.allowed_roots
        self.service.enforce_route_policy = True
        self._initialize_seen = False
        self._initialized = False

    def _call_tool(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        try:
            if name == "autocode_start":
                brief = str(args["brief"]).strip()
                if not brief:
                    return _tool_result({"error": "brief must be non-empty"}, is_error=True)
                ws = (
                    check_allowed_path(Path(args["workspace"]), self.allowed_roots, label="workspace")
                    if "workspace" in args and args["workspace"].strip()
                    else self.default_workspace
                )
                if self.allowed_roots:
                    import subprocess

                    top_proc = subprocess.run(
                        ["git", "rev-parse", "--show-toplevel"],
                        cwd=ws,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if top_proc.returncode == 0 and top_proc.stdout.strip():
                        check_allowed_path(Path(top_proc.stdout.strip()), self.allowed_roots, label="git_root")
                mode_raw = str(args.get("mode", "unattended"))
                req_file = (
                    check_allowed_path(Path(args["requirements_file"]), self.allowed_roots, label="requirements_file")
                    if "requirements_file" in args and args["requirements_file"].strip()
                    else None
                )
                rdir = (
                    check_allowed_path(Path(args["run_dir"]), self.allowed_roots, label="run_dir", allow_missing=True)
                    if "run_dir" in args and args["run_dir"].strip()
                    else None
                )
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
                rdir_raw = str(args["run_dir"]).strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir must be non-empty"}, is_error=True)
                rdir = check_allowed_path(Path(rdir_raw), self.allowed_roots, label="run_dir")
                include_plan = bool(args.get("include_plan", True))
                return _tool_result(self.service.status(rdir, include_plan=include_plan))

            if name == "autocode_respond":
                rdir_raw = str(args["run_dir"]).strip()
                action = str(args["action"]).strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir must be non-empty"}, is_error=True)
                rdir = check_allowed_path(Path(rdir_raw), self.allowed_roots, label="run_dir")
                raw_answers = list(args.get("answers", ()))
                out = self.service.respond(
                    rdir,
                    action=action,
                    token=args.get("token"),
                    answers=raw_answers,
                    detail=str(args.get("detail") or ""),
                )
                return _tool_result(out)

            if name == "autocode_changes":
                rdir_raw = str(args["run_dir"]).strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir must be non-empty"}, is_error=True)
                rdir = check_allowed_path(Path(rdir_raw), self.allowed_roots, label="run_dir")
                return _tool_result(self.service.changes(rdir))

            if name == "autocode_evidence":
                rdir_raw = str(args["run_dir"]).strip()
                if not rdir_raw:
                    return _tool_result({"error": "run_dir must be non-empty"}, is_error=True)
                rdir = check_allowed_path(Path(rdir_raw), self.allowed_roots, label="run_dir")
                return _tool_result(self.service.evidence(rdir))

            if name == "autocode_runs":
                ws = (
                    check_allowed_path(Path(args["workspace"]), self.allowed_roots, label="workspace")
                    if "workspace" in args and args["workspace"].strip()
                    else self.default_workspace
                )
                if self.allowed_roots:
                    import subprocess

                    top_proc = subprocess.run(
                        ["git", "rev-parse", "--show-toplevel"],
                        cwd=ws,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if top_proc.returncode == 0 and top_proc.stdout.strip():
                        check_allowed_path(Path(top_proc.stdout.strip()), self.allowed_roots, label="git_root")
                needs_only = bool(args.get("needs_only", False))
                show_all = bool(args.get("show_all", True))
                return _tool_result(self.service.runs([ws], needs_only=needs_only, show_all=show_all))

            if name == "autocode_verify":
                pdir_raw = str(args["plan_run_dir"]).strip()
                if not pdir_raw:
                    return _tool_result({"error": "plan_run_dir must be non-empty"}, is_error=True)
                pdir = check_allowed_path(Path(pdir_raw), self.allowed_roots, label="plan_run_dir")
                ws = (
                    check_allowed_path(Path(args["workspace"]), self.allowed_roots, label="workspace")
                    if "workspace" in args and args["workspace"].strip()
                    else self.default_workspace
                )
                if self.allowed_roots:
                    import subprocess

                    top_proc = subprocess.run(
                        ["git", "rev-parse", "--show-toplevel"],
                        cwd=ws,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if top_proc.returncode == 0 and top_proc.stdout.strip():
                        check_allowed_path(Path(top_proc.stdout.strip()), self.allowed_roots, label="git_root")
                base_commit = str(args.get("base_commit") or "HEAD")
                branch_name = str(args.get("branch_name") or "")
                out = self.service.verify(
                    plan_run_dir=pdir,
                    workspace=ws,
                    base_commit=base_commit,
                    branch_name=branch_name,
                )
                return _tool_result(out, is_error=not bool(out["passed"]))

            return _tool_result({"error": f"unknown tool: {name!r}"}, is_error=True)
        except (PlanError, StateTransitionError, WorktreeError, ValueError, OSError, RuntimeError) as error:
            return _tool_result({"error": str(error)}, is_error=True)

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 message; return response dict or ``None`` for notifications."""
        if not isinstance(msg, Mapping):
            return _rpc_error(None, INVALID_REQUEST, "JSON-RPC request must be an object")

        has_id = "id" in msg
        raw_id = msg.get("id")
        if has_id and not _is_valid_mcp_id(raw_id):
            return _rpc_error(None, INVALID_REQUEST, "JSON-RPC request id must be a string or integer")
        safe_id: Any = raw_id if has_id else None

        if msg.get("jsonrpc") != "2.0":
            return _rpc_error(safe_id, INVALID_REQUEST, "JSON-RPC envelope requires jsonrpc='2.0'")

        method = msg.get("method")
        if not isinstance(method, str) or not method.strip():
            return _rpc_error(safe_id, INVALID_REQUEST, "missing or invalid method")

        # Notifications carry no id and receive no response.
        if not has_id:
            if method == "notifications/initialized":
                self._initialized = True
            return None

        if "params" in msg:
            raw_params = msg["params"]
            if not isinstance(raw_params, Mapping):
                return _rpc_error(raw_id, INVALID_PARAMS, "params must be a JSON object")
            params: Mapping[str, Any] = raw_params
        else:
            params = {}

        if method == "initialize":
            raw_ver = params.get("protocolVersion")
            if raw_ver is not None and (not isinstance(raw_ver, str) or not raw_ver.strip()):
                return _rpc_error(raw_id, INVALID_PARAMS, "initialize protocolVersion must be a non-empty string")
            if "capabilities" in params and not isinstance(params["capabilities"], Mapping):
                return _rpc_error(raw_id, INVALID_PARAMS, "initialize capabilities must be a JSON object")
            if "clientInfo" in params and not isinstance(params["clientInfo"], Mapping):
                return _rpc_error(raw_id, INVALID_PARAMS, "initialize clientInfo must be a JSON object")
            client_ver = raw_ver.strip() if isinstance(raw_ver, str) else ""
            negotiated = client_ver if client_ver in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            self._initialize_seen = True
            return _rpc_result(
                raw_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "autocode-clean-core", "version": "2.0.0"},
                    "instructions": MCP_INSTRUCTIONS,
                },
            )
        if method == "ping":
            return _rpc_result(raw_id, {})

        if method in ("tools/list", "tools/call") and not self._initialize_seen:
            return _rpc_error(raw_id, INVALID_REQUEST, "MCP session not initialized; call 'initialize' first")

        if method == "tools/list":
            return _rpc_result(raw_id, {"tools": list(TOOL_DEFINITIONS)})
        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                return _rpc_error(raw_id, INVALID_PARAMS, "tools/call requires a non-empty string 'name'")
            tool_def = _TOOLS_BY_NAME.get(tool_name)
            if tool_def is None:
                return _rpc_error(raw_id, INVALID_PARAMS, f"unknown tool: {tool_name!r}")
            if "arguments" in params:
                raw_args = params["arguments"]
                if not isinstance(raw_args, Mapping):
                    return _rpc_error(raw_id, INVALID_PARAMS, "tools/call 'arguments' must be a JSON object")
                tool_args: Mapping[str, Any] = raw_args
            else:
                tool_args = {}
            schema_err = _validate_tool_arguments(tool_def, tool_args)
            if schema_err is not None:
                return _rpc_error(raw_id, INVALID_PARAMS, schema_err)
            return _rpc_result(raw_id, self._call_tool(tool_name, tool_args))
        return _rpc_error(raw_id, METHOD_NOT_FOUND, f"unsupported method: {method}")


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
        req_id: Any = None
        try:
            decoded = _strict_json_loads(line)
        except ValueError as err:
            resp: dict[str, Any] | None = _rpc_error(None, PARSE_ERROR, f"invalid JSON: {err}")
        else:
            if isinstance(decoded, Mapping) and _is_valid_mcp_id(decoded.get("id")):
                req_id = decoded.get("id")
            try:
                resp = server.handle_message(decoded)
            except Exception:  # noqa: BLE001
                resp = _rpc_error(req_id, INTERNAL_ERROR, "internal server error")
        if resp is not None:
            try:
                encoded = _strict_json_dumps(resp)
            except (TypeError, ValueError):
                encoded = _strict_json_dumps(_rpc_error(req_id, INTERNAL_ERROR, "internal serialization error"))
            out.write(encoded + "\n")
            out.flush()
    return 0
