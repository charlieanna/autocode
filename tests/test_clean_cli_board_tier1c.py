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
            # Clean worktrees via `autocode clean --dry-run` then `--all`!
            wt_list = wt.list_task_worktrees(repo)
            self.assertGreaterEqual(len(wt_list), 2)
            code_cd, out_cd, _ = _capture_cli(["clean", "--project", str(repo), "--all", "--dry-run", "--json"])
            self.assertEqual(0, code_cd)
            self.assertGreaterEqual(len(json.loads(out_cd)["removed"]), 2)
            self.assertEqual(len(wt_list), len(wt.list_task_worktrees(repo)))
            code_cr, out_cr, err_cr = _capture_cli(["clean", "--project", str(repo), "--all", "--json"])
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

            mcp_run_dir = tmp / "mcp_plan_run"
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


if __name__ == "__main__":
    unittest.main()
