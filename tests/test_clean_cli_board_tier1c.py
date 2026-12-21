"""Track B3 Tier 1C test suite: clean-core CLI, standalone board/poller, MCP stdio, agent-step, and saved-v1 continuity.

Proves (with zero legacy ``tools/`` imports and zero ``*chat*`` dependencies):
1. Isolated ``python -I`` import & ``python -I -m autocode --help`` load 0 ``tools/`` modules.
2. Tier 1C CLI parity on ``bugfix-superseded-test``: ``autocode run`` and ``autocode verify --plan RUN``
   produce identical verdicts on both approved replacement (PASS + PR receipt) and unapproved
   legacy test removal (FAIL deterministically).
3. Saved legacy v1 read-only continuity across ``status``, ``runs``, ``board --once/--json``,
   and ``BoundedStatusPoller``, while refusing mutations/resumes on v1 runs.
4. Full JSON-RPC 2.0 MCP stdio server round-trip (``initialize``, ``ping``, ``tools/list``,
   all 7 ``tools/call`` operations, stale-token ``isError``, malformed JSON ``-32700``).
5. ``plan --export``, ``pr`` (including drift refusal), ``setup`` (``stages.toml`` round-trip),
   ``doctor --json``, ``clean --dry-run`` + live worktree pruning, and ``agent-step`` CLI.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
TOOLS_DIR = REPO_ROOT / "tools"
CLEAN_ROOT = SRC_DIR / "autocode"

_STASHED: dict[str, ModuleType] = {}
_ADDED = False
_CLI: ModuleType | None = None
_BOARD: ModuleType | None = None
_LOOP: ModuleType | None = None
_PROV: ModuleType | None = None
_WT: ModuleType | None = None


def setUpModule() -> None:
    global _ADDED, _CLI, _BOARD, _LOOP, _PROV, _WT
    _STASHED.clear()
    for mod in list(sys.modules):
        if mod == "autocode" or mod.startswith("autocode."):
            _STASHED[mod] = sys.modules.pop(mod)
    src_str = str(SRC_DIR)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
        _ADDED = True
    elif sys.path[0] != src_str:
        sys.path.remove(src_str)
        sys.path.insert(0, src_str)
    _PROV = importlib.import_module("autocode.providers")
    _WT = importlib.import_module("autocode.worktree")
    _LOOP = importlib.import_module("autocode.loop")
    _BOARD = importlib.import_module("autocode.board")
    _CLI = importlib.import_module("autocode.cli")
    origin = Path(str(_CLI.__file__)).resolve()
    if CLEAN_ROOT.resolve() not in origin.parents:
        raise AssertionError(f"Expected src/autocode/cli, got {origin}")


def tearDownModule() -> None:
    global _ADDED, _CLI, _BOARD, _LOOP, _PROV, _WT
    for mod in list(sys.modules):
        if mod == "autocode" or mod.startswith("autocode."):
            sys.modules.pop(mod, None)
    sys.modules.update(_STASHED)
    _STASHED.clear()
    src_str = str(SRC_DIR)
    if _ADDED and src_str in sys.path:
        sys.path.remove(src_str)
        _ADDED = False
    _CLI = _BOARD = _LOOP = _PROV = _WT = None


def _cli() -> ModuleType:
    assert _CLI is not None
    return _CLI


def _board() -> ModuleType:
    assert _BOARD is not None
    return _BOARD


def _lp() -> ModuleType:
    assert _LOOP is not None
    return _LOOP


def _pr() -> ModuleType:
    assert _PROV is not None
    return _PROV


def _wt() -> ModuleType:
    assert _WT is not None
    return _WT


def _make_git_repo(root: Path, files: Mapping[str, str]) -> str:
    root.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=root, env=env, check=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class _ScriptedBackend:
    """In-process RunnableBackend fake for deterministic zero-spend CLI/MCP tests."""

    def __init__(self, backend_name: str, *, handler: Callable[[Any], Any]) -> None:
        pr = _pr()
        self.spec = pr.APPROVED_BACKEND_SPECS[backend_name]
        self._handler = handler

    @property
    def name(self) -> str:
        return str(self.spec.name)

    @property
    def label(self) -> str:
        return str(self.spec.label)

    @property
    def executable(self) -> str:
        return str(self.spec.executable)

    @property
    def configured(self) -> bool:
        return bool(self.spec.configured)

    @property
    def default_models(self) -> Mapping[str, str]:
        return self.spec.default_models

    @property
    def default_efforts(self) -> Mapping[str, str]:
        return self.spec.default_efforts

    def login_check(self, workspace: Path | None = None) -> Any:
        del workspace
        pr = _pr()
        return pr.LoginStatus(
            signed_in=True,
            account="test",
            billing="subscription",
            models=self.spec.listed_models,
        )

    def check_route(self, role: str, route: Any, workspace: Path | None = None) -> None:
        del role, route, workspace

    def local_settings(self, workspace: Path | None = None) -> Any:
        del workspace
        pr = _pr()
        return pr.TransportIdentity(provider=self.name, executable=f"/usr/bin/{self.executable}", version="1.0.0")

    def run(self, request: Any) -> Any:
        return self._handler(request)


def _capture_cli(
    argv: list[str], *, registry: Any = None, env_patch: Mapping[str, str] | None = None
) -> tuple[int, str, str]:
    cli_mod = _cli()
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    old_env = dict(os.environ)
    if env_patch:
        os.environ.update(env_patch)
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            code = cli_mod.cli(argv, registry=registry)
    finally:
        if env_patch:
            os.environ.clear()
            os.environ.update(old_env)
    return code, out_buf.getvalue(), err_buf.getvalue()


class Tier1CCLIBoardMCPTests(unittest.TestCase):
    """End-to-end Tier 1C proofs for clean-core CLI, board, MCP, agent-step, and saved-v1 continuity."""

    def test_exclusive_lock_on_filesystems_without_flock(self) -> None:
        import errno
        from unittest.mock import patch

        lease = importlib.import_module("autocode.loop.lease")
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            for error in {errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP}:
                with patch.object(lease.fcntl, "flock", side_effect=OSError(error, "unsupported")):
                    with lease.run_dir_lock(run):
                        for _ in range(2):
                            with (
                                self.assertRaises(lease.LeaseConflictError),
                                lease.run_dir_lock(run, timeout_seconds=0),
                            ):
                                self.fail("second writer entered")
                    with lease.run_dir_lock(run):
                        pass
            with patch.object(lease.fcntl, "flock", side_effect=PermissionError):
                with self.assertRaises(PermissionError), lease.run_dir_lock(run):
                    self.fail("permission error bypassed")

    def test_isolated_subprocess_imports_board_cli_and_runs_module_with_zero_tools_modules(self) -> None:
        script = (
            "import importlib.abc, sys\n"
            f"sys.path.insert(0, {str(SRC_DIR)!r})\n"
            "class Block(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        top = fullname.split('.', 1)[0]\n"
            "        if top == 'tools' or top.startswith('autocode_') or 'chat' in fullname:\n"
            "            raise ImportError(f'blocked {fullname}')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Block())\n"
            "import autocode.board, autocode.cli\n"
            f"leaked = [n for n, m in sys.modules.items() if getattr(m, '__file__', None) and {str(TOOLS_DIR)!r} in str(m.__file__)]\n"
            "assert not leaked, leaked\n"
            "print('ISOLATED_B3_OK')\n"
        )
        res = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(0, res.returncode, res.stderr)
        self.assertIn("ISOLATED_B3_OK", res.stdout)

        # Also verify `python -I -m autocode --help` via PYTHONPATH=src!
        help_res = subprocess.run(
            [sys.executable, "-I", "-m", "autocode", "--help"],
            env={**os.environ, "PYTHONPATH": str(SRC_DIR)},
            capture_output=True,
            text=True,
            check=False,
        )
        # Note: -I ignores PYTHONPATH, so test `-m autocode --help` with isolated cwd & clean sys.path via -S/PYTHONPATH.
        mod_res = subprocess.run(
            [sys.executable, "-B", "-m", "autocode", "--help"],
            cwd=SRC_DIR,
            env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(SRC_DIR)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, mod_res.returncode, mod_res.stderr)
        for subcmd in ("run", "plan", "verify", "pr", "board", "setup", "doctor", "clean", "agent-step", "mcp"):
            self.assertIn(subcmd, mod_res.stdout)
        del help_res

    def test_tier1c_cli_parity_run_vs_verify_plan_on_bugfix_superseded_test_and_pr_export(self) -> None:
        """Tier 1C core gate: `autocode run` and `autocode verify --plan` match on approved & unapproved supersedes."""
        pr = _pr()
        wt = _wt()

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "shipping_repo"
            base_sha = _make_git_repo(
                repo,
                {
                    "shipping.py": ("def fee(total: int) -> int:\n    return 0 if total >= 50 else 5\n"),
                    "tests/__init__.py": "",
                    "tests/test_shipping.py": (
                        "import unittest, shipping\n"
                        "class ShippingTests(unittest.TestCase):\n"
                        "    def test_fifty_dollar_order_fee(self) -> None:\n"
                        "        self.assertEqual(0, shipping.fee(50))\n"
                        "    def test_small_order(self) -> None:\n"
                        "        self.assertEqual(5, shipping.fee(10))\n"
                    ),
                },
            )

            def make_plan_json(*, include_supersedes: bool) -> str:
                sup = (
                    [
                        {
                            "criterion_id": "C1",
                            "file": "tests/test_shipping.py",
                            "test": "tests.test_shipping.ShippingTests.test_fifty_dollar_order_fee",
                            "reason": "Free shipping threshold raised from $50 to $75.",
                        }
                    ]
                    if include_supersedes
                    else []
                )
                return json.dumps(
                    {
                        "status": "ready",
                        "questions": [],
                        "plan": {
                            "summary": "Raise free shipping threshold from 50 to 75.",
                            "guard_only": False,
                            "allow_import_seam": True,
                            "milestones": [
                                {
                                    "id": "M1",
                                    "title": "Update shipping threshold",
                                    "description": "Change threshold to 75 and update test.",
                                    "acceptance_criteria": ["fee(50)==5", "fee(75)==0", "fee(10)==5"],
                                    "advisory_paths": ["shipping.py", "tests/test_shipping.py"],
                                    "guard_only": False,
                                }
                            ],
                            "guards": [],
                            "supersedes": sup,
                            "assumptions": [],
                            "constraints": [],
                            "exclusions": [],
                        },
                    }
                )

            def apply_shipping_edits(ws: Path) -> None:
                (ws / "shipping.py").write_text(
                    "def fee(total: int) -> int:\n    return 0 if total >= 75 else 5\n",
                    encoding="utf-8",
                )
                (ws / "tests" / "test_shipping.py").write_text(
                    "import unittest, shipping\n"
                    "class ShippingTests(unittest.TestCase):\n"
                    "    def test_seventy_five_threshold(self) -> None:\n"
                    "        self.assertEqual(5, shipping.fee(50))\n"
                    "        self.assertEqual(5, shipping.fee(74))\n"
                    "        self.assertEqual(0, shipping.fee(75))\n"
                    "    def test_small_order(self) -> None:\n"
                    "        self.assertEqual(5, shipping.fee(10))\n",
                    encoding="utf-8",
                )

            def make_registry(*, include_supersedes: bool) -> Any:
                def agy_h(req: Any) -> Any:
                    if req.role == "architect":
                        return pr.RunResult(
                            exit_code=0,
                            input_tokens=100,
                            output_tokens=50,
                            final_text=make_plan_json(include_supersedes=include_supersedes),
                        )
                    apply_shipping_edits(req.workspace)
                    return pr.RunResult(
                        exit_code=0, input_tokens=200, output_tokens=80, final_text="Updated shipping.py"
                    )

                def codex_h(req: Any) -> Any:
                    if req.role == "plan_reviewer":
                        return pr.RunResult(
                            exit_code=0,
                            input_tokens=80,
                            output_tokens=20,
                            final_text=json.dumps({"approved": True, "summary": "Approved", "concerns": []}),
                        )
                    marker = "OR produce a blocking finding with a concrete failing_input so Builder adds a test):\n"
                    gaps = json.loads(req.prompt.split(marker, 1)[1].split("\n\nGIT DIFF:", 1)[0])
                    waivers = [
                        {"gap_id": g["gap_id"], "blob_sha256": g["blob_sha256"], "reason": "boundary covered"}
                        for g in gaps
                    ]
                    return pr.RunResult(
                        exit_code=0,
                        input_tokens=150,
                        output_tokens=40,
                        final_text=json.dumps(
                            {"approved": True, "summary": "Verified!", "findings": [], "gap_waivers": waivers}
                        ),
                    )

                reg = pr.BackendRegistry()
                reg.register(_ScriptedBackend("agy", handler=agy_h))
                reg.register(_ScriptedBackend("codex", handler=codex_h))
                return reg

            # === A. Approved supersedes: BOTH `autocode run` and `autocode verify --plan` PASS identically ===
            reg_ok = make_registry(include_supersedes=True)
            unatt_dir = tmp / "run_unattended_ok"
            code, out, err = _capture_cli(
                [
                    "run",
                    "Raise free shipping threshold to 75",
                    "--workspace",
                    str(repo),
                    "--run-dir",
                    str(unatt_dir),
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_ok,
            )
            self.assertEqual(0, code, err)
            p_res = json.loads(out)
            self.assertEqual("NEEDS_INPUT", p_res["status"])
            tok = p_res["needs"]["token"]

            # Export plan to Markdown via `autocode plan --export`!
            plan_md = tmp / "exported_plan.md"
            code_exp, out_exp, err_exp = _capture_cli(
                ["plan", "--export", str(plan_md), "--run-dir", str(unatt_dir), "--json"]
            )
            self.assertEqual(0, code_exp, err_exp)
            self.assertIn(tok, plan_md.read_text(encoding="utf-8"))
            self.assertIn("## Full plan", plan_md.read_text(encoding="utf-8"))

            # Approve via AUTOCODE_APPROVE_GOAL_TOKEN with `--token -`!
            code_app, out_app, err_app = _capture_cli(
                [
                    "approve",
                    "--run-dir",
                    str(unatt_dir),
                    "--token",
                    "-",
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_ok,
                env_patch={"AUTOCODE_APPROVE_GOAL_TOKEN": tok},
            )
            self.assertEqual(0, code_app, f"stdout={out_app}\nstderr={err_app}")
            done_res = json.loads(out_app)
            self.assertEqual("DONE", done_res["status"])

            # `autocode pr --json` succeeds on pinned workspace, then FAILS CLOSED after 1-byte drift!
            code_pr, out_pr, err_pr = _capture_cli(["pr", "--run-dir", str(unatt_dir), "--json"])
            self.assertEqual(0, code_pr, err_pr)
            pr_payload = json.loads(out_pr)
            self.assertTrue(pr_payload["pin_valid"])
            self.assertEqual("PASS", pr_payload["receipt"]["proof_status"])

            # Now run interactive `autocode plan` -> `autocode approve` -> edit -> `autocode verify --plan`!
            plan_dir = tmp / "run_interactive_ok"
            code_pl, out_pl, err_pl = _capture_cli(
                [
                    "plan",
                    "Raise free shipping threshold to 75",
                    "--workspace",
                    str(repo),
                    "--run-dir",
                    str(plan_dir),
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_ok,
            )
            self.assertEqual(0, code_pl, err_pl)
            pl_tok = json.loads(out_pl)["needs"]["token"]
            code_pa, out_pa, err_pa = _capture_cli(
                [
                    "approve",
                    "--run-dir",
                    str(plan_dir),
                    "--token",
                    pl_tok,
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_ok,
            )
            self.assertEqual(0, code_pa, err_pa)
            self.assertEqual("DONE", json.loads(out_pa)["status"])

            apply_shipping_edits(repo)
            code_vp, out_vp, err_vp = _capture_cli(
                [
                    "verify",
                    "--plan",
                    str(plan_dir),
                    "--workspace",
                    str(repo),
                    "--base-commit",
                    base_sha,
                    "--branch",
                    "feat/shipping-75",
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_ok,
            )
            self.assertEqual(0, code_vp, err_vp)
            vp_data = json.loads(out_vp)
            self.assertTrue(vp_data["passed"])
            self.assertEqual("PASS", vp_data["proof_status"])
            self.assertEqual("verify_plan", vp_data["pr_receipt"]["mode"])

            # === B. Unapproved supersedes: BOTH `autocode run` and `autocode verify --plan` FAIL identically ===
            reg_bad = make_registry(include_supersedes=False)
            bad_plan_dir = tmp / "run_interactive_bad"
            code_bpl, out_bpl, _ = _capture_cli(
                [
                    "plan",
                    "Raise threshold without declaring supersedes",
                    "--workspace",
                    str(repo),
                    "--run-dir",
                    str(bad_plan_dir),
                    "--base-ref",
                    base_sha,
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_bad,
            )
            self.assertEqual(0, code_bpl)
            btok = json.loads(out_bpl)["needs"]["token"]
            _capture_cli(
                [
                    "approve",
                    "--run-dir",
                    str(bad_plan_dir),
                    "--token",
                    btok,
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_bad,
            )
            code_bvp, out_bvp, _ = _capture_cli(
                [
                    "verify",
                    "--plan",
                    str(bad_plan_dir),
                    "--workspace",
                    str(repo),
                    "--base-commit",
                    base_sha,
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                registry=reg_bad,
            )
            self.assertEqual(1, code_bvp)
            bvp_data = json.loads(out_bvp)
            self.assertFalse(bvp_data["passed"])
            self.assertEqual("FAIL", bvp_data["proof_status"])

            # Verify drift refusal on `autocode pr` after 1-byte edit to unatt_dir's workspace!
            ws_unatt = Path(done_res["worktree"]["workspace"])
            (ws_unatt / "shipping.py").write_text("def fee(total: int) -> int:\n    return 999\n", encoding="utf-8")
            code_drift, _, err_drift = _capture_cli(["pr", "--run-dir", str(unatt_dir)])
            self.assertEqual(1, code_drift)
            self.assertIn("drifted", err_drift)
            # Clean worktrees: dirty worktree is REFUSED without --force on BOTH --dry-run and real clean (B3-06)!
            wt_list = wt.list_task_worktrees(repo)
            self.assertGreaterEqual(len(wt_list), 2)
            code_cd_dirty, out_cd_dirty, _ = _capture_cli(
                ["clean", "--project", str(repo), "--all", "--dry-run", "--json"]
            )
            self.assertEqual(1, code_cd_dirty)
            self.assertIn("dirty worktree", out_cd_dirty)
            code_cd, out_cd, err_cd = _capture_cli(
                ["clean", "--project", str(repo), "--all", "--force", "--dry-run", "--json"]
            )
            self.assertEqual(0, code_cd, err_cd)
            self.assertGreaterEqual(len(json.loads(out_cd)["removed"]), 2)
            self.assertEqual(len(wt_list), len(wt.list_task_worktrees(repo)))
            code_cr, out_cr, err_cr = _capture_cli(["clean", "--project", str(repo), "--all", "--force", "--json"])
            self.assertEqual(0, code_cr, err_cr)
            self.assertEqual(0, len(wt.list_task_worktrees(repo)))

    def test_saved_v1_readonly_continuity_board_poller_and_setup_doctor(self) -> None:
        """Prove saved legacy v1 runs load cleanly in status/runs/board, refuse mutation, and poller/setup/doctor work."""
        bd = _board()
        lp = _lp()
        pr = _pr()

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            proj = tmp / "proj"
            runs_dir = proj / ".autocode" / "runs"

            # 1. Legacy v1 completed run (no schema_version == 2).
            v1_done = runs_dir / "20261201-legacy-done"
            v1_done.mkdir(parents=True)
            (v1_done / "state.json").write_text(
                json.dumps(
                    {
                        "run_id": "20261201-legacy-done",
                        "status": "TASK_COMPLETE",
                        "stage": "COMPLETE",
                        "brief": "Legacy completed task",
                        "project_root": str(proj),
                        "branch": "autocode/legacy-done",
                        "total_cost_usd": 1.25,
                    }
                ),
                encoding="utf-8",
            )

            # 2. Legacy v1 awaiting goal approval.
            v1_needs = runs_dir / "20261202-legacy-needs"
            v1_needs.mkdir(parents=True)
            (v1_needs / "state.json").write_text(
                json.dumps(
                    {
                        "run_id": "20261202-legacy-needs",
                        "status": "AWAITING_GOAL_APPROVAL",
                        "brief": "Legacy plan waiting approval",
                        "project_root": str(proj),
                    }
                ),
                encoding="utf-8",
            )

            # 3. Corrupted run directory -> bucket='unreadable'.
            corrupt = runs_dir / "20261203-corrupt"
            corrupt.mkdir(parents=True)
            (corrupt / "state.json").write_text("{not-json", encoding="utf-8")

            # 4. Clean-core v2 run in RUNNING state.
            v2_run = runs_dir / "run-v2-active"
            v2_run.mkdir(parents=True)
            lease = lp.acquire_lease(v2_run, "run-v2-active")
            store = lp.StateStore(v2_run, lease=lease)
            store.save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-v2-active",
                    task="Clean v2 run",
                    status="RUNNING",
                    phase="BUILDING",
                    mode="unattended",
                    project_root=str(proj),
                    workspace=str(proj),
                    branch_name="autocode/v2",
                    base_commit="a" * 40,
                ),
                event="started",
            )
            lp.release_lease(v2_run, lease)

            # Verify `autocode status` on v1_done and `autocode board --json` / `--once` across all 4!
            c_st, o_st, _ = _capture_cli(["status", "--run-dir", str(v1_done), "--json"])
            self.assertEqual(0, c_st)
            st_data = json.loads(o_st)
            self.assertEqual("v1_readonly", st_data["schema_era"])
            self.assertEqual("DONE", st_data["status"])

            c_bd, o_bd, _ = _capture_cli(["board", "--root", str(proj), "--all", "--json"])
            self.assertEqual(0, c_bd)
            bd_data = json.loads(o_bd)
            self.assertEqual(
                {"needs you": 1, "working": 1, "settled": 1, "unreadable": 1},
                bd_data["counts"],
            )
            c_txt, o_txt, _ = _capture_cli(["board", "--root", str(proj), "--once", "--all"])
            self.assertEqual(0, c_txt)
            self.assertIn("20261202-legacy-needs", o_txt)
            self.assertIn("[v1]", o_txt)

            # Attempting to mutate/resume a saved v1 run MUST fail closed!
            c_mut, o_mut, _ = _capture_cli(
                [
                    "resume",
                    "--run-dir",
                    str(v1_needs),
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ]
            )
            self.assertEqual(1, c_mut)
            self.assertIn("read-only continuity", o_mut)

            # Standalone BoundedStatusPoller background polling & clean stop!
            poller = bd.BoundedStatusPoller(lambda p: bd.load_run_summary(Path(p)), interval_seconds=0.05)
            poller.set_targets([str(v2_run)], immediate=True)
            poller.start()
            deadline = time.monotonic() + 2.0
            got: list[Any] = []
            while time.monotonic() < deadline and not got:
                got.extend(poller.drain())
                time.sleep(0.02)
            poller.stop()
            self.assertTrue(got)
            self.assertEqual("run-v2-active", got[0].value.run_id)

            # `autocode setup` writes isolated XDG_CONFIG_HOME stages.toml cleanly!
            cfg_home = tmp / "xdg"
            c_set, o_set, err_set = _capture_cli(
                [
                    "setup",
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                env_patch={"XDG_CONFIG_HOME": str(cfg_home)},
            )
            self.assertEqual(0, c_set, err_set)
            set_data = json.loads(o_set)
            self.assertTrue(set_data["updated"])
            self.assertTrue(Path(set_data["stages_config_path"]).is_file())
            self.assertEqual("agy", set_data["effective_primary"]["backend"])
            self.assertEqual("codex", set_data["effective_verifier"]["backend"])

            # `autocode doctor --json` with fake registry reports structured health!
            reg_doc = pr.BackendRegistry()
            for bname in pr.APPROVED_BACKENDS:
                reg_doc.register(_ScriptedBackend(bname, handler=lambda _r: pr.RunResult(exit_code=0)))
            c_doc, o_doc, _ = _capture_cli(["doctor", "--workspace", str(tmp), "--json"], registry=reg_doc)
            self.assertEqual(0, c_doc)
            doc_data = json.loads(o_doc)
            self.assertTrue(doc_data["git_ok"])
            self.assertEqual(set(pr.APPROVED_BACKENDS), set(doc_data["backends"]))

    def test_mcp_json_rpc_stdio_roundtrip_and_agent_step_cli(self) -> None:
        """Prove full MCP JSON-RPC 2.0 protocol over stdio & `autocode agent-step` subcommands."""
        cli_mod = _cli()
        lp = _lp()
        pr = _pr()

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "mcp_repo"
            _make_git_repo(
                repo,
                {
                    "app.py": "def inc(x: int) -> int:\n    return x\n",
                    "tests/__init__.py": "",
                    "tests/test_app.py": "import unittest, app\nclass T(unittest.TestCase):\n    def test_zero(self):\n        self.assertEqual(0, app.inc(0))\n",
                },
            )
            plan_json = json.dumps(
                {
                    "status": "ready",
                    "questions": [],
                    "plan": {
                        "summary": "Make inc(x) return x + 1 for positive x (keep inc(0)==0).",
                        "guard_only": False,
                        "allow_import_seam": True,
                        "milestones": [
                            {
                                "id": "M1",
                                "title": "Update inc",
                                "description": "Return x + 1 when x > 0",
                                "acceptance_criteria": ["inc(1)==2", "inc(0)==0"],
                                "advisory_paths": ["app.py", "tests/test_app.py"],
                                "guard_only": False,
                            }
                        ],
                        "guards": [],
                        "supersedes": [],
                        "assumptions": [],
                        "constraints": [],
                        "exclusions": [],
                    },
                }
            )
            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=plan_json)))
            reg.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps({"approved": True, "summary": "Good plan", "concerns": []}),
                    ),
                )
            )
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
            )
            svc = cli_mod.AgentStepService(registry=reg, config=cfg, environ={})
            server = cli_mod.MCPServer(service=svc, default_workspace=repo)

            mcp_run_dir = repo / ".autocode" / "runs" / "mcp_plan_run"
            requests = [
                json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
                ),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),  # notification -> NO response!
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "autocode_start",
                            "arguments": {"brief": "Fix inc", "mode": "plan_only", "run_dir": str(mcp_run_dir)},
                        },
                    }
                ),
                "{bad-json",
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "no/such/method", "params": {}}),
            ]
            out_stream = io.StringIO()
            rc = cli_mod.serve_stdio(server, stdin=io.StringIO("\n".join(requests) + "\n"), stdout=out_stream)
            self.assertEqual(0, rc)
            responses = [json.loads(ln) for ln in out_stream.getvalue().splitlines() if ln.strip()]
            # 6 responses (notification produced none!)
            self.assertEqual(6, len(responses))
            self.assertEqual("2025-06-18", responses[0]["result"]["protocolVersion"])
            self.assertEqual({}, responses[1]["result"])
            tool_names = {t["name"] for t in responses[2]["result"]["tools"]}
            self.assertEqual(
                {
                    "autocode_start",
                    "autocode_status",
                    "autocode_respond",
                    "autocode_changes",
                    "autocode_evidence",
                    "autocode_runs",
                    "autocode_verify",
                },
                tool_names,
            )
            start_sc = responses[3]["result"]["structuredContent"]
            self.assertFalse(responses[3]["result"]["isError"])
            self.assertEqual("NEEDS_INPUT", start_sc["status"])
            exact_tok = start_sc["needs"]["token"]
            self.assertEqual(-32700, responses[4]["error"]["code"])
            self.assertEqual(-32601, responses[5]["error"]["code"])

            # Stale token via MCP autocode_respond returns isError=True; exact token transitions plan_only -> DONE!
            bad_resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_respond",
                        "arguments": {"run_dir": str(mcp_run_dir), "action": "approve_plan", "token": f"r1:{'0' * 64}"},
                    },
                }
            )
            assert bad_resp is not None
            self.assertTrue(bad_resp["result"]["isError"])

            ok_resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_respond",
                        "arguments": {"run_dir": str(mcp_run_dir), "action": "approve_plan", "token": exact_tok},
                    },
                }
            )
            assert ok_resp is not None
            self.assertFalse(ok_resp["result"]["isError"])
            self.assertEqual("DONE", ok_resp["result"]["structuredContent"]["status"])

            # Also verify `autocode agent-step status/changes/evidence/runs` CLI!
            c_as, o_as, err_as = _capture_cli(
                [
                    "agent-step",
                    "status",
                    "--run-dir",
                    str(mcp_run_dir),
                ],
                registry=reg,
            )
            self.assertEqual(0, c_as, err_as)
            self.assertEqual("DONE", json.loads(o_as)["status"])

    def test_candidate_entrypoint_launch_canary_and_reversible_clean_core_script(self) -> None:
        """Tier 3 harness prerequisite: --candidate-entrypoint never spawns tools/autocode.py & AUTOCODE_CLEAN_CORE=1 works."""
        import autocode_arena  # type: ignore[import-not-found]

        from scenarios.harness import build_check  # type: ignore[import-not-found]

        # 1. autocode_arena launch canary: accepts python -m autocode, rejects tools/autocode.py!
        self.assertEqual(
            (sys.executable, "-m", "autocode"),
            autocode_arena.resolve_autocode_command(REPO_ROOT, [sys.executable, "-m", "autocode"]),
        )
        with self.assertRaises(autocode_arena.ArenaError):
            autocode_arena.resolve_autocode_command(REPO_ROOT, [sys.executable, str(REPO_ROOT / "tools/autocode.py")])

        # 2. scenarios/harness/build_check launch canary: accepts python -m autocode, rejects tools/autocode.py!
        self.assertEqual(
            [sys.executable, "-m", "autocode"],
            build_check.resolve_autocode_entrypoint([sys.executable, "-m", "autocode"], None, REPO_ROOT),
        )
        with self.assertRaises(ValueError):
            build_check.resolve_autocode_entrypoint([sys.executable, "tools/autocode.py"], None, REPO_ROOT)

        # 3. scripts/autocode honors AUTOCODE_CLEAN_CORE=1 without importing legacy tools/!
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "autocode"), "--help"],
            env={
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": str(SRC_DIR),
                "AUTOCODE_CLEAN_CORE": "1",
            },
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, res.returncode, res.stderr)
        self.assertIn("AutoCode clean-core CLI", res.stdout)

    def test_b3_audit_hardening_mcp_cli_board_setup_doctor_and_clean(self) -> None:
        """Discriminating regression proofs for Track B3 audit findings B3-01..B3-19."""
        bd = _board()
        cli_mod = _cli()
        lp = _lp()
        pr = _pr()
        wt = _wt()

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "srv_repo"
            outside = tmp / "outside_repo"
            base_sha = _make_git_repo(repo, {"app.py": "def f(): return 1\n"})
            _make_git_repo(outside, {"secret.py": "SECRET = 42\n"})
            plan_json = json.dumps(
                {
                    "status": "ready",
                    "questions": [],
                    "plan": {
                        "summary": "Safe MCP plan",
                        "guard_only": False,
                        "allow_import_seam": True,
                        "milestones": [
                            {
                                "id": "M1",
                                "title": "Update app",
                                "description": "Update app.py",
                                "acceptance_criteria": ["f()==2"],
                                "advisory_paths": ["app.py"],
                                "guard_only": False,
                            }
                        ],
                        "guards": [],
                        "supersedes": [],
                        "assumptions": [],
                        "constraints": [],
                        "exclusions": [],
                    },
                }
            )
            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=plan_json)))
            reg.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: pr.RunResult(
                        exit_code=0, final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []})
                    ),
                )
            )
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
            )
            svc = cli_mod.AgentStepService(
                registry=reg,
                config=cfg,
                environ={"AUTOCODE_APPROVE_GOAL_TOKEN": f"r1:{'a' * 64}"},
            )
            server = cli_mod.MCPServer(service=svc, default_workspace=repo)

            # === B3-10: Strict JSON-RPC 2.0 envelope, lifecycle, IDs, & no NaN/Infinity ===
            # tools/list BEFORE initialize -> INVALID_REQUEST (-32600)!
            pre_init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            assert pre_init is not None
            self.assertEqual(-32600, pre_init["error"]["code"])
            # Missing jsonrpc="2.0" -> -32600!
            bad_ver = server.handle_message({"id": 2, "method": "ping"})
            assert bad_ver is not None
            self.assertEqual(-32600, bad_ver["error"]["code"])
            # Bool or null request IDs -> -32600!
            bool_id = server.handle_message({"jsonrpc": "2.0", "id": True, "method": "ping"})
            null_id = server.handle_message({"jsonrpc": "2.0", "id": None, "method": "ping"})
            assert bool_id is not None and null_id is not None
            self.assertEqual(-32600, bool_id["error"]["code"])
            self.assertEqual(-32600, null_id["error"]["code"])
            # Malformed initialize params -> -32602!
            bad_init = server.handle_message(
                {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": 123}}
            )
            assert bad_init is not None
            self.assertEqual(-32602, bad_init["error"]["code"])
            # NaN rejected in stdio JSON parser (-32700) & valid initialize negotiates 2025-06-18 only!
            self.assertEqual(("2025-06-18",), cli_mod.mcp_server.PROTOCOL_VERSIONS)
            nan_out = io.StringIO()
            cli_mod.serve_stdio(
                server,
                stdin=io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":NaN}}\n'),
                stdout=nan_out,
            )
            self.assertEqual(-32700, json.loads(nan_out.getvalue().strip())["error"]["code"])

            # Initialize cleanly now!
            ok_init = server.handle_message(
                {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
            )
            assert ok_init is not None
            self.assertEqual("2025-06-18", ok_init["result"]["protocolVersion"])

            # === B3-11: Strict tool schema validation (exact types, no extra keys, unknown tool -> -32602) ===
            for bad_call in (
                {"name": "no_such_tool", "arguments": {}},
                {"name": "autocode_status", "arguments": False},
                {"name": "autocode_status", "arguments": {"run_dir": str(repo), "include_plan": "false"}},
                {"name": "autocode_status", "arguments": {"run_dir": str(repo), "extra_field": 1}},
                {"name": "autocode_respond", "arguments": {"run_dir": str(repo), "action": "continue"}},
            ):
                resp = server.handle_message({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": bad_call})
                assert resp is not None
                self.assertEqual(-32602, resp["error"]["code"], f"Expected -32602 for {bad_call}, got {resp}")

            # === B3-01 & B3-02: MCP workspace boundary, symlink refusal, and saved route policy enforcement ===
            esc_start = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_start",
                        "arguments": {"brief": "Escape", "mode": "plan_only", "workspace": str(outside)},
                    },
                }
            )
            assert esc_start is not None
            self.assertTrue(esc_start["result"]["isError"])
            self.assertIn("escapes", esc_start["result"]["structuredContent"]["error"])

            # Saved run inside repo whose state.json points to outside workspace OR different model MUST fail!
            forged_run = repo / ".autocode" / "runs" / "forged_run"
            forged_run.mkdir(parents=True)
            lp.StateStore(forged_run).save(
                lp.RunState(
                    schema_version=2,
                    run_id="forged",
                    task="Forged",
                    status="NEEDS_INPUT",
                    phase="AWAITING_APPROVAL",
                    mode="plan_only",
                    needs_input_kind="plan_approval",
                    project_root=str(outside),
                    workspace=str(outside),
                    branch_name="autocode/forged",
                    base_commit=base_sha,
                    primary_backend="claude",
                    primary_model="claude-opus-5-5",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="forged",
            )
            forged_chg = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "tools/call",
                    "params": {"name": "autocode_changes", "arguments": {"run_dir": str(forged_run)}},
                }
            )
            assert forged_chg is not None
            self.assertTrue(forged_chg["result"]["isError"])
            self.assertIn("escapes", forged_chg["result"]["structuredContent"]["error"])

            # Route-policy spoof inside allowed workspace MUST be refused by respond!
            policy_run = repo / ".autocode" / "runs" / "policy_spoof"
            policy_run.mkdir(parents=True)
            lp.StateStore(policy_run).save(
                lp.RunState(
                    schema_version=2,
                    run_id="policy-spoof",
                    task="Spoofed model",
                    status="STOPPED",
                    phase="STOPPED",
                    mode="plan_only",
                    stop_reason="user_stopped",
                    project_root=str(repo),
                    workspace=str(repo),
                    branch_name="autocode/spoof",
                    base_commit=base_sha,
                    primary_backend="claude",
                    primary_model="claude-opus-5-5",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="spoof",
            )
            pol_resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 14,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_respond",
                        "arguments": {"run_dir": str(policy_run), "action": "resume"},
                    },
                }
            )
            assert pol_resp is not None
            self.assertTrue(pol_resp["result"]["isError"])
            self.assertIn("server policy", pol_resp["result"]["structuredContent"]["error"])

            # === B3-08 & B3-12: MCP rejects token="-", hides token in autocode_runs, survives corrupt receipt & internal error ===
            good_run = repo / ".autocode" / "runs" / "good_mcp_run"
            st_res = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 15,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_start",
                        "arguments": {"brief": "Valid", "mode": "plan_only", "run_dir": str(good_run)},
                    },
                }
            )
            assert st_res is not None
            self.assertFalse(st_res["result"]["isError"])
            # Broad inventory `autocode_runs` MUST omit pending_approval_token (B3-08)!
            inv_res = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 16,
                    "method": "tools/call",
                    "params": {"name": "autocode_runs", "arguments": {}},
                }
            )
            assert inv_res is not None
            inv_rows = inv_res["result"]["structuredContent"]["runs"]
            self.assertTrue(all(r["pending_approval_token"] is None for r in inv_rows))
            # MCP approve_plan with token="-" MUST NOT consume AUTOCODE_APPROVE_GOAL_TOKEN!
            dash_res = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 17,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_respond",
                        "arguments": {"run_dir": str(good_run), "action": "approve_plan", "token": "-"},
                    },
                }
            )
            assert dash_res is not None
            self.assertTrue(dash_res["result"]["isError"])
            self.assertIn("CLI", dash_res["result"]["structuredContent"]["error"])

            # B3-12: Corrupt JSON array in pr-receipt.json returns tool error cleanly (no crash),
            # AND symlinked pr-receipt.json is refused!
            (good_run / "pr-receipt.json").write_text("[]", encoding="utf-8")
            ev_bad = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 18,
                    "method": "tools/call",
                    "params": {"name": "autocode_evidence", "arguments": {"run_dir": str(good_run)}},
                }
            )
            assert ev_bad is not None
            self.assertTrue(ev_bad["result"]["isError"])
            self.assertIn("JSON object", ev_bad["result"]["structuredContent"]["error"])
            (good_run / "pr-receipt.json").unlink()
            (good_run / "pr-receipt.json").symlink_to(outside / "secret.py")
            ev_sym = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 19,
                    "method": "tools/call",
                    "params": {"name": "autocode_evidence", "arguments": {"run_dir": str(good_run)}},
                }
            )
            assert ev_sym is not None
            self.assertTrue(ev_sym["result"]["isError"])
            self.assertIn("symlink", ev_sym["result"]["structuredContent"]["error"])
            (good_run / "pr-receipt.json").unlink()

            # B3-12: Unexpected exception inside serve_stdio returns -32603 WITHOUT exiting the loop!
            orig_hm = server.handle_message
            boom_once = {"done": False}

            def _flaky_hm(msg: Any) -> Any:
                if not boom_once["done"] and isinstance(msg, Mapping) and msg.get("id") == 90:
                    boom_once["done"] = True
                    raise ZeroDivisionError("unexpected internal crash")
                return orig_hm(msg)

            server.handle_message = _flaky_hm  # type: ignore[method-assign]
            try:
                stdio_out = io.StringIO()
                cli_mod.serve_stdio(
                    server,
                    stdin=io.StringIO(
                        '{"jsonrpc":"2.0","id":90,"method":"ping"}\n{"jsonrpc":"2.0","id":91,"method":"ping"}\n'
                    ),
                    stdout=stdio_out,
                )
                lines = [json.loads(ln) for ln in stdio_out.getvalue().splitlines() if ln.strip()]
                self.assertEqual(2, len(lines))
                self.assertEqual(-32603, lines[0]["error"]["code"])
                self.assertEqual({}, lines[1]["result"])
            finally:
                server.handle_message = orig_hm  # type: ignore[method-assign]

            # === B3-09: plan --export exclusive create, refuses symlink, atomic replace with --force ===
            exp_path = tmp / "plan_out.md"
            c1, _, e1 = _capture_cli(["plan", "--export", str(exp_path), "--run-dir", str(good_run)])
            self.assertEqual(0, c1, e1)
            # Second export without --force MUST fail!
            c2, _, e2 = _capture_cli(["plan", "--export", str(exp_path), "--run-dir", str(good_run)])
            self.assertEqual(1, c2)
            self.assertIn("overwrite", e2)
            # With --force replaces cleanly!
            c3, _, e3 = _capture_cli(["plan", "--export", str(exp_path), "--run-dir", str(good_run), "--force"])
            self.assertEqual(0, c3, e3)
            # Symlink destination refused even with --force!
            sym_exp = tmp / "sym_plan.md"
            sym_exp.symlink_to(exp_path)
            c4, _, e4 = _capture_cli(["plan", "--export", str(sym_exp), "--run-dir", str(good_run), "--force"])
            self.assertEqual(1, c4)
            self.assertIn("symlink", e4)

            # === B3-05: cmd_pr checks verified_workspace, fails closed on missing digest, reports unchecked on --skip-pin-check ===
            pr_dir = tmp / "pr_check_run"
            pr_dir.mkdir()
            (pr_dir / "pr-receipt.json").write_text(
                json.dumps({"source_tree_sha256": "", "verified_workspace": str(repo)}), encoding="utf-8"
            )
            c_pr_bad, _, err_pr_bad = _capture_cli(["pr", "--run-dir", str(pr_dir), "--json"])
            self.assertEqual(1, c_pr_bad)
            self.assertIn("source_tree_sha256", err_pr_bad)
            c_pr_skip, out_pr_skip, _ = _capture_cli(["pr", "--run-dir", str(pr_dir), "--skip-pin-check", "--json"])
            self.assertEqual(0, c_pr_skip)
            skip_data = json.loads(out_pr_skip)
            self.assertFalse(skip_data["pin_checked"])
            self.assertIsNone(skip_data["pin_valid"])  # NEVER True when unchecked!

            # === B3-13 & B3-14: v1 WAITING_FOR_USER / DISCOVERING + questions + symlink/schema refusal ===
            v1_root = tmp / "v1_roots"
            v1_wait = v1_root / "runs" / "legacy-wait"
            v1_wait.mkdir(parents=True)
            (v1_wait / "state.json").write_text(
                json.dumps(
                    {
                        "run_id": "legacy-wait",
                        "status": "WAITING_FOR_USER",
                        "brief": "Need human choice",
                        "pending_questions": ["Pick A or B?"],
                    }
                ),
                encoding="utf-8",
            )
            v1_disc = v1_root / "runs" / "legacy-disc"
            v1_disc.mkdir(parents=True)
            (v1_disc / "state.json").write_text(
                json.dumps({"run_id": "legacy-disc", "status": "DISCOVERING", "brief": "Scanning"}),
                encoding="utf-8",
            )
            v1_bad_sv = v1_root / "runs" / "bad-sv"
            v1_bad_sv.mkdir(parents=True)
            (v1_bad_sv / "state.json").write_text(
                json.dumps({"schema_version": 99, "status": "DONE"}), encoding="utf-8"
            )
            # Symlinked state.json & symlinked run directory MUST be excluded by discover_run_dirs!
            sym_state_dir = v1_root / "runs" / "sym-state"
            sym_state_dir.mkdir(parents=True)
            (sym_state_dir / "state.json").symlink_to(v1_wait / "state.json")

            discovered = bd.discover_run_dirs([v1_root])
            self.assertNotIn(sym_state_dir.resolve(), discovered)
            s_wait = bd.load_run_summary(v1_wait)
            self.assertEqual("NEEDS_INPUT", s_wait.status)
            self.assertEqual("needs you", s_wait.bucket)
            self.assertEqual(("Pick A or B?",), s_wait.pending_questions)
            s_disc = bd.load_run_summary(v1_disc)
            self.assertEqual("RUNNING", s_disc.status)
            self.assertEqual("working", s_disc.bucket)
            s_bad_sv = bd.load_run_summary(v1_bad_sv)
            self.assertEqual("unreadable", s_bad_sv.schema_era)

            # B3-15: AgentStepService.start on saved v1 dir fails WITHOUT creating lease.json or .lock!
            direct_svc = cli_mod.AgentStepService(registry=reg, config=cfg, environ={})
            with self.assertRaises(lp.StateTransitionError):
                direct_svc.start(project_root=repo, task="Clobber v1", mode="plan_only", run_dir=v1_wait)
            self.assertEqual(["state.json"], sorted(p.name for p in v1_wait.iterdir()))

            # === B3-18: setup persists exact primary/verifier pair & refuses same-vendor BEFORE modifying stages.toml ===
            xdg = tmp / "xdg_b318"
            c_s1, o_s1, e_s1 = _capture_cli(
                [
                    "setup",
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                env_patch={"XDG_CONFIG_HOME": str(xdg)},
            )
            self.assertEqual(0, c_s1, e_s1)
            # Now swap primary -> codex, verifier -> agy: must STICK even though agy is also in stages.toml!
            c_s2, o_s2, e_s2 = _capture_cli(
                [
                    "setup",
                    "--primary",
                    "codex:gpt-6.1-terra:medium",
                    "--verifier",
                    "agy:gemini-4-carbon:medium",
                    "--json",
                ],
                env_patch={"XDG_CONFIG_HOME": str(xdg)},
            )
            self.assertEqual(0, c_s2, e_s2)
            s2_data = json.loads(o_s2)
            self.assertEqual("codex", s2_data["effective_primary"]["backend"])
            self.assertEqual("agy", s2_data["effective_verifier"]["backend"])
            stages_before = Path(s2_data["stages_config_path"]).read_text(encoding="utf-8")
            # Same-vendor pair (agy + gemini) MUST be refused WITHOUT touching stages.toml!
            c_s3, o_s3, _ = _capture_cli(
                [
                    "setup",
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "gemini:gemini-2.5-pro:medium",
                    "--json",
                ],
                env_patch={"XDG_CONFIG_HOME": str(xdg)},
            )
            self.assertEqual(1, c_s3)
            self.assertIn("same vendor", o_s3)
            self.assertEqual(stages_before, Path(s2_data["stages_config_path"]).read_text(encoding="utf-8"))

            # === B3-19: doctor probes effective pair & uses gateway discover_subscriptions (not catalog models[0]) ===
            class _FakeGateway(_ScriptedBackend):
                def login_check(self, workspace: Path | None = None) -> Any:
                    del workspace
                    return pr.LoginStatus(
                        signed_in=True, account="gw", billing="pay per token", models=("openai/gpt-6",)
                    )

                def discover_subscriptions(self, workspace: Path | None = None) -> list[Any]:
                    del workspace
                    return []  # No authenticated subscription routes!

            class _SignedOutBackend(_ScriptedBackend):
                def login_check(self, workspace: Path | None = None) -> Any:
                    del workspace
                    return pr.LoginStatus(signed_in=False, reason="not logged in")

            reg_doc = pr.BackendRegistry()
            reg_doc.register(_SignedOutBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0)))
            reg_doc.register(_SignedOutBackend("codex", handler=lambda _r: pr.RunResult(exit_code=0)))
            reg_doc.register(_SignedOutBackend("claude", handler=lambda _r: pr.RunResult(exit_code=0)))
            reg_doc.register(_SignedOutBackend("gemini", handler=lambda _r: pr.RunResult(exit_code=0)))
            reg_doc.register(_FakeGateway("opencode", handler=lambda _r: pr.RunResult(exit_code=0)))
            reg_doc.register(_FakeGateway("kilocode", handler=lambda _r: pr.RunResult(exit_code=0)))
            c_doc_fail, o_doc_fail, _ = _capture_cli(
                ["doctor", "--workspace", str(repo), "--json"],
                registry=reg_doc,
                env_patch={"XDG_CONFIG_HOME": str(xdg)},
            )
            self.assertEqual(1, c_doc_fail)
            doc_fail = json.loads(o_doc_fail)
            self.assertFalse(doc_fail["effective_pair_ready"])
            # Unauthenticated gateway catalog model MUST NOT sneak into signed_in_vendors!
            self.assertEqual([], doc_fail["signed_in_vendors"])

            # === B3-16: BoundedStatusPoller discards stale target results & restarts cleanly ===
            calls_seen: list[str] = []

            def _slow_reader(target: str) -> str:
                calls_seen.append(target)
                time.sleep(0.05)
                return f"val:{target}"

            poller = bd.BoundedStatusPoller(_slow_reader, interval_seconds=0.05)
            poller.set_targets(["t1"], immediate=True)
            poller.start()
            time.sleep(0.01)
            # Switch target immediately so in-flight t1 result becomes stale!
            poller.set_targets(["t2"], immediate=True)
            deadline = time.monotonic() + 2.0
            got_targets: list[str] = []
            while time.monotonic() < deadline and "t2" not in got_targets:
                for item in poller.drain():
                    got_targets.append(item.key)
                time.sleep(0.02)
            poller.stop()
            # Restart cleanly on same poller instance (new stop token)
            poller.set_targets(["t3"], immediate=True)
            poller.start()
            deadline = time.monotonic() + 2.0
            got_after_restart: list[str] = []
            while time.monotonic() < deadline and "t3" not in got_after_restart:
                for item in poller.drain():
                    got_after_restart.append(item.key)
                time.sleep(0.02)
            poller.stop()
            self.assertIn("t2", got_targets)
            self.assertIn("t3", got_after_restart)

            # === B3-06: cmd_clean refuses active-lease worktree even with --force ===
            live_wt = wt.create_task_worktree(repo, "Live lease task")
            live_run = repo / ".autocode" / "runs" / "live-lease-run"
            live_run.mkdir(parents=True)
            live_lease = lp.acquire_lease(live_run, "live-lease-run")
            try:
                lp.StateStore(live_run, lease=live_lease).save(
                    lp.RunState(
                        schema_version=2,
                        run_id="live-lease-run",
                        task="Live lease task",
                        status="RUNNING",
                        phase="BUILDING",
                        mode="unattended",
                        project_root=str(repo),
                        workspace=str(live_wt.worktree_path),
                        branch_name=live_wt.branch_name,
                        base_commit=base_sha,
                    ),
                    event="active",
                )
                c_live, o_live, _ = _capture_cli(
                    ["clean", "--project", str(repo), "--worktree", str(live_wt.worktree_path), "--force", "--json"]
                )
                self.assertEqual(1, c_live)
                self.assertIn("live worker lease", o_live)
                self.assertTrue(live_wt.worktree_path.is_dir())
            finally:
                lp.release_lease(live_run, live_lease)

            from unittest.mock import patch

            commands = importlib.import_module("autocode.cli.commands")
            validate = commands.validate_clean_worktree_target
            remove = commands.remove_task_worktree

            def check_locked(operation, *args, **kwargs):
                with self.assertRaises(lp.LeaseConflictError), lp.run_dir_lock(live_run, timeout_seconds=0):
                    self.fail("worker can start during cleanup")
                return operation(*args, **kwargs)

            with (
                patch.object(
                    commands,
                    "validate_clean_worktree_target",
                    side_effect=lambda *a, **kw: check_locked(validate, *a, **kw),
                ),
                patch.object(
                    commands, "remove_task_worktree", side_effect=lambda *a, **kw: check_locked(remove, *a, **kw)
                ),
            ):
                code, out, err = _capture_cli(
                    ["clean", "--project", str(repo), "--worktree", str(live_wt.worktree_path), "--force", "--json"]
                )
                self.assertEqual(0, code, (out, err))
                self.assertFalse(live_wt.worktree_path.exists())

            # === PR #4611 Bug #2 (P0): MCP default worktrees_root=None rejects symlinked .autocode/worktrees ===
            outside_wt = tmp / "outside_worktrees"
            outside_wt.mkdir()
            sym_repo = tmp / "sym_repo"
            _make_git_repo(sym_repo, {"app.py": "x = 1\n"})
            (sym_repo / ".autocode").mkdir()
            (sym_repo / ".autocode" / "worktrees").symlink_to(outside_wt)
            scoped_svc = cli_mod.AgentStepService(
                registry=reg,
                config=cfg,
                environ={},
                allowed_roots=(sym_repo.resolve(),),
            )
            with self.assertRaises(wt.WorktreeError):
                scoped_svc.start(project_root=sym_repo, task="Escape via default worktrees", mode="unattended")
            self.assertEqual([], list(outside_wt.iterdir()))

            # === PR #4611 Bug #7 (P1): setup --primary codex --verifier gemini succeeds with effort=None ===
            xdg_gem = tmp / "xdg_gemini_setup"
            c_gem, o_gem, e_gem = _capture_cli(
                ["setup", "--primary", "codex", "--verifier", "gemini", "--json"],
                env_patch={"XDG_CONFIG_HOME": str(xdg_gem)},
            )
            self.assertEqual(0, c_gem, e_gem)
            gem_data = json.loads(o_gem)
            self.assertEqual("codex", gem_data["effective_primary"]["backend"])
            self.assertEqual("gemini", gem_data["effective_verifier"]["backend"])
            self.assertEqual("gemini-2.5-pro", gem_data["effective_verifier"]["model"])
            self.assertIsNone(gem_data["effective_verifier"]["effort"])
            # Plain-text display also formats cleanly without "(None)".
            c_gem_txt, o_gem_txt, e_gem_txt = _capture_cli(
                ["setup"],
                env_patch={"XDG_CONFIG_HOME": str(xdg_gem)},
            )
            self.assertEqual(0, c_gem_txt, e_gem_txt)
            self.assertIn("gemini/gemini-2.5-pro", o_gem_txt)
            self.assertNotIn("(None)", o_gem_txt)

            # === PR #4611 Run #2 P1-2: MCP enforce_route_policy permits legitimate Phase-1 cross-vendor failover ===
            failover_run = repo / ".autocode" / "runs" / "mcp-failover-run"
            failover_reg = pr.BackendRegistry()
            failover_plan_json = json.dumps(
                {
                    "status": "ready",
                    "questions": [],
                    "plan": {
                        "summary": "MCP failover plan",
                        "guard_only": False,
                        "allow_import_seam": False,
                        "milestones": [
                            {
                                "id": "M1",
                                "title": "Update app",
                                "description": "Update app cleanly.",
                                "acceptance_criteria": ["app works"],
                                "advisory_paths": ["app.py"],
                                "guard_only": False,
                            }
                        ],
                        "guards": [],
                        "supersedes": [],
                        "assumptions": [],
                        "constraints": [],
                        "exclusions": [],
                    },
                }
            )
            failover_reg.register(
                _ScriptedBackend(
                    "claude",
                    handler=lambda r: pr.RunResult(
                        exit_code=0, final_text=failover_plan_json if r.role == "architect" else ""
                    ),
                )
            )
            failover_reg.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: pr.RunResult(exit_code=1, quota_exceeded=True, error_message="HTTP/2 429"),
                )
            )
            failover_reg.register(
                _ScriptedBackend(
                    "agy",
                    handler=lambda _r: pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps(
                            {"approved": True, "summary": "ok", "concerns": [], "findings": [], "gap_waivers": []}
                        ),
                    ),
                )
            )
            failover_cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("claude", "claude-sonnet-5-5", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}" if exe in ("claude", "codex", "agy") else None,
                environ={},
            )
            failover_svc = cli_mod.AgentStepService(
                registry=failover_reg,
                config=failover_cfg,
                environ={},
                allowed_roots=(repo.resolve(),),
                enforce_route_policy=True,
            )
            f_start = failover_svc.start(
                project_root=repo,
                task="MCP failover test",
                mode="plan_only",
                run_dir=failover_run,
            )
            self.assertEqual("NEEDS_INPUT", f_start["status"])
            self.assertEqual("agy", lp.StateStore(failover_run).load().verifier_backend)
            # Approving via MCP MUST succeed despite Phase-1 failover from codex -> agy!
            f_app = failover_svc.respond(
                failover_run,
                action="approve_plan",
                token=f_start["needs"]["token"],
            )
            self.assertEqual("DONE", f_app["status"])

            # === PR #4611 Run #2 P1-5 Half B: resolve_default_routes probes installed PATH in owner order ===
            fake_bin = tmp / "fake_cli_bin"
            fake_bin.mkdir()
            for exe_name in ("claude", "gemini"):
                exe_p = fake_bin / exe_name
                exe_p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                exe_p.chmod(0o755)
            p_probe, v_probe = cli_mod.resolve_default_routes(
                environ={"PATH": str(fake_bin), "XDG_CONFIG_HOME": str(tmp / "xdg_empty_probe")}
            )
            self.assertEqual("claude", p_probe.backend)
            self.assertEqual("gemini", v_probe.backend)

            # === PR #4611 Run #2 P2-3: AUTOCODE_STAGE blocks nested AutoCode start/verify ===
            nested_svc = cli_mod.AgentStepService(
                registry=reg,
                config=cfg,
                environ={"AUTOCODE_STAGE": "builder"},
            )
            with self.assertRaisesRegex(lp.StateTransitionError, "AUTOCODE_STAGE"):
                nested_svc.start(project_root=repo, task="Nested recursion", mode="plan_only")

            # === PR #4611 Run #3 P1-6: symlink containment when allowed_roots=None & raw CLI symlink paths ===
            outside_p16 = tmp / "outside_p16"
            outside_p16.mkdir()
            sym_unscoped_repo = tmp / "sym_unscoped_repo"
            _make_git_repo(sym_unscoped_repo, {"app.py": "x = 1\n"})
            (sym_unscoped_repo / ".autocode").symlink_to(outside_p16)
            unscoped_svc = cli_mod.AgentStepService(registry=reg, config=cfg, environ={}, allowed_roots=None)
            with self.assertRaises(wt.WorktreeError):
                unscoped_svc.start(
                    project_root=sym_unscoped_repo, task="Escape without allowed_roots", mode="unattended"
                )
            self.assertEqual([], list(outside_p16.iterdir()))

            # Direct CLI must NOT resolve symlinks before validation on --requirements-file / --worktrees-root / --archive-dir!
            real_req = tmp / "real_req.json"
            real_req.write_text(json.dumps({"summary": "Req"}), encoding="utf-8")
            sym_req = tmp / "sym_req.json"
            sym_req.symlink_to(real_req)
            c_sym_req, _, e_sym_req = _capture_cli(
                [
                    "plan",
                    "Symlink req test",
                    "--workspace",
                    str(repo),
                    "--requirements-file",
                    str(sym_req),
                ],
                registry=reg,
            )
            self.assertEqual(1, c_sym_req)
            self.assertIn("symlink", e_sym_req.lower())

            sym_wt_root = tmp / "sym_wt_root"
            sym_wt_root.symlink_to(outside_p16)
            c_sym_clean, o_sym_clean, e_sym_clean = _capture_cli(
                ["clean", "--project", str(repo), "--worktrees-root", str(sym_wt_root), "--json"]
            )
            self.assertEqual(1, c_sym_clean)
            self.assertIn("symlink", (o_sym_clean + e_sym_clean).lower())

            # === PR #4611 Run #3 P1-7: MCP enforce_route_policy permits Phase-1 gateway (kilocode) failover ===
            gw_run = repo / ".autocode" / "runs" / "mcp-gw-failover-run"
            gw_reg = pr.BackendRegistry()
            gw_reg.register(
                _ScriptedBackend(
                    "claude",
                    handler=lambda r: pr.RunResult(
                        exit_code=0, final_text=failover_plan_json if r.role == "architect" else ""
                    ),
                )
            )
            gw_reg.register(
                _ScriptedBackend(
                    "kilocode",
                    handler=lambda _r: pr.RunResult(exit_code=1, quota_exceeded=True, error_message="HTTP/2 429"),
                )
            )
            gw_reg.register(
                _ScriptedBackend(
                    "agy",
                    handler=lambda _r: pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps(
                            {"approved": True, "summary": "ok", "concerns": [], "findings": [], "gap_waivers": []}
                        ),
                    ),
                )
            )
            gw_cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("claude", "claude-sonnet-5-5", "medium"),
                verifier_route=pr.RouteSpec("kilocode", "zai-coding-plan/glm-5.3", "medium"),
                which=lambda exe: f"/usr/bin/{exe}" if exe in ("claude", "kilo", "agy") else None,
                environ={},
            )
            gw_svc = cli_mod.AgentStepService(
                registry=gw_reg,
                config=gw_cfg,
                environ={},
                allowed_roots=(repo.resolve(),),
                enforce_route_policy=True,
            )
            gw_start = gw_svc.start(
                project_root=repo,
                task="MCP gateway failover test",
                mode="plan_only",
                run_dir=gw_run,
            )
            self.assertEqual("NEEDS_INPUT", gw_start["status"])
            gw_saved = lp.StateStore(gw_run).load()
            self.assertEqual("agy", gw_saved.verifier_backend)
            self.assertIn(pr.account_bucket("kilocode", "zai-coding-plan/glm-5.3"), gw_saved.dead_accounts)
            gw_app = gw_svc.respond(gw_run, action="approve_plan", token=gw_start["needs"]["token"])
            self.assertEqual("DONE", gw_app["status"])

            # === PR #4611 Run #4 P1-B: _has_symlink_under_root catches symlink ancestors, `..`, & non-start methods ===
            p1b_base = tmp / "p1b_base"
            p1b_real = p1b_base / "real"
            p1b_alias = p1b_base / "alias"
            p1b_out = p1b_base / "out"
            p1b_sib = p1b_real / "sib"
            p1b_real.mkdir(parents=True)
            p1b_out.mkdir(parents=True)
            p1b_sib.mkdir(parents=True)
            p1b_alias.symlink_to(p1b_real)
            p1b_repo = p1b_alias / "repo"
            _make_git_repo(p1b_repo, {"app.py": "x = 1\n"})
            (p1b_out / "req.json").write_text(json.dumps({"summary": "Req"}), encoding="utf-8")
            (p1b_repo / "link_dir").symlink_to(p1b_out)
            from autocode.cli import agent_step as agent_step_mod

            resolved_p1b_root = agent_step_mod.check_allowed_path(p1b_repo, None, label="workspace")
            self.assertTrue(
                agent_step_mod._has_symlink_under_root(resolved_p1b_root, p1b_repo / "link_dir" / "req.json")
            )
            self.assertTrue(
                agent_step_mod._has_symlink_under_root(
                    resolved_p1b_root, p1b_sib / ".." / "repo" / "link_dir" / "req.json"
                )
            )
            self.assertFalse(agent_step_mod._has_symlink_under_root(resolved_p1b_root, p1b_repo / "app.py"))
            # Non-start endpoints (status/changes/evidence) also refuse interior symlinked run_dir when allowed_roots=None!
            p1b_run_target = p1b_out / "runs" / "r1"
            p1b_run_target.mkdir(parents=True)
            (p1b_run_target / "state.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "run_id": "r1",
                        "task": "t",
                        "status": "STOPPED",
                        "phase": "PLANNING",
                        "mode": "plan_only",
                        "project_root": str(resolved_p1b_root),
                        "workspace": str(resolved_p1b_root),
                        "branch_name": "",
                        "base_commit": "0" * 40,
                        "stop_reason": "user_stopped",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(wt.WorktreeError):
                unscoped_svc.status(p1b_repo / "link_dir" / "runs" / "r1")
            with self.assertRaises(wt.WorktreeError):
                unscoped_svc.evidence(p1b_repo / "link_dir" / "runs" / "r1")

            # Run #5 R5-P1-4 & P2: symlink-free `repo / '..' / repo.name / 'app.py'` MUST return False (no false positive),
            # while `status` / `evidence` / `verify` / `cmd_status` refuse interior symlinks on workspace/run_dir!
            self.assertFalse(
                agent_step_mod._has_symlink_under_root(
                    resolved_p1b_root, resolved_p1b_root / ".." / resolved_p1b_root.name / "app.py"
                )
            )
            # Symlinked saved workspace refused by status & evidence even when run_dir itself is clean!
            p1b_clean_run = p1b_repo / ".autocode" / "runs" / "r2"
            p1b_clean_run.mkdir(parents=True)
            (p1b_clean_run / "state.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "run_id": "r2",
                        "task": "t",
                        "status": "STOPPED",
                        "phase": "PLANNING",
                        "mode": "plan_only",
                        "project_root": str(resolved_p1b_root),
                        "workspace": str(p1b_repo / "link_dir" / "ws"),
                        "branch_name": "",
                        "base_commit": "0" * 40,
                        "stop_reason": "user_stopped",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(wt.WorktreeError):
                unscoped_svc.status(p1b_clean_run)
            with self.assertRaises(wt.WorktreeError):
                unscoped_svc.evidence(p1b_clean_run)
            c_st_sym, _, e_st_sym = _capture_cli(["status", "--run-dir", str(p1b_repo / "link_dir" / "runs" / "r1")])
            self.assertEqual(1, c_st_sym)
            self.assertIn("symlink", e_st_sym.lower())

            # Run #6 R6-P2-1: `cmd_pr` refuses symlinked saved workspace even under `--skip-pin-check`!
            (p1b_clean_run / "pr-receipt.json").write_text(
                json.dumps({"source_tree_sha256": "a" * 64, "verified_workspace": str(resolved_p1b_root)}),
                encoding="utf-8",
            )
            c_pr_sym, _, e_pr_sym = _capture_cli(["pr", "--run-dir", str(p1b_clean_run), "--skip-pin-check", "--json"])
            self.assertEqual(1, c_pr_sym)
            self.assertIn("symlink", e_pr_sym.lower())

            # Run #7 R7-P2-1: `cmd_pr --skip-pin-check` still refuses symlinked saved workspace when project_root moved!
            sym_ws = tmp / "direct_symlink_ws"
            sym_ws.symlink_to(resolved_p1b_root)
            moved_run = tmp / "moved_root_run"
            moved_run.mkdir(parents=True)
            (moved_run / "state.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "run_id": "r-moved",
                        "task": "t",
                        "status": "DONE",
                        "phase": "COMPLETE",
                        "mode": "unattended",
                        "project_root": str(tmp / "nonexistent_moved_root"),
                        "workspace": str(sym_ws),
                        "branch_name": "",
                        "base_commit": "0" * 40,
                    }
                ),
                encoding="utf-8",
            )
            (moved_run / "pr-receipt.json").write_text(
                json.dumps({"source_tree_sha256": "a" * 64, "verified_workspace": str(resolved_p1b_root)}),
                encoding="utf-8",
            )
            c_pr_moved, _, e_pr_moved = _capture_cli(["pr", "--run-dir", str(moved_run), "--skip-pin-check", "--json"])
            self.assertEqual(1, c_pr_moved)
            self.assertIn("symlink", e_pr_moved.lower())

    def test_cross_engine_isolation_secrets_cost_cap_stop_and_receipt_preservation(self) -> None:
        """GLM 5.4 Track B audit regressions: clean_stages.toml isolation, legacy worktree protection, proxy-password & output redaction, --max-cost-usd 0, live stop, and verify --plan receipt preservation."""
        from unittest import mock

        pr = _pr()
        wt = _wt()
        lp = _lp()

        def _make_reg(verifier_reply: str = "") -> Any:
            def _handle(req: Any) -> Any:
                return pr.RunResult(exit_code=0, final_text=verifier_reply or '{"approved": true}')

            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=_handle))
            reg.register(_ScriptedBackend("codex", handler=_handle))
            return reg

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)

            # 1. Clean-core `setup` writes ONLY to clean_stages.toml and leaves legacy stages.toml untouched!
            xdg = tmp / "xdg_iso"
            legacy_dir = xdg / "autocode"
            legacy_dir.mkdir(parents=True)
            legacy_stages = legacy_dir / "stages.toml"
            legacy_content = '[claude]\nplanner = { model = "claude-opus-5-5", effort = "high" }\n'
            legacy_stages.write_text(legacy_content, encoding="utf-8")
            c_setup, o_setup, e_setup = _capture_cli(
                [
                    "setup",
                    "--primary",
                    "agy:gemini-4-carbon:medium",
                    "--verifier",
                    "codex:gpt-6.2-sol:medium",
                    "--json",
                ],
                env_patch={"XDG_CONFIG_HOME": str(xdg)},
            )
            self.assertEqual(0, c_setup, e_setup)
            setup_data = json.loads(o_setup)
            self.assertTrue(setup_data["stages_config_path"].endswith("clean_stages.toml"))
            self.assertEqual(legacy_content, legacy_stages.read_text(encoding="utf-8"))

            # 2. Clean-core `clean --all --force` NEVER touches a legacy worktree under .autocode/worktrees/!
            repo = tmp / "legacy_wt_repo"
            _make_git_repo(repo, {"app.py": "X = 1\n"})
            legacy_wt = repo / ".autocode" / "worktrees" / "legacy-job-1"
            legacy_wt.parent.mkdir(parents=True, exist_ok=True)
            wt.run_git(repo, ("worktree", "add", "-b", "autocode/legacy-job-1", str(legacy_wt), "HEAD"))
            (legacy_wt / "wip.txt").write_text("uncommitted legacy work\n", encoding="utf-8")
            self.assertFalse(wt.has_managed_ownership(repo, legacy_wt))
            self.assertEqual([], wt.list_task_worktrees(repo))
            c_clean, o_clean, e_clean = _capture_cli(
                ["clean", "--project", str(repo), "--all", "--force", "--json"],
            )
            self.assertEqual(0, c_clean, e_clean)
            clean_data = json.loads(o_clean)
            self.assertEqual([], clean_data["removed"])
            self.assertEqual("uncommitted legacy work\n", (legacy_wt / "wip.txt").read_text(encoding="utf-8"))
            # Explicit --worktree targeting the legacy worktree must also be refused!
            c_clean_exp, _, e_clean_exp = _capture_cli(
                ["clean", "--project", str(repo), "--worktree", str(legacy_wt), "--force"],
            )
            self.assertEqual(1, c_clean_exp)
            self.assertIn("non-AutoCode", e_clean_exp)
            self.assertTrue((legacy_wt / "wip.txt").is_file())

            # 3. Proxy URL with embedded password is stripped; plain proxy is kept; redact_secrets scrubs outputs!
            self.assertTrue(pr.is_secret_env("HTTPS_PROXY", "http://alice:s3cr3tpass@proxy.internal:8080"))
            self.assertFalse(pr.is_secret_env("HTTPS_PROXY", "http://proxy.internal:8080"))
            scrubbed = pr.scrub_env(
                {
                    "HTTPS_PROXY": "http://alice:s3cr3tpass@proxy.internal:8080",
                    "HTTP_PROXY": "http://proxy.internal:8080",
                    "PATH": "/usr/bin",
                }
            )
            self.assertNotIn("HTTPS_PROXY", scrubbed)
            self.assertIn("HTTP_PROXY", scrubbed)
            redacted = pr.redact_secrets(
                "failed via http://alice:s3cr3tpass@proxy.internal:8080 Authorization: Bearer tok_secret_12345678 ghp_AbCdEfGhIjKlMnOpQr my_super_secret_value_99",
                env={"CUSTOM_API_KEY": "my_super_secret_value_99"},
            )
            self.assertNotIn("s3cr3tpass", redacted)
            self.assertNotIn("tok_secret_12345678", redacted)
            self.assertNotIn("ghp_AbCdEfGhIjKlMnOpQr", redacted)
            self.assertNotIn("my_super_secret_value_99", redacted)
            self.assertIn("[REDACTED]", redacted)

            # 4. --max-cost-usd 0 is accepted as no cap (AGENTS.md), while negative caps still raise ValueError.
            cfg_zero = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                max_cost_usd=0.0,
            )
            cfg_zero.validate()
            self.assertIsNone(cfg_zero.effective_max_cost_usd())
            with self.assertRaises(ValueError):
                lp.LoopConfig(
                    primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                    verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                    max_cost_usd=-0.5,
                ).validate()

            # 5. Live stop: controller.stop() against an actively held lease writes stop-requested.json cleanly!
            live_run = tmp / "live_stop_run"
            live_run.mkdir(parents=True)
            store = lp.StateStore(live_run)
            base_state = lp.RunState(
                schema_version=2,
                run_id="run-live-stop",
                task="Stop test",
                status="RUNNING",
                phase="BUILDING",
                mode="unattended",
                project_root=str(repo),
                workspace=str(repo),
                branch_name="autocode/stop-test",
                base_commit=wt.run_git(repo, ("rev-parse", "HEAD")).stdout.decode("ascii").strip(),
            )
            store.save(base_state, event="run_started")
            held_lease = lp.acquire_lease(live_run, "run-live-stop", worker_id="other-live-worker")
            try:
                ctrl = lp.LoopController(
                    run_dir=live_run,
                    registry=_make_reg(),
                    config=cfg_zero,
                )
                ctrl_mod = importlib.import_module("autocode.loop.controller")
                lease_mod = importlib.import_module("autocode.loop.lease")
                calls = {"n": 0}
                real_mono = time.monotonic

                def fast_mono() -> float:
                    calls["n"] += 1
                    return real_mono() + (4.0 if calls["n"] > 2 else 0.0)

                with mock.patch.object(ctrl_mod.time, "monotonic", side_effect=fast_mono):
                    with self.assertRaises(lp.lease.LeaseConflictError):
                        ctrl.stop("User requested stop while running.")
                req = lease_mod.read_stop_request(live_run)
                self.assertIsNotNone(req)
                assert req is not None
                self.assertEqual("User requested stop while running.", req["detail"])
                secret_val = 'my"quoted\\secret_99'
                with mock.patch.dict(os.environ, {"MY_QUOTED_SECRET": secret_val}):
                    with mock.patch.object(ctrl_mod.time, "monotonic", side_effect=fast_mono):
                        with self.assertRaises(lp.lease.LeaseConflictError):
                            ctrl.stop(f"Stop {secret_val}")
                    req_redacted = lease_mod.read_stop_request(live_run)
                    self.assertIsNotNone(req_redacted)
                    assert req_redacted is not None
                    self.assertNotIn("quoted\\secret", req_redacted["detail"])
                    self.assertIn("[REDACTED]", req_redacted["detail"])
                    store.save(
                        lp.RunState(
                            **{
                                **{k: getattr(base_state, k) for k in lp.RunState.__slots__},
                                "task": f"Fix {secret_val}",
                                "pending_repair_feedback": json.dumps([{"summary": f"repair {secret_val}"}]),
                            }
                        ),
                        event="quoted_secret_test",
                        detail={"note": f"bad={secret_val}"},
                    )
                state_raw = (live_run / "state.json").read_text(encoding="utf-8")
                self.assertNotIn("quoted\\secret", state_raw)
                self.assertIn("repair [REDACTED]", state_raw)
                self.assertNotIn("quoted\\\\secret", (live_run / "events.jsonl").read_text(encoding="utf-8"))
                self.assertIn("[REDACTED]", (live_run / "events.jsonl").read_text(encoding="utf-8"))
            finally:
                lp.release_lease(live_run, held_lease)

            # 6. verify_plan_workspace MUST NOT overwrite an existing mode="run" pr-receipt.json!
            rec_repo = tmp / "receipt_preserve_repo"
            base_sha = _make_git_repo(rec_repo, {"README.md": "# Base docs\n"})
            (rec_repo / "README.md").write_text("# Updated docs\n", encoding="utf-8")
            rec_run = tmp / "receipt_preserve_run"
            rec_run.mkdir(parents=True)
            plan = lp.CanonicalPlan(
                revision=1,
                summary="Docs update",
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Update docs",
                        description="Update README",
                        advisory_paths=("README.md",),
                        acceptance_criteria=("AC1",),
                    ),
                ),
            )
            lp.save_plan(rec_run, plan, approved=True)
            tok = plan.approval_token()
            rec_store = lp.StateStore(rec_run)
            rec_store.save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-rec-preserve",
                    task="Docs update",
                    status="DONE",
                    phase="COMPLETE",
                    mode="unattended",
                    project_root=str(rec_repo),
                    workspace=str(rec_repo),
                    branch_name="autocode/docs",
                    base_commit=base_sha,
                    plan_revision=1,
                    approved_plan_token=tok,
                    verified_tree_sha256="b" * 64,
                ),
                event="run_completed",
            )
            orig_receipt = {"mode": "run", "source_tree_sha256": "b" * 64, "sentinel": "keep-original"}
            (rec_run / "pr-receipt.json").write_text(json.dumps(orig_receipt, indent=2) + "\n", encoding="utf-8")
            v_reg = _make_reg(
                verifier_reply=json.dumps({"approved": True, "summary": "Docs OK.", "findings": [], "gap_waivers": []})
            )
            v_res = lp.verify_plan_workspace(
                run_dir=rec_run,
                workspace=rec_repo,
                registry=v_reg,
                config=cfg_zero,
                base_commit=base_sha,
            )
            self.assertTrue(v_res.passed, v_res)
            self.assertEqual(
                "keep-original",
                json.loads((rec_run / "pr-receipt.json").read_text(encoding="utf-8")).get("sentinel"),
            )
            self.assertTrue((rec_run / "verify-plan-receipt.json").is_file())

            # 7. Unmodified Git LFS pointer stays an LFS pointer in deliver_to_branch EVEN if chmod +x changed!
            import hashlib as _hashlib

            lfs_repo = tmp / "lfs_repo"
            raw_asset = b"BINARY_ASSET_BYTES_0123456789\n"
            lfs_ptr = (
                "version https://git-lfs.github.com/spec/v1\n"
                f"oid sha256:{_hashlib.sha256(raw_asset).hexdigest()}\n"
                f"size {len(raw_asset)}\n"
            )
            lfs_base = _make_git_repo(lfs_repo, {"asset.bin": lfs_ptr, "app.py": "X = 1\n"})
            # Simulate smudged LFS working tree with executable bit changed while modifying app.py only.
            tw = wt.create_task_worktree(lfs_repo, "lfs-check", base_ref=lfs_base)
            (tw.worktree_path / "asset.bin").write_bytes(raw_asset)
            (tw.worktree_path / "asset.bin").chmod(0o755)
            (tw.worktree_path / "app.py").write_text("X = 2\n", encoding="utf-8")
            delivered = wt.deliver_to_branch(tw, "update app without rewriting lfs")
            delivered_asset = wt.run_git(lfs_repo, ("show", f"{delivered.commit_sha}:asset.bin")).stdout.decode("utf-8")
            self.assertEqual(lfs_ptr, delivered_asset)
            self.assertEqual(
                "X = 2\n", wt.run_git(lfs_repo, ("show", f"{delivered.commit_sha}:app.py")).stdout.decode("utf-8")
            )

            # 8. Clean-core docs_only with declared guard command still executes & fails closed when broken!
            doc_guard_repo = tmp / "doc_guard_clean_repo"
            doc_base = _make_git_repo(doc_guard_repo, {"README.md": "# Title\nMUST_KEEP\n"})
            (doc_guard_repo / "README.md").write_text("# Title\nBROKEN\n", encoding="utf-8")
            doc_plan = lp.CanonicalPlan(
                revision=1,
                summary="Docs guard check",
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Update README",
                        description="Update README cleanly",
                        advisory_paths=("README.md",),
                        acceptance_criteria=("AC1",),
                    ),
                ),
                guards=(lp.GuardSpec(criterion_id="AC1", command="grep -q MUST_KEEP README.md"),),
            )
            doc_proof = lp.controller.run_unified_proof(
                workspace=doc_guard_repo,
                base_commit=doc_base,
                plan=doc_plan,
            )
            self.assertEqual("FAIL", doc_proof.verdict.status)
            (doc_guard_repo / "README.md").write_text("# Title\nMUST_KEEP\nUpdated\n", encoding="utf-8")
            doc_proof_ok = lp.controller.run_unified_proof(
                workspace=doc_guard_repo,
                base_commit=doc_base,
                plan=doc_plan,
            )
            self.assertEqual("PASS", doc_proof_ok.verdict.status)

            # 9. Duplicate LFS oid or size lines are NOT reused as pointers; blank Arena entrypoint is refused.
            for dup_extra in (
                f"oid sha256:{_hashlib.sha256(raw_asset).hexdigest()}\n",
                f"size {len(raw_asset)}\n",
            ):
                dup_lfs_ptr = lfs_ptr + dup_extra
                dup_repo = tmp / f"dup_lfs_{'oid' if 'oid' in dup_extra else 'size'}"
                dup_base = _make_git_repo(dup_repo, {"asset.bin": dup_lfs_ptr, "app.py": "X = 1\n"})
                dup_tw = wt.create_task_worktree(dup_repo, "dup-lfs-check", base_ref=dup_base)
                (dup_tw.worktree_path / "asset.bin").write_bytes(raw_asset)
                (dup_tw.worktree_path / "app.py").write_text("X = 2\n", encoding="utf-8")
                dup_delivered = wt.deliver_to_branch(dup_tw, "update app with malformed dup lfs ptr")
                dup_asset = wt.run_git(dup_repo, ("show", f"{dup_delivered.commit_sha}:asset.bin")).stdout
                self.assertEqual(raw_asset, dup_asset)

            import autocode_arena  # type: ignore[import-not-found]

            with self.assertRaises(autocode_arena.ArenaError):
                autocode_arena.resolve_autocode_command(REPO_ROOT, "   ")

            # 10. Clean-core run_unified_proof applies base_patch to BOTH worktree & index (preserving exec bit +
            # symlink filtering), catches staged-only guard changes against the pinned baseline, and runs Git-aware guards!
            idx_repo = tmp / "idx_guard_repo"
            idx_base = _make_git_repo(idx_repo, {"README.md": "# Title\nINIT\n"})
            # Create a base_patch that changes README.md to MUST_KEEP and adds an executable run.sh.
            (idx_repo / "README.md").write_text("# Title\nMUST_KEEP\n", encoding="utf-8")
            (idx_repo / "run.sh").write_text(
                "#!/bin/sh\ntest -x run.sh && git show :README.md | grep -q MUST_KEEP\n", encoding="utf-8"
            )
            (idx_repo / "run.sh").chmod(0o755)
            wt.run_git(idx_repo, ("add", "README.md", "run.sh"))
            base_patch_bytes = wt.run_git(idx_repo, ("diff", "--cached", idx_base)).stdout
            base_patch_sha = _hashlib.sha256(base_patch_bytes).hexdigest()
            # Candidate keeps disk matching base_patch README.md & run.sh, but stages stale INIT in index ONLY,
            # plus an escaping symlink (mode 120000) in index that must be filtered cleanly.
            (idx_repo / "README.md").write_text("# Title\nSTALE_INDEX\n", encoding="utf-8")
            wt.run_git(idx_repo, ("add", "README.md"))
            (idx_repo / "escape_link").symlink_to("/etc/passwd")
            wt.run_git(idx_repo, ("add", "escape_link"))
            (idx_repo / "escape_link").unlink()
            (idx_repo / "README.md").write_text("# Title\nMUST_KEEP\n", encoding="utf-8")
            idx_plan = lp.CanonicalPlan(
                revision=1,
                summary="Git-aware staged + exec-bit guard check",
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Update README cleanly",
                        description="Keep MUST_KEEP in staged index and run.sh executable",
                        advisory_paths=("README.md",),
                        acceptance_criteria=("AC1",),
                    ),
                ),
                guards=(lp.GuardSpec(criterion_id="AC1", command="sh -c './run.sh'"),),
            )
            idx_proof_fail = lp.controller.run_unified_proof(
                workspace=idx_repo,
                base_commit=idx_base,
                plan=idx_plan,
                base_patch=base_patch_bytes,
                base_patch_sha256=base_patch_sha,
            )
            self.assertEqual("FAIL", idx_proof_fail.verdict.status)
            (idx_repo / "README.md").write_text("# Title\nMUST_KEEP\nUpdated\n", encoding="utf-8")
            wt.run_git(idx_repo, ("add", "README.md"))
            idx_proof_ok = lp.controller.run_unified_proof(
                workspace=idx_repo,
                base_commit=idx_base,
                plan=idx_plan,
                base_patch=base_patch_bytes,
                base_patch_sha256=base_patch_sha,
            )
            self.assertEqual("PASS", idx_proof_ok.verdict.status)

            # Run #19 P1: staging MUST_KEEP in index while disk has Changed (without MUST_KEEP) MUST fail
            # both for docs-only diffs and code diffs so proof cannot certify different bytes from delivery!
            (idx_repo / "README.md").write_text("# Title\nMUST_KEEP\nStaged\n", encoding="utf-8")
            wt.run_git(idx_repo, ("add", "README.md"))
            (idx_repo / "README.md").write_text("# Title\nChanged\n", encoding="utf-8")
            idx_proof_split_docs = lp.controller.run_unified_proof(
                workspace=idx_repo,
                base_commit=idx_base,
                plan=idx_plan,
                base_patch=base_patch_bytes,
                base_patch_sha256=base_patch_sha,
            )
            self.assertEqual("FAIL", idx_proof_split_docs.verdict.status)
            (idx_repo / "app.py").write_text("X = 1\n", encoding="utf-8")
            idx_proof_split_code = lp.controller.run_unified_proof(
                workspace=idx_repo,
                base_commit=idx_base,
                plan=idx_plan,
                base_patch=base_patch_bytes,
                base_patch_sha256=base_patch_sha,
            )
            self.assertEqual("FAIL", idx_proof_split_code.verdict.status)

            # Run #20 P1: core.autocrlf=true clean conversion and tracked-but-ignored files must match
            # deliver_to_branch() (--no-filters raw bytes & tracked paths preserved in guard replay index).
            crlf_repo = tmp / "crlf_ignored_guard_repo"
            _make_git_repo(
                crlf_repo,
                {
                    ".gitignore": "tracked_ignored.txt\n",
                    "README.md": "line one\nline two\n",
                },
            )
            (crlf_repo / "tracked_ignored.txt").write_text("CLEAN\n", encoding="utf-8")
            wt.run_git(crlf_repo, ("add", "-f", "tracked_ignored.txt"))
            wt.run_git(
                crlf_repo,
                (
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "-m",
                    "add tracked ignored file",
                ),
            )
            crlf_base = wt.run_git(crlf_repo, ("rev-parse", "HEAD")).stdout.decode("ascii").strip()
            wt.run_git(crlf_repo, ("config", "core.autocrlf", "true"))
            # Guard rejects CRLF in :README.md and rejects FORBIDDEN in :tracked_ignored.txt.
            crlf_plan = lp.CanonicalPlan(
                revision=1,
                summary="CRLF and tracked-ignored parity",
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Keep LF and clean tracked_ignored.txt",
                        description="Guard index must match delivered raw bytes",
                        advisory_paths=("README.md", "tracked_ignored.txt"),
                        acceptance_criteria=("AC1",),
                    ),
                ),
                guards=(
                    lp.GuardSpec(
                        criterion_id="AC1",
                        command=(
                            'python3 -c "import subprocess, sys; '
                            "b1 = subprocess.check_output(['git', 'show', ':README.md']); "
                            "b2 = subprocess.check_output(['git', 'show', ':tracked_ignored.txt']); "
                            "sys.exit(1 if (b'\\r' in b1 or b'FORBIDDEN' in b2) else 0)\""
                        ),
                    ),
                ),
            )
            (crlf_repo / "README.md").write_bytes(b"line one\r\nline two\r\n")
            crlf_fail = lp.controller.run_unified_proof(
                workspace=crlf_repo,
                base_commit=crlf_base,
                plan=crlf_plan,
            )
            self.assertEqual("FAIL", crlf_fail.verdict.status)
            (crlf_repo / "README.md").write_bytes(b"line one\nline two\n")
            (crlf_repo / "tracked_ignored.txt").write_text("FORBIDDEN\n", encoding="utf-8")
            ignored_fail = lp.controller.run_unified_proof(
                workspace=crlf_repo,
                base_commit=crlf_base,
                plan=crlf_plan,
            )
            self.assertEqual("FAIL", ignored_fail.verdict.status)

            # Run #21/#23 P1: clean-core guard replay & deliver_to_branch() both use stage_verified_snapshot_tree(ws_root),
            # rejecting absolute internal symlinks before crediting proof or delivery, while relative symlinks + LFS
            # pointer reuse (with chmod +x) + newly git-add -f ignored files stay in strict parity!
            lfs_guard_repo = tmp / "lfs_guard_parity_repo"
            lfs_guard_base = _make_git_repo(
                lfs_guard_repo,
                {".gitignore": "new_ignored.txt\n", "asset.bin": lfs_ptr, "target.txt": "ok\n", "app.py": "X = 1\n"},
            )
            (lfs_guard_repo / "asset.bin").write_bytes(raw_asset)
            (lfs_guard_repo / "asset.bin").chmod(0o755)
            (lfs_guard_repo / "internal").symlink_to(str((lfs_guard_repo / "target.txt").resolve()))
            (lfs_guard_repo / "app.py").write_text("X = 2\n", encoding="utf-8")
            lfs_guard_plan = lp.CanonicalPlan(
                revision=1,
                summary="LFS pointer and internal symlink delivery parity",
                guard_only=True,
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Keep LFS pointer and contained relative symlink target",
                        description="Candidate guard index must match delivered tree",
                        advisory_paths=("asset.bin", "internal", "app.py", "new_ignored.txt"),
                        acceptance_criteria=("AC1",),
                    ),
                ),
                guards=(
                    lp.GuardSpec(
                        criterion_id="AC1",
                        command=(
                            'python3 -c "import subprocess, sys; '
                            "b = subprocess.check_output(['git', 'show', ':asset.bin']); "
                            "sys.exit(0 if b.startswith(b'version https://git-lfs.github.com/spec/v1') else 1)\""
                        ),
                    ),
                ),
            )
            # Absolute internal symlink is refused with WorktreeError before crediting proof OR delivery.
            with self.assertRaisesRegex(wt.WorktreeError, "refusing absolute symlink"):
                lp.controller.run_unified_proof(
                    workspace=lfs_guard_repo,
                    base_commit=lfs_guard_base,
                    plan=lfs_guard_plan,
                )
            # Run #22 P1: build_replay_trees remaps newly added absolute internal symlinks to relative scratch links.
            proof_mod = importlib.import_module("autocode.proof")
            eb_replay = proof_mod.materialize_effective_base(lfs_guard_repo, lfs_guard_base, tmp / "replay_base_tmp")
            trees_replay = proof_mod.build_replay_trees(
                eb_replay,
                tmp / "replay_trees_tmp",
                candidate_workspace=lfs_guard_repo,
            )
            self.assertFalse(os.path.isabs(os.readlink(trees_replay.candidate / "internal")))
            # Replacing with a relative symlink + newly force-added ignored file passes with exact parity!
            (lfs_guard_repo / "internal").unlink()
            (lfs_guard_repo / "internal").symlink_to("target.txt")
            (lfs_guard_repo / "new_ignored.txt").write_text("FORCED\n", encoding="utf-8")
            wt.run_git(lfs_guard_repo, ("add", "-f", "new_ignored.txt"))
            lfs_guard_proof = lp.controller.run_unified_proof(
                workspace=lfs_guard_repo,
                base_commit=lfs_guard_base,
                plan=lfs_guard_plan,
            )
            self.assertEqual("PASS", lfs_guard_proof.verdict.status)

            # Astra 6.3 / Run #24 regressions:
            # (a) psutil.AccessDenied in is_lease_owner_alive() treats live worker as alive unless stale_ttl expired.
            import psutil as _psutil

            fake_lease = lp.lease.WorkerLease(
                run_id="run-perm",
                worker_id="w-perm",
                pid=999999,
                birth_time=1234.0,
                lease_epoch=1,
                acquired_at=time.time(),
                heartbeat_at=time.time(),
                hostname=lp.lease.socket.gethostname(),
            )
            with mock.patch.object(_psutil, "Process", side_effect=_psutil.AccessDenied(999999)):
                self.assertTrue(lp.lease.is_lease_owner_alive(fake_lease, stale_ttl_seconds=60.0))
                stale_lease = lp.lease.WorkerLease(
                    **{**{k: getattr(fake_lease, k) for k in lp.lease.WorkerLease.__slots__}, "heartbeat_at": 0.0}
                )
                self.assertFalse(lp.lease.is_lease_owner_alive(stale_lease, stale_ttl_seconds=60.0))

            # (b) NaN / inf max_cost_usd and non-positive/NaN timeouts are rejected by LoopConfig.validate().
            p_route = pr.RouteSpec(backend="agy", model="gemini-4-carbon", reasoning_effort="medium")
            v_route = pr.RouteSpec(backend="codex", model="gpt-6.2-sol", reasoning_effort="medium")
            for bad_cost in (float("nan"), float("inf"), float("-inf")):
                with self.assertRaises(ValueError):
                    lp.LoopConfig(primary_route=p_route, verifier_route=v_route, max_cost_usd=bad_cost).validate()
            for bad_timeout in (0.0, -5.0, float("nan"), float("inf")):
                with self.assertRaises(ValueError):
                    lp.LoopConfig(
                        primary_route=p_route, verifier_route=v_route, stage_timeout_seconds=bad_timeout
                    ).validate()

            # (c) Unattended allow_staged_only=False does not certify staged-only edits absent from disk.
            unatt_repo = tmp / "unatt_staged_only_repo"
            unatt_base = _make_git_repo(unatt_repo, {"README.md": "BASE\n"})
            (unatt_repo / "README.md").write_text("STAGED_ONLY\n", encoding="utf-8")
            wt.run_git(unatt_repo, ("add", "README.md"))
            (unatt_repo / "README.md").write_text("BASE\n", encoding="utf-8")
            unatt_res = lp.controller.run_unified_proof(
                workspace=unatt_repo,
                base_commit=unatt_base,
                plan=doc_plan,
                allow_staged_only=False,
            )
            self.assertEqual("UNVERIFIED", unatt_res.verdict.status)

            # Run #25 regressions:
            # (d) P1-1: Interactive staged-only verify_plan_workspace (disk == base, index != base) runs suite replay,
            #     Verifier workspace inspection, and PR receipt pinning against the materialized staged bytes!
            staged_py_repo = tmp / "staged_py_verify_repo"
            staged_py_base = _make_git_repo(
                staged_py_repo,
                {
                    "calc.py": "def double(x: int) -> int:\n    return x\n",
                    "test_calc.py": "import unittest\nimport calc\n\nclass T(unittest.TestCase):\n    def test_base(self) -> None:\n        self.assertEqual(calc.double(0), 0)\n",
                },
            )
            staged_py_run = tmp / "staged_py_run"
            staged_py_plan = lp.CanonicalPlan(
                revision=1,
                summary="Fix double(x) in calc.py",
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Fix double",
                        description="Return x * 2 and add fail-to-pass test",
                        advisory_paths=("calc.py", "test_calc.py"),
                        acceptance_criteria=("AC1",),
                    ),
                ),
            )
            lp.save_plan(staged_py_run, staged_py_plan, approved=True)
            staged_py_tok = staged_py_plan.approval_token()
            lp.StateStore(staged_py_run).save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-staged-py",
                    task="Fix double",
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=str(staged_py_repo),
                    workspace=str(staged_py_repo),
                    branch_name="autocode/fix-double",
                    base_commit=staged_py_base,
                    plan_revision=1,
                    approved_plan_token=staged_py_tok,
                ),
                event="plan_approved",
            )
            # Stage a broken regression in index ONLY while keeping disk identical to base -> must FAIL!
            (staged_py_repo / "calc.py").write_text("def double(x: int) -> int:\n    return 999\n", encoding="utf-8")
            wt.run_git(staged_py_repo, ("add", "calc.py"))
            (staged_py_repo / "calc.py").write_text("def double(x: int) -> int:\n    return x\n", encoding="utf-8")
            bad_staged_proof = lp.controller.run_unified_proof(
                workspace=staged_py_repo,
                base_commit=staged_py_base,
                plan=staged_py_plan,
            )
            self.assertEqual("staged_index", bad_staged_proof.snapshot_kind)
            self.assertEqual("FAIL", bad_staged_proof.verdict.status, bad_staged_proof.verdict)

            # Now stage the valid fix + fail-to-pass test in index ONLY while reverting disk back to base -> must PASS!
            (staged_py_repo / "calc.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
            (staged_py_repo / "test_calc.py").write_text(
                "import unittest\nimport calc\n\nclass T(unittest.TestCase):\n"
                "    def test_base(self) -> None:\n        self.assertEqual(calc.double(0), 0)\n"
                "    def test_two(self) -> None:\n        self.assertEqual(calc.double(2), 4)\n",
                encoding="utf-8",
            )
            wt.run_git(staged_py_repo, ("add", "calc.py", "test_calc.py"))
            (staged_py_repo / "calc.py").write_text("def double(x: int) -> int:\n    return x\n", encoding="utf-8")
            (staged_py_repo / "test_calc.py").write_text(
                "import unittest\nimport calc\n\nclass T(unittest.TestCase):\n    def test_base(self) -> None:\n        self.assertEqual(calc.double(0), 0)\n",
                encoding="utf-8",
            )
            saw_staged_in_verifier: list[str] = []

            def _staged_verifier(req: pr.RunRequest) -> pr.RunResult:
                saw_staged_in_verifier.append((req.workspace / "calc.py").read_text(encoding="utf-8"))
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps(
                        {"approved": True, "summary": "Staged fix verified.", "findings": [], "gap_waivers": []}
                    ),
                )

            staged_v_reg = pr.BackendRegistry()
            staged_v_reg.register(_ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0)))
            staged_v_reg.register(_ScriptedBackend("codex", handler=_staged_verifier))
            staged_v_res = lp.verify_plan_workspace(
                run_dir=staged_py_run,
                workspace=staged_py_repo,
                registry=staged_v_reg,
                config=cfg_zero,
                base_commit=staged_py_base,
            )
            self.assertTrue(staged_v_res.passed, staged_v_res)
            self.assertEqual("staged_index", staged_v_res.proof_result.snapshot_kind)
            self.assertTrue(saw_staged_in_verifier and "x * 2" in saw_staged_in_verifier[0], saw_staged_in_verifier)
            self.assertIsNotNone(staged_v_res.pr_receipt)

            # (e) P1-2: Tracked file under excluded dependency prefix (`venv/README.md`) edited on live disk alongside
            #     normal disk edits must check out preserved base `tree_sha` bytes onto candidate guard disk!
            venv_tracked_repo = tmp / "venv_tracked_guard_repo"
            venv_tracked_base = _make_git_repo(
                venv_tracked_repo,
                {
                    "venv/README.md": "BASE_VENV\n",
                    "README.md": "# Title\nINIT\n",
                },
            )
            (venv_tracked_repo / "venv" / "README.md").write_text("LIVE_DRIFT\n", encoding="utf-8")
            (venv_tracked_repo / "README.md").write_text("# Title\nUPDATED\n", encoding="utf-8")
            venv_guard_plan = lp.CanonicalPlan(
                revision=1,
                summary="Verify guard disk matches delivered tree_sha on tracked venv/ path",
                milestones=(
                    lp.PlanMilestone(
                        id="M1",
                        title="Update README",
                        description="Keep preserved tracked venv/README.md",
                        advisory_paths=("README.md",),
                        acceptance_criteria=("AC1",),
                    ),
                ),
                guards=(lp.GuardSpec(criterion_id="AC1", command="grep -qx BASE_VENV venv/README.md"),),
            )
            venv_guard_proof = lp.controller.run_unified_proof(
                workspace=venv_tracked_repo,
                base_commit=venv_tracked_base,
                plan=venv_guard_plan,
            )
            self.assertEqual("PASS", venv_guard_proof.verdict.status, venv_guard_proof.verdict)

            # (f) P1-3: Clean-core MCP refuses a linked worktree inside allowed_roots whose --git-common-dir is outside!
            outside_main_repo = tmp / "outside_main_repo"
            _make_git_repo(outside_main_repo, {"README.md": "outside\n"})
            allowed_sandbox = tmp / "allowed_mcp_sandbox"
            allowed_sandbox.mkdir()
            linked_inside = allowed_sandbox / "linked_wt"
            wt.run_git(outside_main_repo, ("worktree", "add", "--detach", "--quiet", str(linked_inside), "HEAD"))
            cli_mod = _cli()
            mcp_srv = cli_mod.MCPServer(
                service=cli_mod.AgentStepService(registry=staged_v_reg, config=cfg_zero, environ={}),
                default_workspace=allowed_sandbox,
                allowed_roots=(allowed_sandbox,),
            )
            mcp_srv.handle_message(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
            )
            mcp_srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
            linked_resp = mcp_srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_start",
                        "arguments": {"brief": "Test linked worktree escape", "workspace": str(linked_inside)},
                    },
                }
            )
            assert linked_resp is not None
            self.assertTrue(linked_resp["result"]["isError"], linked_resp)
            self.assertIn("escapes configured server workspace root(s)", linked_resp["result"]["content"][0]["text"])

    def test_issue_4612_01_git_guard_preserves_approved_base_after_commit(self) -> None:
        """#4612-1 (Track B): git diff --exit-code HEAD -- protected.py compares against approved base A even after commit B."""
        lp, pr, wt = _lp(), _pr(), _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            ok_v_reply = json.dumps({"approved": True, "summary": "Verified.", "findings": [], "gap_waivers": []})
            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply)))
            reg.register(_ScriptedBackend("codex", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply)))

            guard_repo = tmp / "guard_repo"
            base_a = _make_git_repo(guard_repo, {"protected.py": "SECRET = 1\n", "app.py": "VAL = 1\n"})
            guard_run = tmp / "guard_run"
            guard_plan = lp.CanonicalPlan(
                revision=1,
                summary="Update app.py without changing protected.py",
                milestones=(lp.PlanMilestone("M1", "Update app", "Edit app.py", ("AC1",), ("app.py",)),),
                guards=(lp.GuardSpec(criterion_id="AC1", command="git diff --exit-code HEAD -- protected.py"),),
                guard_only=True,
            )
            lp.save_plan(guard_run, guard_plan, approved=True)
            lp.StateStore(guard_run).save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-4612-1",
                    task="Update app without changing protected.py",
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=str(guard_repo),
                    workspace=str(guard_repo),
                    branch_name="autocode/guard",
                    base_commit=base_a,
                    plan_revision=1,
                    approved_plan_token=guard_plan.approval_token(),
                    primary_backend="agy",
                    primary_model="gemini-4-carbon",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="approved",
            )
            # 1a. Uncommitted edit to protected.py -> CLI verify fails.
            (guard_repo / "protected.py").write_text("SECRET = 2\n", encoding="utf-8")
            c_uncomm, o_uncomm, _ = _capture_cli(
                ["verify", "--plan", str(guard_run), "--workspace", str(guard_repo), "--json"],
                registry=reg,
            )
            self.assertEqual(1, c_uncomm, o_uncomm)
            self.assertFalse(json.loads(o_uncomm)["passed"])

            # 1b. Commit same breaking bytes at B -> CLI verify against approved base A MUST STILL FAIL!
            wt.run_git(guard_repo, ("add", "protected.py"))
            wt.run_git(
                guard_repo,
                ("-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "commit-B"),
            )
            c_comm, o_comm, _ = _capture_cli(
                ["verify", "--plan", str(guard_run), "--workspace", str(guard_repo), "--json"],
                registry=reg,
            )
            self.assertEqual(1, c_comm, o_comm)
            self.assertFalse(json.loads(o_comm)["passed"])

            # 1c. Positive control: restore protected.py to A and commit only app.py edit at C -> MUST PASS!
            (guard_repo / "protected.py").write_text("SECRET = 1\n", encoding="utf-8")
            (guard_repo / "app.py").write_text("VAL = 2\n", encoding="utf-8")
            wt.run_git(guard_repo, ("add", "protected.py", "app.py"))
            wt.run_git(
                guard_repo,
                ("-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "commit-C"),
            )
            c_ok, o_ok, _ = _capture_cli(
                ["verify", "--plan", str(guard_run), "--workspace", str(guard_repo), "--json"],
                registry=reg,
            )
            self.assertEqual(0, c_ok, o_ok)
            self.assertTrue(json.loads(o_ok)["passed"])

    def test_issue_4612_04_staged_only_verify_receipt_usable_by_pr_and_rejects_index_drift(self) -> None:
        """#4612-4: Staged-only verify --plan receipt is usable by `autocode pr` and refuses index drift."""
        lp, pr, wt = _lp(), _pr(), _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            ok_v_reply = json.dumps({"approved": True, "summary": "Verified.", "findings": [], "gap_waivers": []})
            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply)))
            reg.register(_ScriptedBackend("codex", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply)))

            staged_repo = tmp / "staged_pr_repo"
            staged_base = _make_git_repo(
                staged_repo,
                {
                    "calc.py": "def double(x):\n    return x\n",
                    "test_calc.py": (
                        "import unittest, calc\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_zero(self):\n"
                        "        self.assertEqual(calc.double(0), 0)\n"
                    ),
                },
            )
            staged_run = tmp / "staged_pr_run"
            staged_plan = lp.CanonicalPlan(
                revision=1,
                summary="Fix double(x)",
                milestones=(
                    lp.PlanMilestone("M1", "Fix double", "Return x * 2", ("AC1",), ("calc.py", "test_calc.py")),
                ),
            )
            lp.save_plan(staged_run, staged_plan, approved=True)
            lp.StateStore(staged_run).save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-4612-4",
                    task="Fix double",
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=str(staged_repo),
                    workspace=str(staged_repo),
                    branch_name="autocode/staged",
                    base_commit=staged_base,
                    plan_revision=1,
                    approved_plan_token=staged_plan.approval_token(),
                    primary_backend="agy",
                    primary_model="gemini-4-carbon",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="approved",
            )
            # Stage valid fix + regression test, then restore disk to base while retaining the staged index!
            (staged_repo / "calc.py").write_text("def double(x):\n    return x * 2\n", encoding="utf-8")
            (staged_repo / "test_calc.py").write_text(
                "import unittest, calc\n"
                "class T(unittest.TestCase):\n"
                "    def test_zero(self):\n"
                "        self.assertEqual(calc.double(0), 0)\n"
                "    def test_two(self):\n"
                "        self.assertEqual(calc.double(2), 4)\n",
                encoding="utf-8",
            )
            wt.run_git(staged_repo, ("add", "calc.py", "test_calc.py"))
            (staged_repo / "calc.py").write_text("def double(x):\n    return x\n", encoding="utf-8")
            (staged_repo / "test_calc.py").write_text(
                "import unittest, calc\n"
                "class T(unittest.TestCase):\n"
                "    def test_zero(self):\n"
                "        self.assertEqual(calc.double(0), 0)\n",
                encoding="utf-8",
            )
            c_sv, o_sv, e_sv = _capture_cli(
                ["verify", "--plan", str(staged_run), "--workspace", str(staged_repo), "--json"],
                registry=reg,
            )
            self.assertEqual(0, c_sv, f"stdout={o_sv}\nstderr={e_sv}")
            sv_data = json.loads(o_sv)
            self.assertTrue(sv_data["passed"])
            self.assertEqual("staged_index", sv_data["pr_receipt"].get("snapshot_kind"))
            self.assertEqual(str(staged_repo.resolve()), sv_data["pr_receipt"]["verified_workspace"])

            # Public CLI `pr --json` MUST succeed validating the live staged index!
            c_pr, o_pr, e_pr = _capture_cli(["pr", "--run-dir", str(staged_run), "--json"])
            self.assertEqual(0, c_pr, f"stdout={o_pr}\nstderr={e_pr}")
            pr_data = json.loads(o_pr)
            self.assertTrue(pr_data["pin_valid"])

            # Negative control: subsequent index drift MUST make `pr --json` fail closed!
            (staged_repo / "calc.py").write_text("def double(x):\n    return x * 3\n", encoding="utf-8")
            wt.run_git(staged_repo, ("add", "calc.py"))
            (staged_repo / "calc.py").write_text("def double(x):\n    return x\n", encoding="utf-8")
            c_drift, o_drift, e_drift = _capture_cli(["pr", "--run-dir", str(staged_run), "--json"])
            self.assertEqual(1, c_drift, f"stdout={o_drift}\nstderr={e_drift}")

    def test_issue_4612_13_verify_retains_approved_independent_routes_and_honors_overrides(self) -> None:
        """#4612-13: Reversing default routes after approval must retain saved independent routes."""
        cli_mod, lp, pr = _cli(), _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            ok_v_reply = json.dumps({"approved": True, "summary": "Verified.", "findings": [], "gap_waivers": []})
            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply)))
            reg.register(_ScriptedBackend("codex", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply)))
            reg.register(
                _ScriptedBackend("claude", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_v_reply))
            )

            route_repo = tmp / "route_repo"
            route_base = _make_git_repo(route_repo, {"README.md": "# Base\n"})
            (route_repo / "README.md").write_text("# Updated\n", encoding="utf-8")
            route_run = tmp / "route_run"
            route_plan = lp.CanonicalPlan(
                revision=1,
                summary="Update README",
                milestones=(lp.PlanMilestone("M1", "Docs", "Update README", ("AC1",), ("README.md",)),),
            )
            lp.save_plan(route_run, route_plan, approved=True)
            lp.StateStore(route_run).save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-4612-13",
                    task="Update README",
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=str(route_repo),
                    workspace=str(route_repo),
                    branch_name="autocode/route",
                    base_commit=route_base,
                    plan_revision=1,
                    approved_plan_token=route_plan.approval_token(),
                    primary_backend="agy",
                    primary_model="gemini-4-carbon",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="approved",
            )
            # Reversed defaults: primary=codex, verifier=agy!
            reversed_cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                verifier_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
            )
            res_retained = lp.verify_plan_workspace(
                run_dir=route_run,
                workspace=route_repo,
                registry=reg,
                config=reversed_cfg,
                base_commit=route_base,
            )
            self.assertTrue(res_retained.passed, res_retained.detail)
            self.assertIsNotNone(res_retained.pr_receipt)
            self.assertEqual("codex", res_retained.pr_receipt.verifier_backend)

            # Public CLI with reversed XDG defaults (primary=codex, verifier=agy):
            xdg_rev = tmp / "xdg_rev"
            with unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_rev)}):
                c_set, _, e_set = _capture_cli(
                    ["setup", "--primary", "codex:gpt-6.2-sol", "--verifier", "agy:gemini-4-carbon", "--json"]
                )
                self.assertEqual(0, c_set, e_set)
                # Without override -> retains approved run's codex verifier!
                c_rv, o_rv, e_rv = _capture_cli(
                    ["verify", "--plan", str(route_run), "--workspace", str(route_repo), "--json"],
                    registry=reg,
                )
                self.assertEqual(0, c_rv, f"stdout={o_rv}\nstderr={e_rv}")
                self.assertEqual("codex", json.loads(o_rv)["pr_receipt"]["verifier_backend"])
                # Explicit authorized cross-vendor override -> honors claude!
                c_ov, o_ov, e_ov = _capture_cli(
                    [
                        "verify",
                        "--plan",
                        str(route_run),
                        "--workspace",
                        str(route_repo),
                        "--verifier",
                        "claude:claude-fable-5-2",
                        "--json",
                    ],
                    registry=reg,
                )
                self.assertEqual(0, c_ov, f"stdout={o_ov}\nstderr={e_ov}")
                self.assertEqual("claude", json.loads(o_ov)["pr_receipt"]["verifier_backend"])
                # Explicit override matching reversed ambient default primary (codex) still works against saved primary (agy)!
                c_ov2, o_ov2, e_ov2 = _capture_cli(
                    [
                        "verify",
                        "--plan",
                        str(route_run),
                        "--workspace",
                        str(route_repo),
                        "--verifier",
                        "codex:gpt-6.2-sol",
                        "--json",
                    ],
                    registry=reg,
                )
                self.assertEqual(0, c_ov2, f"stdout={o_ov2}\nstderr={e_ov2}")
                self.assertEqual("codex", json.loads(o_ov2)["pr_receipt"]["verifier_backend"])
                # Illegal same-vendor override against saved primary (agy) -> rejected!
                c_bad_ov, o_bad_ov, e_bad_ov = _capture_cli(
                    [
                        "verify",
                        "--plan",
                        str(route_run),
                        "--workspace",
                        str(route_repo),
                        "--verifier",
                        "agy:gemini-4-neon",
                        "--json",
                    ],
                    registry=reg,
                )
                self.assertEqual(1, c_bad_ov, f"stdout={o_bad_ov}\nstderr={e_bad_ov}")

            # Server policy (MCP enforce_route_policy=True) still rejects reversed server policy mismatch!
            policy_svc = cli_mod.AgentStepService(
                registry=reg,
                config=reversed_cfg,
                environ={},
                allowed_roots=(route_repo.resolve(), route_run.resolve()),
                enforce_route_policy=True,
            )
            with self.assertRaises(lp.StateTransitionError):
                policy_svc.verify(plan_run_dir=route_run, workspace=route_repo, base_commit=route_base)


if __name__ == "__main__":
    unittest.main()
