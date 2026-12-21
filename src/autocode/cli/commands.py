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
import re
import subprocess
import sys
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from autocode.board import (
    board_snapshot,
    discover_run_dirs,
    format_board_json,
    load_run_summary,
    render_board_text,
    render_run_lines,
    run_interactive_board,
)
from autocode.loop import (
    LoopConfig,
    PlanError,
    RunMode,
    StateStore,
    is_lease_owner_alive,
    load_plan,
    read_lease,
    run_dir_lock,
)
from autocode.providers import (
    APPROVED_BACKEND_SPECS,
    APPROVED_BACKENDS,
    BackendRegistry,
    CLIBackendBase,
    ProviderBackend,
    RouteSpec,
    StageChoice,
    check_forbidden_billing_env,
    default_registry,
    independence_clash,
    load_stage_config,
    save_stage_config,
    stages_config_path,
    vendor_for_route,
)
from autocode.worktree import (
    WorktreeError,
    list_task_worktrees,
    remove_task_worktree,
    validate_clean_worktree_target,
    verify_tree_pin,
)

from .agent_step import (
    APPROVE_TOKEN_ENV,
    AgentStepService,
    _has_symlink_under_root,
    check_allowed_path,
    defaults_config_path,
    export_plan_markdown,
    load_default_pair,
    parse_route_spec,
    read_regular_file_text,
    resolve_default_routes,
    save_default_pair,
)
from .mcp_server import MCPServer, serve_stdio

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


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
    # When verifying an approved plan with an explicit --verifier override (and no --primary),
    # pair the override with the approved run's saved primary so reversed ambient defaults do not clash.
    plan_arg = getattr(args, "plan", None)
    if primary_raw is None and verifier_raw is not None and plan_arg:
        try:
            saved_state = StateStore(Path(plan_arg).resolve()).load()
            if saved_state.primary_backend and saved_state.primary_model:
                primary = RouteSpec(
                    backend=saved_state.primary_backend,
                    model=saved_state.primary_model,
                    reasoning_effort=saved_state.primary_effort or primary.reasoning_effort,
                )
        except Exception:  # noqa: BLE001 - verify() will report unreadable plan run_dir cleanly
            pass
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
    return AgentStepService(
        registry=registry,
        config=cfg,
        environ=env,
        explicit_verifier_override=bool(verifier_raw),
    )


