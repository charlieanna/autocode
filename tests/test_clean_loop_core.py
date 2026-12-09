"""Track B2 Step 2 tests for ``src/autocode/loop/`` foundation (plan, lease, 4-state store)."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
TOOLS_DIR = REPO_ROOT / "tools"

_STASHED: dict[str, ModuleType] = {}
_ADDED_SRC = False
_LOOP: ModuleType | None = None


def setUpModule() -> None:
    global _ADDED_SRC, _LOOP
    _STASHED.clear()
    for name in list(sys.modules):
        if name == "autocode" or name.startswith("autocode."):
            _STASHED[name] = sys.modules.pop(name)
    src_str = str(SRC_DIR)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
        _ADDED_SRC = True
    elif sys.path[0] != src_str:
        sys.path.remove(src_str)
        sys.path.insert(0, src_str)
    _LOOP = importlib.import_module("autocode.loop")


def tearDownModule() -> None:
    global _ADDED_SRC, _LOOP
    for name in list(sys.modules):
        if name == "autocode" or name.startswith("autocode."):
            sys.modules.pop(name, None)
    sys.modules.update(_STASHED)
    _STASHED.clear()
    src_str = str(SRC_DIR)
    if _ADDED_SRC and src_str in sys.path:
        sys.path.remove(src_str)
        _ADDED_SRC = False
    _LOOP = None


def _lp() -> ModuleType:
    assert _LOOP is not None
    return _LOOP


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@e.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@e.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=path, env=env, check=True)
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, env=env, check=True)


class LoopCoreTests(unittest.TestCase):
    def test_isolated_subprocess_imports_loop_with_zero_tools_modules(self) -> None:
        code = (
            "import importlib.abc, sys\n"
            "from pathlib import Path\n"
            f"src = Path({str(SRC_DIR)!r})\n"
            f"tools = Path({str(TOOLS_DIR)!r}).resolve()\n"
            "class Block(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        top = name.split('.', 1)[0]\n"
            "        if top == 'tools' or top.startswith('autocode_'):\n"
            "            raise ImportError(name)\n"
            "        return None\n"
            "sys.path.insert(0, str(src))\n"
            "sys.meta_path.insert(0, Block())\n"
            "import autocode.loop as lp\n"
            "leaked = [k for k, m in sys.modules.items() if getattr(m, '__file__', None) and Path(m.__file__).resolve().is_relative_to(tools)]\n"
            "assert not leaked, leaked\n"
            "assert lp.MAX_PLAN_REVIEW_CALLS == 2\n"
        )
        proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(0, proc.returncode, f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def test_canonical_plan_token_tamper_detection_and_requirements_handoff(self) -> None:
        lp = _lp()
        p1 = lp.CanonicalPlan(
            revision=1,
            summary="Fix clamp upper bound and validate lo <= hi.",
            milestones=(
                lp.PlanMilestone(
                    id="M1",
                    title="Fix clamp",
                    description="Fix comparison and add ValueError check.",
                    acceptance_criteria=("clamp(11, 0, 10) == 10", "clamp(5, 10, 0) raises ValueError"),
                    advisory_paths=("math_utils.py",),
                ),
            ),
            guards=(lp.GuardSpec("G1", test_name="test_in_range"),),
            supersedes=(lp.SupersedesSpec("AC1", "test_math.py", "test_old_bug", "buggy expectation"),),
        )
        t1 = p1.approval_token()
        self.assertTrue(t1.startswith("r1:"))
        self.assertEqual(t1, lp.verify_approval_token(p1, t1))

        # Revision bump invalidates r1 token (StaleTokenError)!
        p2 = lp.plan_from_dict({**p1.to_dict(), "revision": 2})
        with self.assertRaises(lp.StaleTokenError):
            lp.verify_approval_token(p2, t1)

        # Save, load, and tamper detection on disk.
        with tempfile.TemporaryDirectory() as tmp_str:
            run_dir = Path(tmp_str) / "run"
            saved = lp.save_plan(run_dir, p1, approved=True)
            loaded = lp.load_plan(run_dir, approved=True)
            self.assertEqual(t1, loaded.approval_token())
            # Tamper with summary on disk -> load_plan fails closed!
            raw = json.loads(saved.read_text(encoding="utf-8"))
            raw["plan"]["summary"] = "sneaky edit"
            saved.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(lp.PlanError, "tampered"):
                lp.load_plan(run_dir, revision=1)

            # Requirements handoff validation (valid + fail-closed invalid).
            req_ok = Path(tmp_str) / "req.json"
            req_ok.write_text(
                json.dumps({"intended_outcome": "Fix clamp", "required_behaviors": ["Raise on lo > hi"]}),
                encoding="utf-8",
            )
            handoff = lp.load_requirements_handoff(req_ok)
            self.assertEqual("Fix clamp", handoff.intended_outcome)
            self.assertEqual("outer_agent", handoff.provenance)

            req_bad = Path(tmp_str) / "bad.json"
            req_bad.write_text('{"intended_outcome": ""}', encoding="utf-8")
            with self.assertRaises(lp.PlanError):
                lp.load_requirements_handoff(req_bad)

    def test_worker_lease_fencing_pid_reuse_reclaim_and_inflight_crash_reconciliation(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            run_dir = tmp / "run"
            ws = tmp / "ws"
            _init_git_repo(ws)

            # 1. Acquire live lease; concurrent acquisition rejected!
            lease1 = lp.acquire_lease(run_dir, "run-1", worker_id="w1")
            self.assertEqual(1, lease1.lease_epoch)
            with self.assertRaises(lp.LeaseConflictError):
                lp.acquire_lease(run_dir, "run-1", worker_id="w2")

            # 2. Simulate dead/reused PID in lease.json -> reclaimed cleanly with epoch 2!
            stale_data = {**lease1.to_dict(), "birth_time": lease1.birth_time - 999.0}
            (run_dir / "lease.json").write_text(json.dumps(stale_data), encoding="utf-8")
            lease2 = lp.acquire_lease(run_dir, "run-1", worker_id="w2")
            self.assertEqual(2, lease2.lease_epoch)

            # 3. Fenced worker w1 cannot write state or release w2's lease!
            store_w1 = lp.StateStore(run_dir, lease=lease1)
            base_state = lp.RunState(
                schema_version=2,
                run_id="run-1",
                task="Fix bug",
                status="RUNNING",
                phase="PLANNING",
                mode="unattended",
                project_root=str(ws),
                workspace=str(ws),
                branch_name="autocode/fix",
                base_commit="a" * 40,
            )
            with self.assertRaises(lp.LeaseFencedError):
                store_w1.save(base_state, event="should_fail")
            with self.assertRaises(lp.LeaseFencedError):
                lp.release_lease(run_dir, lease1)

            # 4. Inflight launch journal reconciliation across all 3 crash scenarios!
            # Scenario A: Builder crashed AFTER modifying workspace -> resume_verify!
            lp.record_inflight_launch(
                run_dir,
                lease2,
                role="builder",
                phase="BUILDING",
                backend="agy",
                model="gemini-4-carbon",
                readonly=False,
                workspace=ws,
            )
            (ws / "app.py").write_text("x = 2\n", encoding="utf-8")
            rec_a = lp.reconcile_inflight_launch(run_dir, ws)
            assert rec_a is not None
            self.assertEqual("resume_verify", rec_a.action)
            self.assertTrue(rec_a.workspace_mutated)
            lp.clear_inflight_launch(run_dir, lease2)

            # Scenario B: Read-only Verifier wrote report right before crash -> consume_report!
            rep = run_dir / "verifier.json"
            lp.record_inflight_launch(
                run_dir,
                lease2,
                role="verifier",
                phase="VERIFYING",
                backend="codex",
                model="gpt-6.2-sol",
                readonly=True,
                workspace=ws,
                report_path=rep,
            )
            rep.write_text('{"approved": true}', encoding="utf-8")
            rec_b = lp.reconcile_inflight_launch(run_dir, ws)
            assert rec_b is not None
            self.assertEqual("consume_report", rec_b.action)
            lp.clear_inflight_launch(run_dir, lease2)

            # Scenario C: Read-only Architect crashed with no report -> retry_stage!
            lp.record_inflight_launch(
                run_dir,
                lease2,
                role="architect",
                phase="PLANNING",
                backend="agy",
                model="gemini-4-carbon",
                readonly=True,
                workspace=ws,
                report_path=run_dir / "missing.json",
            )
            rec_c = lp.reconcile_inflight_launch(run_dir, ws)
            assert rec_c is not None
            self.assertEqual("retry_stage", rec_c.action)
            lp.clear_inflight_launch(run_dir, lease2)
            lp.release_lease(run_dir, lease2)
            self.assertIsNone(lp.read_lease(run_dir))

    def test_state_store_enforces_4_states_and_monotonic_plan_review_cap(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            run_dir = Path(tmp_str) / "run"
            lease = lp.acquire_lease(run_dir, "run-2")
            store = lp.StateStore(run_dir, lease=lease)

            s0 = lp.RunState(
                schema_version=2,
                run_id="run-2",
                task="Refactor",
                status="RUNNING",
                phase="PLANNING",
                mode="unattended",
                project_root=tmp_str,
                workspace=tmp_str,
                branch_name="autocode/refactor",
                base_commit="b" * 40,
                plan_revision=1,
                plan_review_calls=2,
                usage_by_role={"architect": lp.RoleUsage().add(input_tokens=500, output_tokens=100, cost_usd=0.01)},
            )
            saved = store.save(s0, event="review_cap_reached")
            self.assertEqual(2, saved.plan_review_calls)
            self.assertEqual(1, len(store.read_events()))

            # Negative control 1: plan_review_calls CANNOT exceed 2!
            with self.assertRaises(lp.StateTransitionError):
                store.save(lp.state_from_dict({**saved.to_dict(), "plan_review_calls": 3}), event="illegal_3")

            # Negative control 2: plan_review_calls CANNOT reset backwards (2 -> 1)!
            with self.assertRaises(lp.StateTransitionError):
                store.save(lp.state_from_dict({**saved.to_dict(), "plan_review_calls": 1}), event="illegal_reset")

            # Negative control 3: NEEDS_INPUT without kind, STOPPED without reason, DONE without verified tree!
            with self.assertRaises(lp.StateTransitionError):
                store.save(
                    lp.state_from_dict({**saved.to_dict(), "status": "NEEDS_INPUT", "needs_input_kind": None}),
                    event="bad_ni",
                )
            with self.assertRaises(lp.StateTransitionError):
                store.save(
                    lp.state_from_dict({**saved.to_dict(), "status": "STOPPED", "stop_reason": None}), event="bad_stop"
                )
            with self.assertRaises(lp.StateTransitionError):
                store.save(
                    lp.state_from_dict({**saved.to_dict(), "status": "DONE", "verified_tree_sha256": None}),
                    event="bad_done",
                )

            # Valid transition to DONE with pinned verified_tree_sha256 succeeds and round-trips!
            s_done = store.save(
                lp.state_from_dict(
                    {**saved.to_dict(), "status": "DONE", "phase": "COMPLETE", "verified_tree_sha256": "c" * 64}
                ),
                event="completed",
            )
            loaded = store.load()
            self.assertEqual("DONE", loaded.status)
            self.assertEqual("c" * 64, loaded.verified_tree_sha256)
            self.assertEqual(500, loaded.usage_by_role["architect"].input_tokens)
            self.assertEqual(s_done.lease_epoch, loaded.lease_epoch)
            # Heartbeat refreshes cleanly.
            time.sleep(0.01)
            refreshed = lp.heartbeat_lease(run_dir, lease)
            self.assertGreater(refreshed.heartbeat_at, lease.heartbeat_at)
            lp.release_lease(run_dir, refreshed)


if __name__ == "__main__":
    unittest.main()
