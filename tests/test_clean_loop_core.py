"""Track B2 Step 2 tests for ``src/autocode/loop/`` foundation (plan, lease, 4-state store)."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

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
            with patch("time.time", return_value=lease.heartbeat_at + 1):
                refreshed = lp.heartbeat_lease(run_dir, lease)
            self.assertEqual(refreshed.heartbeat_at, lease.heartbeat_at + 1)
            lp.release_lease(run_dir, refreshed)

    def test_audit_findings_lease_epoch_keeper_plan_token_and_strict_parsers(self) -> None:
        """Discriminating tests for Track B2 Audit Findings B2-01, B2-02, B2-08, B2-10, B2-28."""
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            run_dir = Path(tmp_str) / "run"

            # === B2-01 & B2-02: Local live PID stays authoritative across TTL; epoch never resets after release ===
            l1 = lp.acquire_lease(run_dir, "run-audit")
            self.assertEqual(1, l1.lease_epoch)
            aged_local = lp.WorkerLease(**{**l1.to_dict(), "heartbeat_at": l1.heartbeat_at - 7200.0})
            self.assertTrue(lp.is_lease_owner_alive(aged_local, stale_ttl_seconds=60.0))
            aged_remote = lp.WorkerLease(**{**aged_local.to_dict(), "hostname": "other-host.invalid"})
            self.assertFalse(lp.is_lease_owner_alive(aged_remote, stale_ttl_seconds=60.0))
            # Synchronize with the real background write, then join before reading the updated lease.
            written = threading.Event()
            heartbeat = lp.lease.heartbeat_lease

            def observe_heartbeat(path, lease):
                refreshed = heartbeat(path, lease)
                written.set()
                return refreshed

            with (
                patch.object(lp.lease, "heartbeat_lease", observe_heartbeat),
                lp.LeaseKeeper(run_dir, l1, interval_seconds=0.05) as keeper,
            ):
                self.assertTrue(written.wait(timeout=5), "no background heartbeat completed")
            self.assertGreater(keeper.lease.heartbeat_at, l1.heartbeat_at)
            self.assertEqual(lp.read_lease(run_dir), keeper.lease)
            self.assertIsNone(keeper.fenced_error)
            lp.release_lease(run_dir, l1)
            # Re-acquiring after clean release MUST advance epoch to 2 (never reset to 1!).
            l2 = lp.acquire_lease(run_dir, "run-audit")
            self.assertEqual(2, l2.lease_epoch)
            # B2-10: Completed DONE state cannot transition to STOPPED.
            store = lp.StateStore(run_dir, lease=l2)
            done_st = store.save(
                lp.RunState(
                    schema_version=2,
                    run_id="run-audit",
                    task="T",
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=tmp_str,
                    workspace=tmp_str,
                    branch_name="autocode/t",
                    base_commit="a" * 40,
                    approved_plan_token=f"r1:{'a' * 64}",
                ),
                event="done",
            )
            with self.assertRaises(lp.StateTransitionError):
                store.save(
                    lp.state_from_dict({**done_st.to_dict(), "status": "STOPPED", "stop_reason": "user_stopped"}),
                    event="illegal_stop_after_done",
                )
            lp.release_lease(run_dir, l2)

            # === B2-08: load_plan rejects missing approval_token & expected_token mismatch ===
            plan = lp.CanonicalPlan(
                revision=1,
                summary="Original plan",
                milestones=(lp.PlanMilestone("M1", "Fix", "Fix bug"),),
            )
            lp.save_plan(run_dir, plan, approved=True)
            # Missing embedded approval_token rejected!
            raw_env = json.loads((run_dir / "plans" / "approved.json").read_text(encoding="utf-8"))
            raw_env.pop("approval_token")
            (run_dir / "plans" / "approved.json").write_text(json.dumps(raw_env), encoding="utf-8")
            with self.assertRaisesRegex(lp.PlanError, "missing required approval_token"):
                lp.load_plan(run_dir, approved=True)
            # Restored with swapped plan + matching swapped token rejected by expected_token!
            swapped = lp.CanonicalPlan(
                revision=1,
                summary="Swapped plan",
                milestones=(lp.PlanMilestone("M1", "Evil", "Skip checks"),),
            )
            lp.save_plan(run_dir, swapped, approved=True)
            with self.assertRaisesRegex(lp.PlanError, "mismatch against recorded approval"):
                lp.load_plan(run_dir, approved=True, expected_token=plan.approval_token())

            # === B2-28: Strict local JSON parsing rejects dict-as-list findings, non-bool flags, int arrays ===
            # Dict-keyed findings MUST NOT be silently dropped!
            with self.assertRaises(lp.PlanError):
                lp.parse_verifier_output(
                    json.dumps(
                        {
                            "approved": True,
                            "summary": "ok",
                            "findings": {"F1": {"severity": "blocking"}},
                            "gap_waivers": [],
                        }
                    )
                )
            # Integer findings raises PlanError (NOT uncaught TypeError)!
            with self.assertRaises(lp.PlanError):
                lp.parse_verifier_output(
                    json.dumps({"approved": True, "summary": "ok", "findings": 123, "gap_waivers": []})
                )
            # String "false" for guard_only MUST NOT coerce to True!
            with self.assertRaises(lp.PlanError):
                lp.parse_architect_output(
                    json.dumps(
                        {
                            "status": "ready",
                            "questions": [],
                            "plan": {
                                "summary": "Bad bool",
                                "guard_only": "false",
                                "allow_import_seam": True,
                                "milestones": [
                                    {
                                        "id": "M1",
                                        "title": "T",
                                        "description": "D",
                                        "acceptance_criteria": [],
                                        "advisory_paths": [],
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
                    ),
                    revision=1,
                )

            # Live-caught fix: Verifier repair re-verification prompt is diff-locked to prior blocking findings!
            wt_mod = importlib.import_module("autocode.worktree")
            pf_mod = importlib.import_module("autocode.proof")
            diff_s = wt_mod.DiffSummary(
                base_commit="a" * 40,
                added=(),
                modified=("x.py",),
                deleted=(),
                unified_diff="diff --git a/x.py b/x.py\n",
            )
            verdict_ok = pf_mod.ProofVerdict(status="PASS", diff_kind="code", guard_only=False)
            p0 = lp.build_verifier_prompt("Task", plan, diff_s, verdict_ok, repair_round=0)
            self.assertNotIn("DIFF-LOCKED CHECK", p0)
            self.assertIn("severity='advisory'", p0)
            self.assertIn("NEVER block approval solely because your read-only", p0)
            self.assertIn("go test", p0)
            arch_prompt = lp.build_architect_prompt("Build a new CLI")
            self.assertIn("allow_import_seam=true", arch_prompt)
            # Gateway CLIs sometimes add brief prose before a fenced JSON block.
            rev_out = lp.parse_plan_review_output(
                'Here is my review:\n```json\n{"approved": true, "summary": "LGTM", "concerns": []}\n```\n',
                round_number=1,
            )
            self.assertTrue(rev_out.approved)
            p1 = lp.build_verifier_prompt(
                "Task", plan, diff_s, verdict_ok, repair_round=1, prior_findings=["[F1] fix boundary"]
            )
            self.assertIn("REPAIR RE-VERIFICATION (ROUND 1) — DIFF-LOCKED CHECK", p1)
            self.assertIn("[F1] fix boundary", p1)
            self.assertIn("Do NOT move the goalposts", p1)


if __name__ == "__main__":
    unittest.main()