def cmd_run(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    mode: RunMode = "plan_only" if getattr(args, "plan_only", False) else "unattended"
    req_file = Path(args.requirements_file) if getattr(args, "requirements_file", None) else None
    run_dir = Path(args.run_dir) if getattr(args, "run_dir", None) else None
    wt_root = Path(args.worktrees_root) if getattr(args, "worktrees_root", None) else None
    out = svc.start(
        project_root=Path(args.workspace),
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
        dest = None if export_path == "-" else Path(export_path)
        force = bool(getattr(args, "force", False))
        rendered = export_plan_markdown(plan, out_path=dest, force=force)
        if args.json:
            _print_json(
                {
                    "run_dir": str(rdir),
                    "revision": plan.revision,
                    "approval_token": plan.approval_token(),
                    "exported_to": str(dest.resolve()) if dest is not None else "stdout",
                }
            )
        elif dest is None:
            sys.stdout.write(rendered)
        else:
            sys.stdout.write(f"Exported plan r{plan.revision} ({plan.approval_token()}) to {dest.resolve()}\n")
        return 0

    if not getattr(args, "task", None):
        raise ValueError("`autocode plan` requires a task string or --export PATH --run-dir RUN")
    args.plan_only = True
    return cmd_run(args, registry=registry)


def cmd_approve(args: argparse.Namespace, *, registry: BackendRegistry | None = None) -> int:
    svc = _build_service(args, registry=registry)
    raw_tok = str(args.token).strip()
    if raw_tok == "-":
        raw_tok = os.environ.get(APPROVE_TOKEN_ENV, "").strip()
        if not raw_tok:
            raise PlanError(f"`autocode approve --token -` requires {APPROVE_TOKEN_ENV} to be set")
    out = svc.respond(Path(args.run_dir), action="approve_plan", token=raw_tok)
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
    raw_rdir = Path(args.run_dir)
    rdir = check_allowed_path(raw_rdir, None, label="run_dir")
    row = load_run_summary(rdir)
    if row.project_root and Path(row.project_root).is_dir():
        proj = Path(row.project_root)
        if _has_symlink_under_root(proj, raw_rdir):
            raise WorktreeError(f"refusing run_dir traversing symlink inside workspace: {raw_rdir}")
        if row.workspace and _has_symlink_under_root(proj, Path(row.workspace)):
            raise WorktreeError(f"refusing saved workspace traversing symlink inside workspace: {row.workspace}")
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
        plan_run_dir=Path(args.plan),
        workspace=Path(args.workspace),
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
    raw_rdir = Path(args.run_dir)
    rdir = check_allowed_path(raw_rdir, None, label="run_dir")
    receipt_path = rdir / "pr-receipt.json"
    md_path = rdir / "pr-body.md"
    if not receipt_path.exists() and not receipt_path.is_symlink():
        sys.stderr.write(f"No verified PR receipt found in {rdir}; run verification first.\n")
        return 1
    try:
        parsed_receipt = json.loads(read_regular_file_text(receipt_path, label="pr-receipt.json"))
    except (ValueError, WorktreeError, OSError) as err:
        sys.stderr.write(f"Refusing PR output: unreadable pr-receipt.json ({err})\n")
        return 1
    if not isinstance(parsed_receipt, dict):
        sys.stderr.write("Refusing PR output: pr-receipt.json root must be a JSON object.\n")
        return 1
    receipt: dict[str, Any] = parsed_receipt
    summary = load_run_summary(rdir)
    proj_root_dir = (
        Path(summary.project_root) if (summary.project_root and Path(summary.project_root).is_dir()) else None
    )
    if proj_root_dir is not None and _has_symlink_under_root(proj_root_dir, raw_rdir):
        sys.stderr.write(f"Refusing PR output: run_dir traverses symlink inside workspace: {raw_rdir}\n")
        return 1
    if summary.workspace and (
        Path(summary.workspace).is_symlink()
        or (proj_root_dir is not None and _has_symlink_under_root(proj_root_dir, Path(summary.workspace)))
    ):
        sys.stderr.write(
            f"Refusing PR output: saved workspace traverses symlink inside workspace: {summary.workspace!r}\n"
        )
        return 1
    expected_sha = str(receipt.get("source_tree_sha256") or "").strip().lower()
    target_ws_raw = str(receipt.get("verified_workspace") or summary.workspace or "").strip()
    if target_ws_raw:
        raw_target_ws = Path(target_ws_raw)
        if raw_target_ws.is_symlink() or (
            proj_root_dir is not None and _has_symlink_under_root(proj_root_dir, raw_target_ws)
        ):
            sys.stderr.write(
                f"Refusing PR output: verified workspace does not exist or is invalid: {target_ws_raw!r}\n"
            )
            return 1
    skip_pin = bool(getattr(args, "skip_pin_check", False))
    pin_checked = not skip_pin
    pin_valid: bool | None
    if skip_pin:
        pin_valid = None
    else:
        if not _SHA256_HEX_RE.fullmatch(expected_sha):
            sys.stderr.write("Refusing PR output: pr-receipt.json is missing a valid 64-hex source_tree_sha256.\n")
            return 1
        if not target_ws_raw:
            sys.stderr.write("Refusing PR output: no verified workspace recorded to validate source_tree_sha256 pin.\n")
            return 1
        target_ws = Path(target_ws_raw)
        if not target_ws.is_dir():
            sys.stderr.write(
                f"Refusing PR output: verified workspace does not exist or is invalid: {target_ws_raw!r}\n"
            )
            return 1
        raw_snap_kind = receipt.get("snapshot_kind")
        if raw_snap_kind in (None, "", "working_tree"):
            pin_valid = verify_tree_pin(target_ws.resolve(), expected_sha, snapshot_kind="working_tree")
        elif raw_snap_kind == "staged_index":
            pin_valid = verify_tree_pin(target_ws.resolve(), expected_sha, snapshot_kind="staged_index")
        else:
            sys.stderr.write(f"Refusing PR output: unknown snapshot_kind={raw_snap_kind!r}\n")
            return 1
        if not pin_valid:
            sys.stderr.write(f"Refusing PR output: workspace drifted from verified source_tree_sha256={expected_sha}\n")
            return 1
    md_text = read_regular_file_text(md_path, label="pr-body.md") if md_path.exists() or md_path.is_symlink() else ""
    if args.json:
        _print_json(
            {
                "run_dir": str(rdir),
                "pin_checked": pin_checked,
                "pin_valid": pin_valid,
                "verified_workspace": target_ws_raw,
                "receipt": receipt,
                "markdown": md_text,
            }
        )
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


def _pair_clash(primary: RouteSpec, verifier: RouteSpec) -> str | None:
    pv = vendor_for_route(primary.backend, primary.model)
    vv = vendor_for_route(verifier.backend, verifier.model)
    if pv == vv:
        return f"same vendor {pv!r} ({primary.backend}/{primary.model} vs {verifier.backend}/{verifier.model})"
    return independence_clash(primary.model, verifier.model)


def cmd_setup(args: argparse.Namespace) -> int:
    env = dict(os.environ)
    cfg_path = stages_config_path(env)
    cfg = load_stage_config(env=env)
    saved_p_backend, saved_v_backend = load_default_pair(env=env)
    cur_primary, cur_verifier = resolve_default_routes(environ=env)

    primary_arg = getattr(args, "primary", None)
    verifier_arg = getattr(args, "verifier", None)
    updated = bool(primary_arg or verifier_arg)

    if updated:
        next_primary = parse_route_spec(primary_arg, role="builder") if primary_arg else cur_primary
        if verifier_arg:
            next_verifier = parse_route_spec(verifier_arg, role="verifier")
        elif primary_arg and saved_v_backend is None and _pair_clash(next_primary, cur_verifier) is not None:
            # When the operator only sets --primary on a fresh config, pick a default cross-vendor verifier.
            alt_backend = "agy" if next_primary.backend == "codex" else "codex"
            next_verifier = parse_route_spec(alt_backend, role="verifier")
        else:
            next_verifier = cur_verifier

        # Validate strict cross-vendor independence BEFORE writing stages.toml or defaults.json (B3-18).
        clash = _pair_clash(next_primary, next_verifier)
        if clash is not None:
            raise ValueError(f"refusing same-vendor setup pair: {clash}")

        if primary_arg:
            b_map = dict(cfg.choices.get(next_primary.backend, {}))
            p_choice = StageChoice(model=next_primary.model, effort=next_primary.reasoning_effort)
            b_map["architect"] = p_choice
            b_map["builder"] = p_choice
            cfg.choices[next_primary.backend] = b_map
        if verifier_arg:
            v_map = dict(cfg.choices.get(next_verifier.backend, {}))
            v_choice = StageChoice(model=next_verifier.model, effort=next_verifier.reasoning_effort)
            v_map["plan_reviewer"] = v_choice
            v_map["verifier"] = v_choice
            cfg.choices[next_verifier.backend] = v_map

        save_stage_config(cfg, env=env)
        save_default_pair(next_primary.backend, next_verifier.backend, env=env)

    primary, verifier = resolve_default_routes(environ=env)
    payload = {
        "stages_config_path": str(cfg_path),
        "defaults_config_path": str(defaults_config_path(env)),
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
        p_eff = f" ({primary.reasoning_effort})" if primary.reasoning_effort else ""
        v_eff = f" ({verifier.reasoning_effort})" if verifier.reasoning_effort else ""
        sys.stdout.write(
            f"Config:   {cfg_path}\n"
            f"Primary:  {primary.backend}/{primary.model}{p_eff}\n"
            f"Verifier: {verifier.backend}/{verifier.model}{v_eff}\n"
        )
    return 0


def _probe_effective_route(
    reg: BackendRegistry,
    *,
    role: str,
    route: RouteSpec,
    workspace: Path,
    backends_report: Mapping[str, Mapping[str, Any]],
) -> tuple[bool, str]:
    binfo = backends_report.get(route.backend)
    if binfo is None:
        return False, f"{role} backend {route.backend!r} is not registered"
    if not binfo.get("installed"):
        return False, f"{role} backend {route.backend!r} is not installed: {binfo.get('reason') or 'missing CLI'}"
    if binfo.get("forbidden_env"):
        return False, f"{role} backend {route.backend!r} has forbidden billing env: {binfo['forbidden_env']}"
    if not binfo.get("signed_in"):
        return False, f"{role} backend {route.backend!r} is not signed in: {binfo.get('reason') or 'not signed in'}"
    backend = reg.get(route.backend)
    if backend is None:
        return False, f"{role} backend {route.backend!r} unavailable"
    try:
        backend.check_route(role, route, workspace)
    except RuntimeError as err:
        return False, f"{role} route {route.backend}/{route.model} not usable: {err}"
    return True, ""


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
        spec = APPROVED_BACKEND_SPECS[name]
        forbidden = check_forbidden_billing_env(name, env)
        info: dict[str, Any] = {
            "installed": False,
            "signed_in": False,
            "billing": None,
            "version": "",
            "forbidden_env": list(forbidden),
            "models_count": 0,
            "subscription_vendors": [],
            "reason": "",
        }
        if isinstance(backend, CLIBackendBase):
            try:
                backend.resolve_executable()
                info["installed"] = True
                info["version"] = backend.probe_version(ws)
            except RuntimeError as err:
                info["reason"] = str(err)
        elif isinstance(backend, ProviderBackend):
            info["installed"] = True
            info["version"] = "in-process"

        if info["installed"] and not forbidden and isinstance(backend, ProviderBackend):
            try:
                status = backend.login_check(ws)
                info["signed_in"] = status.signed_in
                info["billing"] = status.billing
                info["models_count"] = len(status.models)
                info["reason"] = status.reason
                if status.signed_in:
                    if spec.subscription_gateway:
                        # Gateway CLIs (opencode/kilocode) must prove authenticated subscription routes —
                        # never infer vendor from status.models[0] (B3-19).
                        discover_fn = getattr(backend, "discover_subscriptions", None)
                        if callable(discover_fn):
                            subs = discover_fn(ws)
                            gw_vendors = sorted({vendor_for_route(name, c.model) for c in subs})
                            info["subscription_vendors"] = gw_vendors
                            signed_in_vendors.update(gw_vendors)
                    else:
                        sample_model = status.models[0] if status.models else ""
                        v = vendor_for_route(name, sample_model)
                        info["subscription_vendors"] = [v]
                        signed_in_vendors.add(v)
            except RuntimeError as err:
                info["reason"] = str(err)
        backends_report[name] = info

    eff_primary, eff_verifier = resolve_default_routes(environ=env)
    p_ready, p_reason = _probe_effective_route(
        reg, role="builder", route=eff_primary, workspace=ws, backends_report=backends_report
    )
    v_ready, v_reason = _probe_effective_route(
        reg, role="verifier", route=eff_verifier, workspace=ws, backends_report=backends_report
    )
    clash = _pair_clash(eff_primary, eff_verifier)
    pair_reasons = [r for r in (p_reason, v_reason, clash or "") if r]
    effective_pair_ready = bool(p_ready and v_ready and clash is None)

    cross_vendor_ready = len(signed_in_vendors) >= 2
    payload = {
        "python": sys.version.split()[0],
        "git_ok": git_ok,
        "git_version": git_version,
        "cross_vendor_ready": cross_vendor_ready,
        "signed_in_vendors": sorted(signed_in_vendors),
        "effective_pair_ready": effective_pair_ready,
        "effective_pair": {
            "primary": f"{eff_primary.backend}/{eff_primary.model}",
            "verifier": f"{eff_verifier.backend}/{eff_verifier.model}",
            "primary_ready": p_ready,
            "verifier_ready": v_ready,
            "independent": clash is None,
            "ready": effective_pair_ready,
            "reasons": pair_reasons,
        },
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
        sys.stdout.write(
            f"Effective configured pair ({eff_primary.backend}/{eff_primary.model} + "
            f"{eff_verifier.backend}/{eff_verifier.model}): {'READY' if effective_pair_ready else 'NOT READY'}\n"
        )
        for reason in pair_reasons:
            sys.stdout.write(f"  ! {reason}\n")
    return 0 if (git_ok and effective_pair_ready) else 1


def _collect_run_workspace_ownership(
    project: Path,
    wt_root: Path | None,
    extra_targets: list[Path] | None = None,
) -> tuple[dict[Path, set[Path]], set[Path]]:
    """Collect known AutoCode run workspaces and workspaces held by a live worker lease (B3-06)."""
    scan_roots: list[Path] = [project]
    if wt_root is not None:
        scan_roots.append(wt_root)
    for t in extra_targets or ():
        if t.is_dir() and not t.is_symlink():
            scan_roots.append(t)
    known: dict[Path, set[Path]] = {}
    active: set[Path] = set()
    for rdir in discover_run_dirs(scan_roots):
        summary = load_run_summary(rdir)
        if not summary.workspace:
            continue
        ws_path = Path(summary.workspace).resolve()
        if summary.schema_era == "v2":
            known.setdefault(ws_path, set()).add(rdir.resolve())
            lease = read_lease(rdir)
            if lease is not None and is_lease_owner_alive(lease):
                active.add(ws_path)
        else:
            # Never claim ownership of legacy (tools/) worktrees; treat non-terminal legacy runs as active.
            if summary.status not in ("TASK_COMPLETE", "DONE", "STOPPED", "ABORTED"):
                active.add(ws_path)
    return known, active


def cmd_clean(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    wt_root = Path(args.worktrees_root) if getattr(args, "worktrees_root", None) else None
    archive_dir = Path(args.archive_dir) if getattr(args, "archive_dir", None) else None
    allow_dirty = bool(getattr(args, "force", False))

    explicit_target = [Path(args.worktree)] if getattr(args, "worktree", None) else []
    known_ws, _ = _collect_run_workspace_ownership(project, wt_root, extra_targets=explicit_target)
    existing = list_task_worktrees(project, worktrees_root=wt_root, known_run_workspaces=set(known_ws))
    targets: list[Path] = []
    if explicit_target:
        targets = explicit_target
    elif getattr(args, "all", False):
        targets = [info.worktree_path for info in existing]

    with ExitStack() as locks:
        # Lock in a stable order, then re-read leases after any waiting worker has finished.
        selected = {target.resolve() for target in targets}
        if not args.dry_run:
            for run in sorted(run for ws in selected for run in known_ws.get(ws, ())):
                locks.enter_context(run_dir_lock(run))
        known_now, active_now = _collect_run_workspace_ownership(project, wt_root, extra_targets=targets)
        if not args.dry_run and any(known_now.get(ws) != known_ws.get(ws) for ws in selected):
            raise WorktreeError("run ownership changed during cleanup")

        # Validate EVERY target with the single canonical eligibility check for BOTH --dry-run and real removal (B3-06/07).
        validated_targets: list[Path] = []
        for t in targets:
            validated = validate_clean_worktree_target(
                project,
                t,
                worktrees_root=wt_root,
                archive_dir=archive_dir,
                known_run_workspaces=set(known_now),
                active_run_workspaces=active_now,
                allow_dirty=allow_dirty,
            )
            validated_targets.append(validated)

        removed: list[str] = []
        if not args.dry_run:
            for t in validated_targets:
                remove_task_worktree(
                    project,
                    t,
                    worktrees_root=wt_root,
                    archive_dir=archive_dir,
                    known_run_workspaces=set(known_now),
                    active_run_workspaces=active_now,
                    allow_dirty=allow_dirty,
                )
                removed.append(str(t))

    shown_removed = removed if not args.dry_run else [str(t) for t in validated_targets]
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
        req_file = Path(args.requirements_file) if args.requirements_file else None
        rdir = Path(args.run_dir) if args.run_dir else None
        out = svc.start(
            project_root=Path(args.workspace),
            task=str(args.task),
            mode="plan_only" if args.plan_only else "unattended",
            requirements_file=req_file,
            run_dir=rdir,
            base_ref=str(args.base_ref),
        )
    elif op == "plan":
        req_file = Path(args.requirements_file) if args.requirements_file else None
        rdir = Path(args.run_dir) if args.run_dir else None
        out = svc.start(
            project_root=Path(args.workspace),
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
        roots = [Path(r) for r in (args.root or [Path.cwd()])]
        out = svc.runs(roots, needs_only=bool(args.needs), show_all=True)
    elif op == "verify":
        out = svc.verify(
            plan_run_dir=Path(args.plan),
            workspace=Path(args.workspace),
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
    ws = Path(args.workspace).resolve()
    extra_roots = [Path(r).resolve() for r in (getattr(args, "allow_root", None) or ())]
    allowed_roots = [ws, *extra_roots]
    svc = _build_service(args, registry=registry)
    server = MCPServer(service=svc, default_workspace=ws, allowed_roots=allowed_roots)
    return serve_stdio(server)
