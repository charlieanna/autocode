"""Clean-core ``autocode`` CLI, ``agent-step``, and MCP server package (Track B3).

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

from .agent_step import (
    APPROVE_TOKEN_ENV,
    AgentStepService,
    default_run_dir,
    export_plan_markdown,
    find_latest_run,
    format_step_summary,
    parse_route_spec,
    resolve_default_routes,
)
from .main import build_parser, cli
from .mcp_server import MCP_INSTRUCTIONS, PROTOCOL_VERSIONS, TOOL_DEFINITIONS, MCPServer, serve_stdio

__all__ = [
    "APPROVE_TOKEN_ENV",
    "MCP_INSTRUCTIONS",
    "PROTOCOL_VERSIONS",
    "TOOL_DEFINITIONS",
    "AgentStepService",
    "MCPServer",
    "build_parser",
    "cli",
    "default_run_dir",
    "export_plan_markdown",
    "find_latest_run",
    "format_step_summary",
    "parse_route_spec",
    "resolve_default_routes",
    "serve_stdio",
]
