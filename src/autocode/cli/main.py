"""Clean-core ``autocode`` CLI argument parser and entrypoint (Track B3).

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from autocode.loop import PlanError, StateTransitionError
from autocode.providers import BackendRegistry
from autocode.worktree import WorktreeError

from .commands import (
    cmd_agent_step,
    cmd_answer,
    cmd_approve,
    cmd_board,
    cmd_clean,
    cmd_doctor,
    cmd_mcp,
    cmd_plan,
    cmd_pr,
    cmd_resume,
    cmd_run,
    cmd_runs,
    cmd_setup,
    cmd_status,
    cmd_stop,
    cmd_verify,
)


def _add_route_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--primary", default=None, help="Primary route override: backend[:model[:effort]]")
    parser.add_argument("--verifier", default=None, help="Verifier route override: backend[:model[:effort]]")
    parser.add_argument("--max-repair-rounds", type=int, default=2, help="Bounded Builder rework cap (0..3)")
    parser.add_argument("--stage-timeout", type=float, default=300.0, help="Per-stage provider timeout seconds")
    parser.add_argument("--proof-timeout", type=float, default=120.0, help="Per-suite proof timeout seconds")
    parser.add_argument(
        "--max-cost-usd",
        type=float,
        default=None,
        help="Cumulative USD limit checked at call boundaries. Positive limits exclude unmetered Antigravity calls.",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the clean-core ``autocode`` CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="autocode",
        description="AutoCode clean-core CLI: plan with cross-vendor review, build, and verify with deterministic proof.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. run
    p_run = sub.add_parser("run", help="Start a 4-role unattended (or --plan-only) run in an isolated worktree")
    p_run.add_argument("task", help="Task brief")
    p_run.add_argument("--workspace", default=".", help="Git repository root (default: cwd)")
    p_run.add_argument("--plan-only", action="store_true", help="Stop at exact-token approved plan (no build)")
    p_run.add_argument("--requirements-file", default=None, help="Outer-agent requirements JSON handoff")
    p_run.add_argument("--run-dir", default=None, help="Explicit run state directory")
    p_run.add_argument("--base-ref", default="HEAD", help="Git commit/ref for clean worktree baseline")
    p_run.add_argument("--worktrees-root", default=None, help="Optional custom managed worktrees root")
    p_run.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_run)

    # 2. plan
    p_plan = sub.add_parser("plan", help="Start a plan-only run or --export a saved plan to Markdown")
    p_plan.add_argument("task", nargs="?", default=None, help="Task brief (omit when using --export)")
    p_plan.add_argument("--export", default=None, help="Export saved plan Markdown to PATH (or '-' for stdout)")
    p_plan.add_argument("--force", action="store_true", help="Atomically replace an existing regular --export file")
    p_plan.add_argument("--revision", type=int, default=None, help="Plan revision to export")
    p_plan.add_argument("--approved", action="store_true", help="Export the approved plan")
    p_plan.add_argument("--workspace", default=".", help="Git repository root")
    p_plan.add_argument("--requirements-file", default=None, help="Outer-agent requirements JSON handoff")
    p_plan.add_argument("--run-dir", default=None, help="Run directory")
    p_plan.add_argument("--base-ref", default="HEAD", help="Git commit/ref for clean baseline")
    p_plan.add_argument("--worktrees-root", default=None, help="Optional custom managed worktrees root")
    p_plan.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_plan)

    # 3. approve
    p_app = sub.add_parser("approve", help="Approve a pending plan using its exact SHA-256 token")
    p_app.add_argument("--run-dir", required=True, help="Run directory")
    p_app.add_argument(
        "--token", required=True, help="Exact rN:<sha256> token (or '-' to read AUTOCODE_APPROVE_GOAL_TOKEN)"
    )
    p_app.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_app)

    # 4. answer
    p_ans = sub.add_parser("answer", help="Answer Architect ambiguity questions and continue planning")
    p_ans.add_argument("--run-dir", required=True, help="Run directory")
    p_ans.add_argument("--answers", nargs="+", required=True, help="User answer strings")
    p_ans.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_ans)

    # 5. resume
    p_res = sub.add_parser("resume", help="Crash-safe resume of an interrupted or stopped run")
    p_res.add_argument("--run-dir", required=True, help="Run directory")
    p_res.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_res)

    # 6. stop
    p_stop = sub.add_parser("stop", help="Cleanly transition a run to STOPPED")
    p_stop.add_argument("--run-dir", required=True, help="Run directory")
    p_stop.add_argument("--detail", default="", help="Optional stop note")
    p_stop.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_stop)

    # 7. status
    p_st = sub.add_parser("status", help="Inspect a v2 or saved legacy v1 run (read-only)")
    p_st.add_argument("--run-dir", required=True, help="Run directory")
    p_st.add_argument("--json", action="store_true", help="Emit structured JSON output")

    # 8. runs
    p_runs = sub.add_parser("runs", help="List v2 and saved legacy v1 runs across roots")
    p_runs.add_argument("--root", action="append", default=None, help="Project or runs directory root (repeatable)")
    p_runs.add_argument("--active", action="store_true", help="Show active (needs you + working) runs")
    p_runs.add_argument("--needs", action="store_true", help="Show only runs needing human input")
    p_runs.add_argument("--all", action="store_true", help="Show all discovered runs including settled/unreadable")
    p_runs.add_argument("--json", action="store_true", help="Emit structured JSON output")

    # 9. verify
    p_ver = sub.add_parser("verify", help="Verify an edited workspace against an approved plan (--plan RUN)")
    p_ver.add_argument("--plan", required=True, help="Approved plan run directory")
    p_ver.add_argument("--workspace", default=".", help="Workspace containing edits to verify")
    p_ver.add_argument("--base-commit", default="HEAD", help="Git base commit (defaults to run's saved base or HEAD)")
    p_ver.add_argument("--branch", default="", help="Branch label for PR receipt")
    p_ver.add_argument("--json", action="store_true", help="Emit structured JSON output")
    _add_route_flags(p_ver)

    # 10. pr
    p_pr = sub.add_parser("pr", help="Print verified source-tree-pinned PR body or JSON receipt")
    p_pr.add_argument("--run-dir", required=True, help="Run directory containing pr-receipt.json")
    p_pr.add_argument("--skip-pin-check", action="store_true", help="Skip live workspace source_tree_sha256 pin check")
    p_pr.add_argument("--json", action="store_true", help="Emit structured JSON receipt + Markdown")

    # 11. board
    p_board = sub.add_parser("board", help="Read-only live board of all runs (standalone poller, zero chat deps)")
    p_board.add_argument("--root", action="append", default=None, help="Project or runs directory root (repeatable)")
    p_board.add_argument("--once", action="store_true", help="Print a single plain-text snapshot and exit")
    p_board.add_argument("--needs", action="store_true", help="Show only runs needing human input")
    p_board.add_argument("--all", action="store_true", help="Include settled and unreadable runs")
    p_board.add_argument("--json", action="store_true", help="Emit structured JSON snapshot")

    # 12. setup
    p_setup = sub.add_parser("setup", help="View or save default primary and verifier routes in clean_stages.toml")
    p_setup.add_argument("--primary", default=None, help="Save primary route: backend[:model[:effort]]")
    p_setup.add_argument("--verifier", default=None, help="Save verifier route: backend[:model[:effort]]")
    p_setup.add_argument("--json", action="store_true", help="Emit structured JSON output")

    # 13. doctor
    p_doc = sub.add_parser(
        "doctor", help="Check Git, Python, and all 6 approved provider CLIs / cross-vendor readiness"
    )
    p_doc.add_argument("--workspace", default=".", help="Workspace directory for provider probe context")
    p_doc.add_argument("--json", action="store_true", help="Emit structured JSON output")

    # 14. clean
    p_clean = sub.add_parser("clean", help="Safely inspect or prune managed task worktrees")
    p_clean.add_argument("--project", default=".", help="Primary Git repository root")
    p_clean.add_argument("--worktree", default=None, help="Specific managed task worktree path to remove")
    p_clean.add_argument("--worktrees-root", default=None, help="Custom managed worktrees root")
    p_clean.add_argument("--archive-dir", default=None, help="Optional archive directory for .autocode/ logs")
    p_clean.add_argument("--all", action="store_true", help="Remove all managed task worktrees")
    p_clean.add_argument("--force", action="store_true", help="Allow removing dirty managed task worktrees")
    p_clean.add_argument("--dry-run", action="store_true", help="Preview removals without deleting anything")
    p_clean.add_argument("--json", action="store_true", help="Emit structured JSON output")

    # 15. agent-step
    p_step = sub.add_parser("agent-step", help="Programmatic JSON interface for outer coding agents")
    step_sub = p_step.add_subparsers(dest="step_command", required=True)

    sp_start = step_sub.add_parser("start")
    sp_start.add_argument("task")
    sp_start.add_argument("--workspace", default=".")
    sp_start.add_argument("--plan-only", action="store_true")
    sp_start.add_argument("--requirements-file", default=None)
    sp_start.add_argument("--run-dir", default=None)
    sp_start.add_argument("--base-ref", default="HEAD")
    _add_route_flags(sp_start)

    sp_plan = step_sub.add_parser("plan")
    sp_plan.add_argument("task")
    sp_plan.add_argument("--workspace", default=".")
    sp_plan.add_argument("--requirements-file", default=None)
    sp_plan.add_argument("--run-dir", default=None)
    sp_plan.add_argument("--base-ref", default="HEAD")
    _add_route_flags(sp_plan)

    sp_status = step_sub.add_parser("status")
    sp_status.add_argument("--run-dir", required=True)

    sp_resp = step_sub.add_parser("respond")
    sp_resp.add_argument("--run-dir", required=True)
    sp_resp.add_argument("--action", required=True, choices=["approve_plan", "revise_plan", "answer", "resume", "stop"])
    sp_resp.add_argument("--token", default=None)
    sp_resp.add_argument("--answers", nargs="*", default=None)
    sp_resp.add_argument(
        "--detail", default="", help="Required revision feedback for revise_plan or an optional stop note"
    )
    _add_route_flags(sp_resp)

    sp_chg = step_sub.add_parser("changes")
    sp_chg.add_argument("--run-dir", required=True)

    sp_ev = step_sub.add_parser("evidence")
    sp_ev.add_argument("--run-dir", required=True)

    sp_runs = step_sub.add_parser("runs")
    sp_runs.add_argument("--root", action="append", default=None)
    sp_runs.add_argument("--needs", action="store_true")

    sp_ver = step_sub.add_parser("verify")
    sp_ver.add_argument("--plan", required=True)
    sp_ver.add_argument("--workspace", default=".")
    sp_ver.add_argument("--base-commit", default="HEAD")
    sp_ver.add_argument("--branch", default="")
    _add_route_flags(sp_ver)

    # 16. mcp
    p_mcp = sub.add_parser("mcp", help="Run clean-core JSON-RPC 2.0 MCP server over stdio")
    p_mcp.add_argument("--workspace", default=".", help="Default workspace root")
    p_mcp.add_argument(
        "--allow-root",
        action="append",
        default=None,
        help="Additional allowed workspace/state root directory (repeatable)",
    )
    _add_route_flags(p_mcp)

    return parser


def cli(
    argv: Sequence[str] | None = None,
    *,
    registry: BackendRegistry | None = None,
) -> int:
    """Clean-core ``autocode`` CLI entrypoint returning a POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        cmd = str(args.command)
        if cmd == "run":
            return cmd_run(args, registry=registry)
        if cmd == "plan":
            return cmd_plan(args, registry=registry)
        if cmd == "approve":
            return cmd_approve(args, registry=registry)
        if cmd == "answer":
            return cmd_answer(args, registry=registry)
        if cmd == "resume":
            return cmd_resume(args, registry=registry)
        if cmd == "stop":
            return cmd_stop(args, registry=registry)
        if cmd == "status":
            return cmd_status(args)
        if cmd == "runs":
            return cmd_runs(args)
        if cmd == "verify":
            return cmd_verify(args, registry=registry)
        if cmd == "pr":
            return cmd_pr(args)
        if cmd == "board":
            return cmd_board(args)
        if cmd == "setup":
            return cmd_setup(args)
        if cmd == "doctor":
            return cmd_doctor(args, registry=registry)
        if cmd == "clean":
            return cmd_clean(args)
        if cmd == "agent-step":
            return cmd_agent_step(args, registry=registry)
        if cmd == "mcp":
            return cmd_mcp(args, registry=registry)
        sys.stderr.write(f"Unknown command: {cmd}\n")
        return 2
    except (PlanError, StateTransitionError, WorktreeError, ValueError, FileNotFoundError, RuntimeError) as error:
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps({"error": str(error)}) + "\n")
        else:
            sys.stderr.write(f"autocode error: {error}\n")
        return 1
