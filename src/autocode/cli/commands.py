"""Clean-core public CLI subcommand handlers (Track B3).

Implements:
``run``, ``plan``, ``approve``, ``answer``, ``resume``, ``stop``, ``status``, ``runs``,
``verify``, ``pr``, ``board``, ``setup``, ``doctor``, ``clean``, ``agent-step``, ``mcp``.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from autocode.board import (
    board_snapshot,
    format_board_json,
    load_run_summary,
    render_board_text,
    render_run_lines,
    run_interactive_board,
)
from autocode.loop import (
    LoopConfig,
    RunMode,
    load_plan,
)
from autocode.providers import (
    APPROVED_BACKENDS,
    BackendRegistry,
    CLIBackendBase,
    StageChoice,
    check_forbidden_billing_env,
    default_registry,
    load_stage_config,
    save_stage_config,
    stages_config_path,
    vendor_for_route,
)
from autocode.worktree import (
    list_task_worktrees,
    remove_task_worktree,
    verify_tree_pin,
)

from .agent_step import (
    AgentStepService,
    export_plan_markdown,
    parse_route_spec,
    resolve_default_routes,
)
from .mcp_server import MCPServer, serve_stdio


def _print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _build_service(
    args: argparse.Namespace,
    *,
    registry: BackendRegistry | None = None,
    environ: Mapping[str, str] | None = None,
) -> AgentStepService:
    env = dict(os.environ) if environ is None else dict(environ)
    primary_raw: str | None = getattr(args, "primary", None)
    verifier_raw: str | None = getattr(args, "verifier", None)
    primary, verifier = resolve_default_routes(
        primary_override=primary_raw,
        verifier_override=verifier_raw,
        environ=env,
    )
    max_repairs = int(getattr(args, "max_repair_rounds", 2))
    stage_timeout = float(getattr(args, "stage_timeout", 300.0))
    proof_timeout = float(getattr(args, "proof_timeout", 120.0))
    max_cost = getattr(args, "max_cost_usd", None)
    cfg = LoopConfig(
        primary_route=primary,
        verifier_route=verifier,
        max_repair_rounds=max_repairs,
        stage_timeout_seconds=stage_timeout,
        proof_timeout_seconds=proof_timeout,
        max_cost_usd=float(max_cost) if max_cost is not None else None,
        environ=env,
    )
    return AgentStepService(registry=registry, config=cfg, environ=env)


def cmd_run(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    mode: RunMode = "plan_only" if getattr(args, "plan_only", False) else "unattended"
    req_file = Path(args.requirements_file).resolve() if getattr(args, "requirements_file", None) else None
    run_dir = Path(args.run_dir).resolve() if getattr(args, "run_dir", None) else None
    wt_root = Path(args.worktrees_root).resolve() if getattr(args, "worktrees_root", None) else None
    out = svc.start(
        project_root=Path(args.workspace).resolve(),
        task=str(args.task),
        mode=mode,
        requirements_file=req_file,
        run_dir=run_dir,
        base_ref=str(getattr(args, "base_ref", "HEAD")),
        worktrees_root=wt_root,
    )
    if args.json:
        _print_json(out)
    else:
        row = load_run_summary(Path(out["run_dir"]))
        sys.stdout.write("\n".join(text for _, text in render_run_lines(row)) + "\n")
    return 0 if out["status"] in ("DONE", "NEEDS_INPUT") else 1


def cmd_plan(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    export_path = getattr(args, "export", None)
    if export_path:
        rdir_raw = getattr(args, "run_dir", None)
        if not rdir_raw:
            raise ValueError("`autocode plan --export PATH` requires --run-dir RUN")
        rdir = Path(rdir_raw).resolve()
        rev = getattr(args, "revision", None)
        approved_flag = bool(getattr(args, "approved", False))
        plan = load_plan(rdir, revision=rev, approved=approved_flag)
        dest = None if export_path == "-" else Path(export_path).resolve()
        rendered = export_plan_markdown(plan, out_path=dest)
        if args.json:
            _print_json(
                {
                    "run_dir": str(rdir),
                    "revision": plan.revision,
                    "approval_token": plan.approval_token(),
                    "exported_to": str(dest) if dest is not None else "stdout",
                }
            )
        elif dest is None:
            sys.stdout.write(rendered)
        else:
            sys.stdout.write(f"Exported plan r{plan.revision} ({plan.approval_token()}) to {dest}\n")
        return 0

    if not getattr(args, "task", None):
        raise ValueError("`autocode plan` requires a task string or --export PATH --run-dir RUN")
    args.plan_only = True
    return cmd_run(args, registry=registry)


def cmd_approve(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    out = svc.respond(Path(args.run_dir), action="approve_plan", token=str(args.token))
    if args.json:
        _print_json(out)
    else:
        row = load_run_summary(Path(out["run_dir"]))
        sys.stdout.write("\n".join(text for _, text in render_run_lines(row)) + "\n")
    return 0 if out["status"] in ("DONE", "NEEDS_INPUT") else 1


def cmd_answer(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    out = svc.respond(Path(args.run_dir), action="answer", answers=list(args.answers))
    if args.json:
        _print_json(out)
    else:
        row = load_run_summary(Path(out["run_dir"]))
        sys.stdout.write("\n".join(text for _, text in render_run_lines(row)) + "\n")
    return 0 if out["status"] in ("DONE", "NEEDS_INPUT") else 1


def cmd_resume(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    out = svc.respond(Path(args.run_dir), action="resume")
    if args.json:
        _print_json(out)
    else:
        row = load_run_summary(Path(out["run_dir"]))
        sys.stdout.write("\n".join(text for _, text in render_run_lines(row)) + "\n")
    return 0 if out["status"] in ("DONE", "NEEDS_INPUT") else 1


def cmd_stop(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    out = svc.respond(Path(args.run_dir), action="stop", detail=str(getattr(args, "detail", "") or ""))
    if args.json:
        _print_json(out)
    else:
        row = load_run_summary(Path(out["run_dir"]))
        sys.stdout.write("\n".join(text for _, text in render_run_lines(row)) + "\n")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    rdir = Path(args.run_dir).resolve()
    row = load_run_summary(rdir)
    if args.json:
        _print_json(row.to_dict())
    else:
        sys.stdout.write("\n".join(text for _, text in render_run_lines(row)) + "\n")
    return 0 if row.schema_era != "unreadable" else 1


def cmd_runs(args: argparse.Namespace) -> int:
    roots = [Path(r).resolve() for r in (args.root or [Path.cwd()])]
    needs_only = bool(getattr(args, "needs", False))
    show_all = bool(getattr(args, "all", False)) or not (needs_only or bool(getattr(args, "active", False)))
    if args.json:
        _print_json(board_snapshot(roots, needs_only=needs_only, show_all=show_all))
    else:
        sys.stdout.write(render_board_text(roots, needs_only=needs_only, show_all=show_all))
    return 0


def cmd_verify(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    out = svc.verify(
        plan_run_dir=Path(args.plan).resolve(),
        workspace=Path(args.workspace).resolve(),
        base_commit=str(args.base_commit),
        branch_name=str(args.branch or ""),
    )
    if args.json:
        _print_json(out)
    else:
        verdict_label = "PASS" if out["passed"] else "FAIL"
        sys.stdout.write(
            f"Verify --plan: {verdict_label}  proof={out['proof_status']} ({out['diff_kind']})  "
            f"mutants={out['mutants_killed']} killed/{out['mutants_survived']} survived  "
            f"tree_sha={out['source_tree_sha256']}\n"
        )
        if out["detail"]:
            sys.stdout.write(f"Detail: {out['detail']}\n")
    return 0 if out["passed"] else 1


def cmd_pr(args: argparse.Namespace) -> int:
    rdir = Path(args.run_dir).resolve()
    receipt_path = rdir / "pr-receipt.json"
    md_path = rdir / "pr-body.md"
    if not receipt_path.is_file():
        sys.stderr.write(f"No verified PR receipt found in {rdir}; run verification first.\n")
        return 1
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    summary = load_run_summary(rdir)
    expected_sha = str(receipt.get("source_tree_sha256") or "")
    pin_ok = True
    if (
        not getattr(args, "skip_pin_check", False)
        and summary.workspace
        and Path(summary.workspace).is_dir()
        and expected_sha
    ):
        pin_ok = verify_tree_pin(Path(summary.workspace), expected_sha)
    if not pin_ok:
        sys.stderr.write(f"Refusing PR output: workspace drifted from verified source_tree_sha256={expected_sha}\n")
        return 1
    md_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    if args.json:
        _print_json({"run_dir": str(rdir), "pin_valid": pin_ok, "receipt": receipt, "markdown": md_text})
    else:
        sys.stdout.write(md_text or json.dumps(receipt, indent=2) + "\n")
    return 0


def cmd_board(args: argparse.Namespace) -> int:
    roots = [Path(r).resolve() for r in (args.root or [Path.cwd()])]
    needs_only = bool(getattr(args, "needs", False))
    show_all = bool(getattr(args, "all", False))
    if args.json:
        sys.stdout.write(format_board_json(roots, needs_only=needs_only, show_all=show_all))
        return 0
    if args.once or not sys.stdout.isatty():
        sys.stdout.write(render_board_text(roots, needs_only=needs_only, show_all=show_all))
        return 0
    return run_interactive_board(roots, needs_only=needs_only, show_all=show_all)


def cmd_setup(args: argparse.Namespace) -> int:
    env = dict(os.environ)
    cfg_path = stages_config_path(env)
    cfg = load_stage_config(env=env)
    updated = False
    if getattr(args, "primary", None):
        route = parse_route_spec(args.primary)
        b_map = dict(cfg.choices.get(route.backend, {}))
        choice = StageChoice(model=route.model, effort=route.reasoning_effort)
        b_map["architect"] = choice
        b_map["builder"] = choice
        cfg.choices[route.backend] = b_map
        updated = True
    if getattr(args, "verifier", None):
        route = parse_route_spec(args.verifier)
        b_map = dict(cfg.choices.get(route.backend, {}))
        choice = StageChoice(model=route.model, effort=route.reasoning_effort)
        b_map["plan_reviewer"] = choice
        b_map["verifier"] = choice
        cfg.choices[route.backend] = b_map
        updated = True
    if updated:
        save_stage_config(cfg, env=env)
    primary, verifier = resolve_default_routes(environ=env)
    payload = {
        "stages_config_path": str(cfg_path),
        "updated": updated,
        "effective_primary": {
            "backend": primary.backend,
            "model": primary.model,
            "effort": primary.reasoning_effort,
        },
        "effective_verifier": {
            "backend": verifier.backend,
            "model": verifier.model,
            "effort": verifier.reasoning_effort,
        },
    }
    if args.json:
        _print_json(payload)
    else:
        sys.stdout.write(
            f"Config:   {cfg_path}\n"
            f"Primary:  {primary.backend}/{primary.model} ({primary.reasoning_effort})\n"
            f"Verifier: {verifier.backend}/{verifier.model} ({verifier.reasoning_effort})\n"
        )
    return 0


def cmd_doctor(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    env = dict(os.environ)
    ws = Path(args.workspace).resolve()
    reg = registry if registry is not None else default_registry(env=env)

    git_proc = subprocess.run(["git", "--version"], capture_output=True, text=True, check=False)
    git_ok = git_proc.returncode == 0
    git_version = (git_proc.stdout or git_proc.stderr).strip()

    backends_report: dict[str, dict[str, Any]] = {}
    signed_in_vendors: set[str] = set()
    for name in APPROVED_BACKENDS:
        backend = reg.get(name)
        forbidden = check_forbidden_billing_env(name, env)
        info: dict[str, Any] = {
            "installed": False,
            "signed_in": False,
            "billing": None,
            "version": "",
            "forbidden_env": list(forbidden),
            "models_count": 0,
            "reason": "",
        }
        if isinstance(backend, CLIBackendBase):
            try:
                backend.resolve_executable()
                info["installed"] = True
                info["version"] = backend.probe_version(ws)
            except RuntimeError as err:
                info["reason"] = str(err)
            if info["installed"] and not forbidden:
                try:
                    status = backend.login_check(ws)
                    info["signed_in"] = status.signed_in
                    info["billing"] = status.billing
                    info["models_count"] = len(status.models)
                    info["reason"] = status.reason
                    if status.signed_in:
                        sample_model = status.models[0] if status.models else ""
                        signed_in_vendors.add(vendor_for_route(name, sample_model))
                except RuntimeError as err:
                    info["reason"] = str(err)
        backends_report[name] = info

    cross_vendor_ready = len(signed_in_vendors) >= 2
    payload = {
        "python": sys.version.split()[0],
        "git_ok": git_ok,
        "git_version": git_version,
        "cross_vendor_ready": cross_vendor_ready,
        "signed_in_vendors": sorted(signed_in_vendors),
        "backends": backends_report,
    }
    if args.json:
        _print_json(payload)
    else:
        sys.stdout.write(f"Python: {payload['python']}  |  Git: {git_version}\n")
        for bname, binfo in backends_report.items():
            mark = "OK" if binfo["signed_in"] else ("INSTALLED" if binfo["installed"] else "MISSING")
            detail = f"({binfo['models_count']} models, {binfo['billing']})" if binfo["signed_in"] else binfo["reason"]
            sys.stdout.write(f"  - {bname:<9} {mark:<10} {binfo['version']:<22} {detail}\n")
        sys.stdout.write(
            f"Cross-vendor independent check ready: {'YES' if cross_vendor_ready else 'NO'} "
            f"(vendors={sorted(signed_in_vendors)})\n"
        )
    return 0 if git_ok else 1


def cmd_clean(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    wt_root = Path(args.worktrees_root).resolve() if getattr(args, "worktrees_root", None) else None
    archive_dir = Path(args.archive_dir).resolve() if getattr(args, "archive_dir", None) else None
    existing = list_task_worktrees(project, worktrees_root=wt_root)
    targets: list[Path] = []
    if getattr(args, "worktree", None):
        targets = [Path(args.worktree)]
    elif getattr(args, "all", False):
        targets = [info.worktree_path for info in existing]

    removed: list[str] = []
    if not args.dry_run:
        for t in targets:
            remove_task_worktree(project, t, worktrees_root=wt_root, archive_dir=archive_dir)
            removed.append(str(t))

    shown_removed = removed if not args.dry_run else [str(t) for t in targets]
    payload: dict[str, Any] = {
        "project_root": str(project),
        "dry_run": bool(args.dry_run),
        "discovered": [
            {"slug": info.slug, "path": str(info.worktree_path), "branch": info.branch_name} for info in existing
        ],
        "removed": shown_removed,
    }
    if args.json:
        _print_json(payload)
    else:
        if not targets:
            sys.stdout.write(f"Found {len(existing)} managed worktree(s). Pass --worktree PATH or --all to prune.\n")
        else:
            verb = "Would remove" if args.dry_run else "Removed"
            for p in shown_removed:
                sys.stdout.write(f"{verb}: {p}\n")
    return 0


def cmd_agent_step(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    op = str(args.step_command)
    if op == "start":
        req_file = Path(args.requirements_file).resolve() if args.requirements_file else None
        rdir = Path(args.run_dir).resolve() if args.run_dir else None
        out = svc.start(
            project_root=Path(args.workspace).resolve(),
            task=str(args.task),
            mode="plan_only" if args.plan_only else "unattended",
            requirements_file=req_file,
            run_dir=rdir,
            base_ref=str(args.base_ref),
        )
    elif op == "plan":
        req_file = Path(args.requirements_file).resolve() if args.requirements_file else None
        rdir = Path(args.run_dir).resolve() if args.run_dir else None
        out = svc.start(
            project_root=Path(args.workspace).resolve(),
            task=str(args.task),
            mode="plan_only",
            requirements_file=req_file,
            run_dir=rdir,
            base_ref=str(args.base_ref),
        )
    elif op == "status":
        out = svc.status(Path(args.run_dir))
    elif op == "respond":
        out = svc.respond(
            Path(args.run_dir),
            action=str(args.action),
            token=args.token,
            answers=list(args.answers or ()),
            detail=str(args.detail or ""),
        )
    elif op == "changes":
        out = svc.changes(Path(args.run_dir))
    elif op == "evidence":
        out = svc.evidence(Path(args.run_dir))
    elif op == "runs":
        roots = [Path(r).resolve() for r in (args.root or [Path.cwd()])]
        out = svc.runs(roots, needs_only=bool(args.needs), show_all=True)
    elif op == "verify":
        out = svc.verify(
            plan_run_dir=Path(args.plan).resolve(),
            workspace=Path(args.workspace).resolve(),
            base_commit=str(args.base_commit),
            branch_name=str(args.branch or ""),
        )
    else:
        raise ValueError(f"unknown agent-step command: {op!r}")
    _print_json(out)
    if op == "verify":
        return 0 if out.get("passed") else 1
    return 0


def cmd_mcp(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    server = MCPServer(service=svc, default_workspace=Path(args.workspace).resolve())
    return serve_stdio(server)
