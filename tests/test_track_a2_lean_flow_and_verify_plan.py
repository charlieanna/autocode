"""Track A2 tests: `--requirements-file`, `agent-step plan`, `autocode verify --plan RUN`,
pass-to-pass `guard:` refactors, and file-type-aware doc/mixed verification."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_adaptive_planning as adaptive_planning
import autocode_agent_step as agent_step
import autocode_args
import autocode_change_check as change_check
import autocode_change_review as change_review
import autocode_goal_lifecycle as lifecycle
import autocode_plan_file as plan_file
import autocode_protected_oracles as protected_oracles
import autocode_requirements_chat as requirements_chat
import autocode_requirements_file as requirements_file
import autocode_verify as proof
import autocode_verify_plan as verify_plan
from goal_fixtures import body as fixture_body

from tests.test_taskrun import BRIEF as FIXTURE_BRIEF
from tests.test_taskrun import FIXTURE_OPTIONS

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _run_verify_cli(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = change_check.cli(["--workspace", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


def _make_approved_run(
    run_dir: Path,
    contract_body: dict,
    *,
    workspace: Path,
    approved: bool = True,
    base_commit: str | None = None,
    origin: str = "test",
):
    run_dir.mkdir(parents=True, exist_ok=True)
    protected = protected_oracles.retain(
        workspace,
        run_dir,
        protected_oracles.inventory(workspace, proof.is_test_path),
        "python3 -m unittest",
    )
    state: dict = {
        "version": 3,
        "task_id": "task-1",
        "workspace": str(workspace),
        "task": contract_body.get("intended_outcome", "Task"),
        "status": "RUNNING",
        "phase": "PLANNING",
        "next_stage": "draft_plan",
        "stages": [],
        "user_events": [],
        "answers": {},
        "settings": {
            "plan_only": True,
            "protected_tests": protected,
            "roles": {"planner": {}, "plan_reviewer": {}},
        },
        **({"base_commit": base_commit} if base_commit else {}),
    }
    lifecycle.install_draft(state, contract_body, origin=origin)
    lifecycle.human.evaluate(state)
    lifecycle.present(state)
    if approved:
        lifecycle.approve(state, state["displayed_goal"])
    (run_dir / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state


class RequirementsFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _write_handoff(self, payload: dict, name: str = "reqs.json") -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_load_validates_and_normalizes_outer_agent_handoff(self):
        path = self._write_handoff(
            {
                "intended_outcome": "Orders of $50 or more ship free.",
                "required_behaviors": ["shipping_fee(5000) returns 0", "shipping_fee(4999) returns 499"],
                "acceptance_examples": ["shipping_fee(5000) == 0", "shipping_fee(1000) == 499"],
                "exclusions": ["No currency conversion changes"],
                "user_decisions": [{"decision": "Threshold is $50 inclusive", "quote": "50 dollars and up is free"}],
            }
        )
        loaded = requirements_file.load(path)
        self.assertEqual("outer_agent", loaded["source"])
        self.assertEqual("outer_agent", loaded["gathered_by"])
        self.assertEqual("Orders of $50 or more ship free.", loaded["report"]["intended_outcome"])
        self.assertEqual(["shipping_fee(5000) == 0", "shipping_fee(1000) == 499"], loaded["report"]["acceptance_tests"])
        self.assertIn("Out of scope: No currency conversion changes", loaded["report"]["constraints"])
        self.assertTrue(loaded["sha256"])

    def test_load_rejects_missing_outcome_or_behaviors_on_code_task(self):
        bad = self._write_handoff({"intended_outcome": "", "required_behaviors": ["x"]}, "bad1.json")
        with self.assertRaisesRegex(ValueError, "intended_outcome"):
            requirements_file.load(bad)
        bad2 = self._write_handoff({"intended_outcome": "Ship feature", "required_behaviors": []}, "bad2.json")
        with self.assertRaisesRegex(ValueError, "required_behaviors"):
            requirements_file.load(bad2)
        # Non-code workflows (e.g. review) do not require code behaviors.
        ok_review = requirements_file.load(bad2, workflow="review")
        self.assertEqual("Ship feature", ok_review["report"]["intended_outcome"])

    def test_cli_parser_accepts_on_new_run_and_refuses_on_resume(self):
        path = self._write_handoff(
            {"intended_outcome": "Ship free at $50", "required_behaviors": ["shipping_fee(5000) == 0"]}
        )
        args, _parser = autocode_args.parse(
            "autopilot",
            ["--plan-only", "--requirements-file", str(path), "Free shipping at $50"],
            autocode_args.DEFAULT_ROLE_MODELS,
        )
        self.assertEqual("outer_agent", args._requirements_handoff["source"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            autocode_args.parse(
                "autopilot",
                ["--run-dir", str(self.tmp / "run"), "--requirements-file", str(path)],
                autocode_args.DEFAULT_ROLE_MODELS,
            )

    def test_install_new_run_skips_requirements_stage_and_records_provenance(self):
        path = self._write_handoff(
            {"intended_outcome": "Ship free at $50", "required_behaviors": ["shipping_fee(5000) == 0"]}
        )
        handoff = requirements_file.load(path)
        run_dir = self.tmp / "run"
        run_dir.mkdir()
        state: dict = {
            "version": 2,
            "workspace": str(self.tmp),
            "task": "Free shipping at $50",
            "status": "RUNNING",
            "next_stage": "plan_task",
            "stages": [],
            "settings": {"requirements_file": handoff, "roles": {"requirements": {}, "planner": {}}},
        }
        installed = requirements_file.install_new_run(state, run_dir)
        self.assertTrue(installed)
        self.assertEqual("PLANNING", state["phase"])
        self.assertEqual("draft_plan", state["next_stage"])
        self.assertEqual("outer_agent", state["requirements_handoff"]["source"])
        self.assertEqual("outer_agent", state["requirements_handoff"]["gathered_by"])
        self.assertTrue((run_dir / requirements_file.ARTIFACT_NAME).is_file())
        self.assertIn("outer coding agent", requirements_file.planner_rule(state))

        # migrate(fresh=True) must keep draft_plan (never bounce back to requirements_gather).
        lifecycle.migrate(state, fresh=True)
        self.assertEqual("PLANNING", state["phase"])
        self.assertEqual("draft_plan", state["next_stage"])

    def test_outer_handoff_bypasses_gather_first_no_synthetic_requirements_and_adaptive_feedback(self):
        path = self._write_handoff(
            {
                "intended_outcome": "Add greeting CLI",
                "required_behaviors": ["greet('Ada') returns 'Hello, Ada!'"],
                "user_decisions": [{"decision": "Use exclamation mark", "quote": "always end with !"}],
            }
        )
        handoff = requirements_file.load(path)
        # No synthetic R1/R2 IDs that would make draft_plan fail requirement_trace; decisions fold into constraints.
        self.assertEqual([], handoff["report"]["requirements"])
        self.assertTrue(any("Use exclamation mark" in row for row in handoff["report"]["constraints"]))

        run_dir = self.tmp / "spec-first-run"
        run_dir.mkdir()
        state: dict = {
            "version": 3,
            "workspace": str(self.tmp),
            "task": "Add greeting CLI",
            "status": "RUNNING",
            "next_stage": "plan_task",
            "stages": [],
            "settings": {
                "spec_first": True,
                "plan_only": True,
                "requirements_file": handoff,
                "roles": {"requirements": {}, "planner": {}, "plan_reviewer": {}},
            },
        }
        requirements_file.install_new_run(state, run_dir)
        # gather_first must NOT overwrite next_stage back to requirements_gather on --spec-first runs.
        self.assertFalse(requirements_chat.gather_first(state))
        self.assertEqual("draft_plan", state["next_stage"])
        # Adaptive feedback on an outer-handoff run must stay at the Planner, not bounce to Requirements.
        self.assertEqual("draft_plan", adaptive_planning.feedback_start_stage(state, {"kind": "feedback"}))
        state["settings"]["planning_flow"] = "v2"
        self.assertEqual("plan", adaptive_planning.feedback_start_stage(state, {"kind": "feedback"}))

    def test_end_to_end_agent_step_plan_requirements_file_answer_approve_export_verify(self):
        repo = self.tmp / "e2e-repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")

        bindir = self.tmp / "bin"
        bindir.mkdir()
        shutil.copy2(TOOLS_DIR / "live_fixture_provider.py", bindir / "codex")
        (bindir / "codex").chmod(0o755)
        config_home = self.tmp / "xdg-config"
        config_home.mkdir()
        codex_home = self.tmp / "codex-home"
        codex_home.mkdir()

        req_file = self.tmp / "e2e_reqs.json"
        req_file.write_text(
            json.dumps(
                {
                    "intended_outcome": FIXTURE_BRIEF,
                    "required_behaviors": [
                        "greet.py prints 'Hello, NAME' for one nonempty name argument and exits 0",
                        "Invalid argument counts print usage to stderr and exit 2",
                    ],
                    "acceptance_examples": ["test_greet.py verifies valid and invalid arguments"],
                }
            ),
            encoding="utf-8",
        )
        env = {
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "AUTOCODE_HOME": str(self.tmp / "registry"),
            "XDG_CONFIG_HOME": str(config_home),
            "CODEX_HOME": str(codex_home),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        def run_step(*argv: str, extra_env: dict[str, str] | None = None) -> dict:
            proc = subprocess.run(
                [sys.executable, str(TOOLS_DIR / "autocode_agent_step.py"), "--workspace", str(repo), *argv],
                capture_output=True,
                text=True,
                env={**env, **(extra_env or {})},
                timeout=120,
                check=False,
            )
            self.assertEqual(0, proc.returncode, f"argv={argv}\nstdout={proc.stdout}\nstderr={proc.stderr}")
            return json.loads(proc.stdout)

        plan_out = run_step(
            "plan",
            FIXTURE_BRIEF,
            "--requirements-file",
            str(req_file),
            "--wait",
            "60",
            "--",
            *FIXTURE_OPTIONS,
        )
        run_dir = Path(plan_out["run_dir"])
        state_after_start = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        stages_ran = [s.get("stage") for s in state_after_start.get("stages", [])]
        self.assertNotIn("requirements_gather", stages_ran)
        self.assertEqual("outer_agent", (state_after_start.get("requirements_handoff") or {}).get("source"))

        if plan_out.get("status") == "AWAITING_USER_INPUT":
            questions = (plan_out.get("needs") or {}).get("questions") or []
            q = questions[0]
            choice = q.get("proposed_default") or (q.get("options") or ["yes"])[0]
            plan_out = run_step(
                "answer",
                q["id"],
                choice,
                "--token",
                "-",
                "--run-dir",
                str(run_dir),
                "--wait",
                "60",
                extra_env={"AUTOCODE_RESOLVER_TOKEN": plan_out["needs"]["resolver_token"]},
            )

        self.assertEqual("AWAITING_GOAL_APPROVAL", plan_out["status"], plan_out)
        # Follow build_worktree move pointer if present so we inspect the actual planning stages that ran.
        raw_state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        moved_run_dir = ((raw_state.get("build_worktree") or {}).get("moved_to") or {}).get("run_dir")
        actual_state = (
            json.loads((Path(moved_run_dir) / "state.json").read_text(encoding="utf-8")) if moved_run_dir else raw_state
        )
        ran_stages = [s.get("stage") for s in actual_state.get("stages", [])]
        self.assertIn("draft_plan", ran_stages)
        self.assertNotIn("requirements_gather", ran_stages)
        self.assertEqual("outer_agent", (actual_state.get("requirements_handoff") or {}).get("source"))

        approved = run_step(
            "approve",
            "-",
            "--run-dir",
            str(run_dir),
            "--wait",
            "60",
            extra_env={"AUTOCODE_APPROVE_GOAL_TOKEN": plan_out["needs"]["token"]},
        )
        self.assertEqual("TASK_COMPLETE", approved["status"], approved)
        self.assertTrue(approved["done"])

        export_path = self.tmp / "exported-plan.md"
        exported = run_step("plan", "--run-dir", str(run_dir), "--export", str(export_path))
        self.assertTrue(export_path.is_file(), exported)

        # Implement greet.py and its test outside AutoCode, then verify against the approved plan run.
        (repo / "greet.py").write_text(
            "import sys\n\n"
            "def main(argv=None):\n"
            "    args = sys.argv[1:] if argv is None else argv\n"
            "    if len(args) != 1 or not args[0]:\n"
            "        print('usage: greet.py NAME', file=sys.stderr)\n"
            "        return 2\n"
            "    print(f'Hello, {args[0]}')\n"
            "    return 0\n\n"
            "if __name__ == '__main__':\n"
            "    raise SystemExit(main())\n",
            encoding="utf-8",
        )
        (repo / "test_greet.py").write_text(
            "import subprocess, sys, unittest\n\n\n"
            "class GreetTests(unittest.TestCase):\n"
            "    def test_valid_name(self):\n"
            "        p = subprocess.run([sys.executable, 'greet.py', 'Ada'], capture_output=True, text=True)\n"
            "        self.assertEqual(0, p.returncode)\n"
            "        self.assertEqual('Hello, Ada\\n', p.stdout)\n\n"
            "    def test_invalid_args(self):\n"
            "        p = subprocess.run([sys.executable, 'greet.py'], capture_output=True, text=True)\n"
            "        self.assertEqual(2, p.returncode)\n",
            encoding="utf-8",
        )
        verified = run_step("verify", "--plan", str(run_dir), "--no-review", "--wait", "60")
        self.assertIsNotNone(verified.get("report"), verified)
        self.assertEqual(0, verified["report"]["defects"], verified)
        self.assertEqual("no_defects_tests_only", verified["report"]["outcome"], verified)
        self.assertEqual("shown", verified["report"]["test_outcome"], verified)


class AgentStepPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_agent_step_plan_starts_plan_mode_with_requirements_file(self):
        req_file = self.tmp / "reqs.json"
        req_file.write_text(
            json.dumps({"intended_outcome": "Add feature", "required_behaviors": ["does x"]}), encoding="utf-8"
        )
        step = agent_step.AgentStep(self.tmp)
        with mock.patch.object(step, "start", return_value={"status": "RUNNING"}) as start_mock:
            result = step.plan("Add feature", requirements_file=req_file, wait=5)
        self.assertEqual({"status": "RUNNING"}, result)
        start_mock.assert_called_once_with(
            "Add feature",
            mode="plan",
            requirements_file=req_file,
            context=None,
            conversation=None,
            wait=5,
        )

    def test_agent_step_plan_export_delegates_to_taskrun(self):
        run_dir = self.tmp / ".autocode" / "runs" / "r1"
        run_dir.mkdir(parents=True)
        export_dest = self.tmp / "PLAN.md"
        step = agent_step.AgentStep(self.tmp, run_dir=run_dir)
        fake_run = mock.Mock()
        fake_run.export_plan.return_value = f"Exported plan to {export_dest}"
        with (
            mock.patch.object(step, "_saved", return_value=True),
            mock.patch.object(step, "_task_run", return_value=fake_run),
        ):
            out = step.plan(export=export_dest)
        self.assertEqual(str(export_dest.resolve()), out["export_path"])
        fake_run.export_plan.assert_called_once_with(export_dest.resolve())

    def test_agent_step_verify_forwards_plan_flag_and_refuses_check_plus_plan(self):
        step = agent_step.AgentStep(self.tmp)
        plan_dir = self.tmp / "run1"
        plan_dir.mkdir()
        with self.assertRaisesRegex(agent_step.StepError, "check reads a check"):
            step.verify("20261209T000000Z", plan=plan_dir)
        captured: list[list[str]] = []

        def fake_start(workspace, command, env, spawn):
            captured.append(command)
            return "chk-1"

        with (
            mock.patch.object(agent_step.taskrun, "stage_refusal", return_value=None),
            mock.patch.object(agent_step.agent_check, "start", side_effect=fake_start),
            mock.patch.object(
                agent_step.agent_check,
                "wait",
                return_value={
                    "check": "chk-1",
                    "state": "done",
                    "report": {"outcome": "no_defects", "defects": 0},
                    "error": None,
                },
            ),
        ):
            step.verify(plan=plan_dir, review=False)
        self.assertIn("--plan", captured[0])
        self.assertIn(str(plan_dir.resolve()), captured[0])


class VerifyPlanAndFileTypeTests(unittest.TestCase):
    def setUp(self):
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "repo"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "shipping.py").write_text(
            "def shipping_fee(cents: int) -> int:\n    return 499\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tests" / "test_shipping.py").write_text(
            "import unittest\n\nfrom shipping import shipping_fee\n\n\n"
            "class ShippingTests(unittest.TestCase):\n"
            "    def test_fifty_dollar_order_pays_standard_fee(self):\n"
            "        self.assertEqual(shipping_fee(5000), 499)\n\n"
            "    def test_small_order_pays_standard_fee(self):\n"
            "        self.assertEqual(shipping_fee(1000), 499)\n",
            encoding="utf-8",
        )
        (self.root / "README.md").write_text("# Shipping\n\nStandard fee is $4.99.\n", encoding="utf-8")
        _git(self.root, "init", "-q")
        _git(self.root, "add", "-A")
        _git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.base_sha = _git(self.root, "rev-parse", "HEAD")

    def _superseded_contract(self) -> dict:
        contract = fixture_body()
        contract["intended_outcome"] = "Orders of $50 or more ship free."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "$50 orders ship free",
                "verification_method": "test: test_fifty_dollar_order_ships_free",
                "human_review": False,
                "supersedes": [{"file": "tests/test_shipping.py", "test": "test_fifty_dollar_order_pays_standard_fee"}],
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        return contract

    def test_bugfix_superseded_test_fails_without_plan_and_passes_with_approved_plan(self):
        # Capture the plan-only runs at base BEFORE editing the checkout, matching real usage.
        draft_run = self.tmp / "draft-run"
        _make_approved_run(
            draft_run, self._superseded_contract(), workspace=self.root, approved=False, base_commit=self.base_sha
        )
        approved_run = self.tmp / "approved-run"
        _make_approved_run(
            approved_run, self._superseded_contract(), workspace=self.root, approved=True, base_commit=self.base_sha
        )

        # Fix shipping.py and replace the old $50 test with the new one.
        (self.root / "shipping.py").write_text(
            "def shipping_fee(cents: int) -> int:\n    return 0 if cents >= 5000 else 499\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_shipping.py").write_text(
            "import unittest\n\nfrom shipping import shipping_fee\n\n\n"
            "class ShippingTests(unittest.TestCase):\n"
            "    def test_fifty_dollar_order_ships_free(self):\n"
            "        self.assertEqual(shipping_fee(5000), 0)\n\n"
            "    def test_small_order_pays_standard_fee(self):\n"
            "        self.assertEqual(shipping_fee(1000), 499)\n",
            encoding="utf-8",
        )

        # Without --plan, replacing an original test fails lost_tests.
        code_no_plan, out_no_plan, _ = _run_verify_cli(self.root, "--no-review", "--json")
        rep_no_plan = json.loads(out_no_plan)
        self.assertEqual(1, code_no_plan)
        self.assertTrue(rep_no_plan["lost_tests"])

        # Unapproved draft plan is refused (exit 2).
        code_draft, out_draft, _ = _run_verify_cli(self.root, "--plan", str(draft_run), "--no-review", "--json")
        self.assertEqual(2, code_draft)
        self.assertIn("not approved", json.loads(out_draft)["error"])

        # Approved run honors supersedes cleanly through autocode_verify_judgment.py.
        code_ok, out_ok, _ = _run_verify_cli(self.root, "--plan", str(approved_run), "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertEqual(0, rep_ok["defects"])
        self.assertEqual([], rep_ok["lost_tests"])
        self.assertEqual([], rep_ok["other_failures"])
        self.assertEqual("no_defects_tests_only", rep_ok["outcome"])
        self.assertTrue(any("test_fifty_dollar_order_ships_free" in t for t in rep_ok["proven_by"]))
        self.assertEqual(1, len(rep_ok["plan"]["superseded"]))

        # Self-signed exported plan Markdown files MUST be refused (exit 2) — only a saved run directory
        # or its state.json can prove an authenticated user approval event for supersedes/guard waivers.
        export_path = self.tmp / "PLAN.md"
        exported_text = plan_file.export(self._superseded_contract(), revision=1, approved=True)
        export_path.write_text(exported_text, encoding="utf-8")
        code_exp, out_exp, _ = _run_verify_cli(self.root, "--plan", str(export_path), "--no-review", "--json")
        self.assertEqual(2, code_exp)
        self.assertIn("self-signed", json.loads(out_exp)["error"])

        # Direct state.json path inside an approved run directory works identically to the run directory.
        code_state, out_state, _ = _run_verify_cli(
            self.root, "--plan", str(approved_run / "state.json"), "--no-review", "--json"
        )
        rep_state = json.loads(out_state)
        self.assertEqual(0, code_state, rep_state)
        self.assertEqual(0, rep_state["defects"])
        self.assertEqual([], rep_state["lost_tests"])

        # Arbitrary non-state .json filename MUST be refused (exit 2), even with copied state.json contents.
        forged_json = self.tmp / "forged-plan.json"
        forged_json.write_text((approved_run / "state.json").read_text(encoding="utf-8"), encoding="utf-8")
        code_forged, out_forged, _ = _run_verify_cli(self.root, "--plan", str(forged_json), "--no-review", "--json")
        self.assertEqual(2, code_forged)
        self.assertIn("self-signed", json.loads(out_forged)["error"])

        # Symlinked state.json, symlinked run dir, and symlinked parent/state.json MUST all be refused (exit 2).
        sym_run = self.tmp / "sym-run"
        sym_run.mkdir(parents=True, exist_ok=True)
        (sym_run / "state.json").symlink_to(approved_run / "state.json")
        sym_dir = self.tmp / "sym-dir"
        sym_dir.symlink_to(approved_run, target_is_directory=True)
        for sym_target in (sym_run / "state.json", sym_dir, sym_dir / "state.json"):
            code_sym, out_sym, _ = _run_verify_cli(self.root, "--plan", str(sym_target), "--no-review", "--json")
            self.assertEqual(2, code_sym)
            self.assertIn("symlink", json.loads(out_sym)["error"].lower())

        # Unapproved deletion of another original test STILL fails even with --plan.
        (self.root / "tests" / "test_shipping.py").write_text(
            "import unittest\n\nfrom shipping import shipping_fee\n\n\n"
            "class ShippingTests(unittest.TestCase):\n"
            "    def test_fifty_dollar_order_ships_free(self):\n"
            "        self.assertEqual(shipping_fee(5000), 0)\n",
            encoding="utf-8",
        )
        code_bad, out_bad, _ = _run_verify_cli(self.root, "--plan", str(approved_run), "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad)
        self.assertTrue(any("test_small_order_pays_standard_fee" in t for t in rep_bad["lost_tests"]))

    def test_guard_only_behavior_preserving_refactor_passes_without_fake_failing_test(self):
        # Behavior-preserving refactor of shipping.py (no behavior change, existing tests stay green).
        (self.root / "shipping.py").write_text(
            "STANDARD_FEE_CENTS = 499\n\n\ndef shipping_fee(cents: int) -> int:\n    return STANDARD_FEE_CENTS\n",
            encoding="utf-8",
        )
        contract = fixture_body()
        contract["intended_outcome"] = "Extract STANDARD_FEE_CENTS constant without changing behavior."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Standard shipping fee stays $4.99",
                "verification_method": "guard: test_small_order_pays_standard_fee",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        approved_run = self.tmp / "refactor-run"
        _make_approved_run(approved_run, contract, workspace=self.root, approved=True, base_commit=self.base_sha)
        code, out, _ = _run_verify_cli(self.root, "--plan", str(approved_run), "--no-review", "--json")
        report = json.loads(out)
        self.assertEqual(0, code, report)
        self.assertEqual(0, report["defects"])
        self.assertFalse(report["untested"])
        self.assertEqual("shown", report["test_outcome"])
        self.assertEqual("no_defects_tests_only", report["outcome"])
        self.assertTrue(any("test_small_order_pays_standard_fee" in t for t in report["preserved_by"]))

    def test_doc_only_diff_routes_to_review_without_demanding_fake_code_tests(self):
        (self.root / "README.md").write_text("# Shipping\n\nStandard fee is $4.99 (updated docs).\n", encoding="utf-8")

        def approving_reviewer(workspace, base, tests, evidence, **kwargs):
            return {
                "producer": "claude",
                "producer_known_by": "--producer",
                "reviewer": "Codex",
                "provider": "codex",
                "model": "gpt-6.2-sol",
                "independent": True,
                "verdict": "approve",
                "summary": "Documentation update is accurate.",
                "findings": [],
                "blocking": 0,
                "unverified": [],
            }

        report = change_check.check(self.root, review=True, producer="claude", reviewer=approving_reviewer)
        self.assertTrue(report["doc_only"])
        self.assertIsNotNone(report["test_command"])
        self.assertEqual("not_applicable", report["test_outcome"])
        self.assertFalse(report["untested"])
        self.assertEqual([], report["gaps"])
        self.assertEqual("no_defects", report["outcome"])
        self.assertIn("No defects found by the review.", change_check.render(report))

        # With --no-review on a doc-only diff, no test proves the prose and no review ran -> not_checked.
        no_review = change_check.check(self.root, review=False)
        self.assertEqual("not_checked", no_review["outcome"])

    def test_doc_only_diff_still_runs_project_tests_and_catches_broken_doctest(self):
        """GLM 5.4 Track A2 audit: a docs-only diff that breaks a project's own doc/doctest suite MUST fail verify."""
        repo = self.tmp / "doctest-repo"
        (repo / "tests").mkdir(parents=True)
        (repo / "README.md").write_text("# Demo\n\nEXPECTED_EXAMPLE = 42\n", encoding="utf-8")
        (repo / "tests" / "test_readme_examples.py").write_text(
            "from pathlib import Path\nimport unittest\n\n"
            "class ReadmeTests(unittest.TestCase):\n"
            "    def test_readme_example(self):\n"
            "        self.assertIn('EXPECTED_EXAMPLE = 42', Path('README.md').read_text(encoding='utf-8'))\n",
            encoding="utf-8",
        )
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")

        # Breaking README.md while touching no code files must still run unittest and catch the regression!
        (repo / "README.md").write_text("# Demo\n\nEXPECTED_EXAMPLE = 99\n", encoding="utf-8")
        code_bad, out_bad, _ = _run_verify_cli(repo, "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad, rep_bad)
        self.assertEqual("defects", rep_bad["test_outcome"])
        self.assertTrue(any("test_readme_example" in r for r in rep_bad["regressions"]), rep_bad)

        # Updating README.md while keeping EXPECTED_EXAMPLE = 42 passes with 0 defects and no fake-test gap.
        (repo / "README.md").write_text("# Demo\n\nMore prose.\n\nEXPECTED_EXAMPLE = 42\n", encoding="utf-8")
        code_ok, out_ok, _ = _run_verify_cli(repo, "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertTrue(rep_ok.get("doc_only"))
        self.assertEqual("not_applicable", rep_ok["test_outcome"])
        self.assertFalse(rep_ok["untested"])

    def test_mixed_code_and_doc_diff_runs_tests_and_passes_plan_to_reviewer(self):
        approved_run = self.tmp / "mixed-run"
        _make_approved_run(
            approved_run, self._superseded_contract(), workspace=self.root, approved=True, base_commit=self.base_sha
        )
        (self.root / "shipping.py").write_text(
            "def shipping_fee(cents: int) -> int:\n    return 0 if cents >= 5000 else 499\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_shipping.py").write_text(
            "import unittest\n\nfrom shipping import shipping_fee\n\n\n"
            "class ShippingTests(unittest.TestCase):\n"
            "    def test_fifty_dollar_order_ships_free(self):\n"
            "        self.assertEqual(shipping_fee(5000), 0)\n\n"
            "    def test_small_order_pays_standard_fee(self):\n"
            "        self.assertEqual(shipping_fee(1000), 499)\n",
            encoding="utf-8",
        )
        (self.root / "README.md").write_text("# Shipping\n\nOrders >= $50 ship free.\n", encoding="utf-8")
        seen_prompts: list[str] = []

        def capturing_reviewer(workspace, base, tests, evidence, **kwargs):
            seen_prompts.append(
                change_review.prompt(
                    tests,
                    base,
                    "diff",
                    False,
                    goal=kwargs.get("goal"),
                    plan_context=kwargs.get("plan_context"),
                )
            )
            return {
                "producer": "claude",
                "producer_known_by": "--producer",
                "reviewer": "Codex",
                "provider": "codex",
                "model": "gpt-6.2-sol",
                "independent": True,
                "verdict": "approve",
                "summary": "Code and docs match the approved plan.",
                "findings": [],
                "blocking": 0,
                "unverified": [],
            }

        report = change_check.check(
            self.root,
            plan=approved_run,
            producer="claude",
            review=True,
            reviewer=capturing_reviewer,
        )
        self.assertFalse(report.get("doc_only", False))
        self.assertEqual(0, report["defects"])
        self.assertEqual("no_defects", report["outcome"])
        self.assertEqual("shown", report["test_outcome"])
        self.assertIn("## Approved Plan", seen_prompts[0])
        self.assertIn("test_fifty_dollar_order_pays_standard_fee", seen_prompts[0])
        self.assertEqual(
            "mixed", verify_plan.classify_diff({"shipping.py": "modified", "README.md": "modified"})["kind"]
        )

    def test_verify_plan_adversarial_broken_refactor_missing_guard_and_mixed_guard(self):
        # 1. Broken refactor under guard: must fail with regressions.
        (self.root / "shipping.py").write_text(
            "def shipping_fee(cents: int) -> int:\n    return 500\n", encoding="utf-8"
        )
        guard_contract = fixture_body()
        guard_contract["intended_outcome"] = "Refactor shipping fee cleanly."
        guard_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Standard fee preserved",
                "verification_method": "guard: test_small_order_pays_standard_fee",
                "human_review": False,
            }
        ]
        guard_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        guard_run = self.tmp / "broken-refactor-run"
        _make_approved_run(guard_run, guard_contract, workspace=self.root, approved=True, base_commit=self.base_sha)
        code, out, _ = _run_verify_cli(self.root, "--plan", str(guard_run), "--no-review", "--json")
        rep = json.loads(out)
        self.assertEqual(1, code)
        self.assertTrue(rep["regressions"])
        self.assertFalse(rep.get("preserved_by"))

        # 2. Valid refactor but nonexistent named guard test -> must fail naming the missing guard.
        (self.root / "shipping.py").write_text(
            "STANDARD = 499\n\ndef shipping_fee(cents: int) -> int:\n    return STANDARD\n", encoding="utf-8"
        )
        missing_contract = fixture_body()
        missing_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Nonexistent guard",
                "verification_method": "guard: test_does_not_exist",
                "human_review": False,
            }
        ]
        missing_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        missing_run = self.tmp / "missing-guard-run"
        _make_approved_run(missing_run, missing_contract, workspace=self.root, approved=True, base_commit=self.base_sha)
        code_m, out_m, _ = _run_verify_cli(self.root, "--plan", str(missing_run), "--no-review", "--json")
        rep_m = json.loads(out_m)
        self.assertEqual(1, code_m)
        self.assertTrue(any("test_does_not_exist" in msg for msg in rep_m["other_failures"]))

        # 3. Mixed test: + missing guard: plan (guard_only=False) must STILL fail on missing named guard!
        mixed_contract = fixture_body()
        mixed_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "New test",
                "verification_method": "test: test_small_order_pays_standard_fee",
                "human_review": False,
            },
            {
                "id": "AC2",
                "criterion": "Missing invariant guard",
                "verification_method": "guard: test_missing_invariant",
                "human_review": False,
            },
        ]
        mixed_contract["milestones"][0]["acceptance_criteria"] = ["AC1", "AC2"]
        mixed_run = self.tmp / "mixed-guard-run"
        _make_approved_run(mixed_run, mixed_contract, workspace=self.root, approved=True, base_commit=self.base_sha)
        code_x, out_x, _ = _run_verify_cli(self.root, "--plan", str(mixed_run), "--no-review", "--json")
        rep_x = json.loads(out_x)
        self.assertEqual(1, code_x)
        self.assertTrue(any("test_missing_invariant" in msg for msg in rep_x["other_failures"]))

    def test_verify_plan_command_guard_auto_runs_and_catches_broken_refactor(self):
        sh_repo = self.tmp / "sh-repo"
        (sh_repo / "tests").mkdir(parents=True)
        (sh_repo / "app.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        (sh_repo / "tests" / "check.sh").write_text(
            '#!/bin/sh\n[ "$(sh app.sh)" = "ok" ]\n',
            encoding="utf-8",
        )
        _git(sh_repo, "init", "-q")
        _git(sh_repo, "add", "-A")
        _git(sh_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(sh_repo, "rev-parse", "HEAD")

        contract = fixture_body()
        contract["intended_outcome"] = "Refactor app.sh without changing stdout."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Shell guard stays green",
                "verification_method": "guard: run `sh tests/check.sh`",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["app.sh", "tests/check.sh"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["app.sh", "tests/check.sh"]
        run_dir = self.tmp / "sh-guard-run"
        _make_approved_run(run_dir, contract, workspace=sh_repo, approved=True, base_commit=base_sha)

        # Valid refactor with NO --test-command passed: verify --plan auto-runs the approved plan guard command!
        (sh_repo / "app.sh").write_text('#!/bin/sh\nMSG=ok\necho "$MSG"\n', encoding="utf-8")
        code_ok, out_ok, _ = _run_verify_cli(sh_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertEqual("plan guard", rep_ok["test_command_source"])
        self.assertEqual(["sh tests/check.sh"], rep_ok["preserved_by"])
        self.assertFalse(rep_ok["untested"])

        # Broken refactor must fail exit code 1.
        (sh_repo / "app.sh").write_text("#!/bin/sh\necho broken\n", encoding="utf-8")
        code_bad, out_bad, _ = _run_verify_cli(sh_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad)
        self.assertGreaterEqual(rep_bad["defects"], 1)

    def test_verify_plan_command_guard_still_runs_when_python_suite_detected(self):
        """R8-P1-4: Approved `guard: run ...` commands execute and fail closed even alongside a passing Python suite."""
        py_repo = self.tmp / "py-and-sh-repo"
        (py_repo / "tests").mkdir(parents=True)
        (py_repo / "app.py").write_text("VALUE = 'ok'\n", encoding="utf-8")
        (py_repo / "tests" / "test_app.py").write_text(
            "import unittest\n\nclass AppTests(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        (py_repo / "tests" / "check.sh").write_text(
            "#!/bin/sh\ntouch .guard-side-effect.tmp\ngrep -q \"VALUE = 'ok'\" app.py\n",
            encoding="utf-8",
        )
        _git(py_repo, "init", "-q")
        _git(py_repo, "add", "-A")
        _git(py_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(py_repo, "rev-parse", "HEAD")

        contract = fixture_body()
        contract["intended_outcome"] = "Refactor app.py while keeping check.sh invariant green."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Shell guard invariant stays green",
                "verification_method": "guard: run `sh tests/check.sh`",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["app.py", "tests/check.sh"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["app.py", "tests/check.sh"]
        run_dir = self.tmp / "py-sh-guard-run"
        _make_approved_run(
            run_dir,
            contract,
            workspace=py_repo,
            approved=True,
            base_commit=base_sha,
            origin="user_cli_edit",
        )

        # Candidate breaks the shell invariant while the detected Python unittest suite STILL passes -> MUST fail!
        (py_repo / "app.py").write_text("VALUE = 'broken'\n", encoding="utf-8")
        code_bad, out_bad, _ = _run_verify_cli(py_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad, rep_bad)
        self.assertGreaterEqual(rep_bad["defects"], 1)
        self.assertTrue(any("sh tests/check.sh" in f for f in rep_bad["other_failures"]), rep_bad)

        # Candidate preserves the shell invariant (and side-effect writes stay inside scratch copy, never live checkout!).
        (py_repo / "app.py").write_text("# comment\nVALUE = 'ok'\n", encoding="utf-8")
        code_ok, out_ok, _ = _run_verify_cli(py_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertEqual(["sh tests/check.sh"], rep_ok["preserved_by"])
        self.assertFalse(rep_ok["untested"])
        self.assertFalse((py_repo / ".guard-side-effect.tmp").exists())

    def test_verify_plan_multi_command_guard_fails_closed_when_first_guard_fails_on_base(self):
        """P1-B & P2-B: No-suite multi-guard plan fails closed if guard 1 fails on base; dependencies link into scratch trees."""
        sh_repo = self.tmp / "sh-multi-guard-repo"
        (sh_repo / "tests").mkdir(parents=True)
        (sh_repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
        (sh_repo / "app.sh").write_text("echo old\n", encoding="utf-8")
        (sh_repo / "tests" / "g1.sh").write_text('#!/bin/sh\n[ "$(sh app.sh)" = "new" ]\n', encoding="utf-8")
        (sh_repo / "tests" / "g2.sh").write_text("#!/bin/sh\ntest -f .venv/marker\n", encoding="utf-8")
        _git(sh_repo, "init", "-q")
        _git(sh_repo, "add", "-A")
        _git(sh_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(sh_repo, "rev-parse", "HEAD")
        # Populate gitignored .venv dependency in workspace (must be linked into base_wt and cand_wt!).
        (sh_repo / ".venv").mkdir()
        (sh_repo / ".venv" / "marker").write_text("ok\n", encoding="utf-8")

        contract = fixture_body()
        contract["intended_outcome"] = "Keep both shell guards green."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Guard 1 stays green",
                "verification_method": "guard: run `sh tests/g1.sh`",
                "human_review": False,
            },
            {
                "id": "AC2",
                "criterion": "Guard 2 stays green using linked .venv",
                "verification_method": "guard: run `sh tests/g2.sh`",
                "human_review": False,
            },
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1", "AC2"]
        contract["milestones"][0]["affected_paths"] = ["app.sh", "tests/g1.sh", "tests/g2.sh"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["app.sh", "tests/g1.sh", "tests/g2.sh"]
        run_dir = self.tmp / "sh-multi-guard-run"
        _make_approved_run(
            run_dir,
            contract,
            workspace=sh_repo,
            approved=True,
            base_commit=base_sha,
            origin="user_cli_edit",
        )

        # g1 fails on base (exit 1) and passes on candidate (exit 0); g2 passes on both via linked .venv.
        # Must STILL fail closed because approved guard 1 did not pass on base!
        (sh_repo / "app.sh").write_text("echo new\n", encoding="utf-8")
        code_bad, out_bad, _ = _run_verify_cli(sh_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad, rep_bad)
        self.assertGreaterEqual(rep_bad["defects"], 1)
        self.assertTrue(any("g1.sh" in f and "base" in f for f in rep_bad["other_failures"]), rep_bad)

        # Also verify P2-B directly: run_guard_commands passes g2.sh on both base and candidate with linked .venv!
        from tools import autocode_verify_plan as vp

        pres, miss = vp.run_guard_commands(sh_repo, base_sha, ("sh tests/g2.sh",), link_dependencies=True)
        self.assertEqual(["sh tests/g2.sh"], pres)
        self.assertEqual([], miss)

    def test_run_guard_commands_symlink_containment_git_symmetry_and_tracked_dep_children(self):
        """Run #10 fixes: absolute in-workspace symlinks cannot escape cand_wt, git guards pass symmetrically, and tracked venv/ still links ignored children."""
        import os as _os

        from tools import autocode_verify_plan as vp

        repo = self.tmp / "guard-containment-repo"
        (repo / "venv").mkdir(parents=True)
        (repo / ".gitignore").write_text("venv/bin/\n", encoding="utf-8")
        (repo / "fixture.json").write_text('{"v": 1}\n', encoding="utf-8")
        (repo / "abs_link").write_text("base\n", encoding="utf-8")
        (repo / "venv" / "README.md").write_text("tracked doc\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        # Ignored venv/bin/tool alongside tracked venv/README.md (P2-3).
        (repo / "venv" / "bin").mkdir(parents=True)
        (repo / "venv" / "bin" / "tool").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (repo / "venv" / "bin" / "tool").chmod(0o755)

        # Replace abs_link in live checkout with an uncommitted absolute symlink pointing to live fixture.json.
        (repo / "abs_link").unlink()
        _os.symlink(str((repo / "fixture.json").resolve()), repo / "abs_link")

        pres, miss = vp.run_guard_commands(
            repo,
            base_sha,
            (
                "printf '{}' > abs_link",
                "git ls-files --error-unmatch fixture.json",
                "test -x venv/bin/tool && test -f venv/README.md",
            ),
            link_dependencies=True,
        )
        self.assertEqual([], miss)
        self.assertEqual(3, len(pres))
        # Live fixture.json MUST remain untouched!
        self.assertEqual('{"v": 1}\n', (repo / "fixture.json").read_text(encoding="utf-8"))

    def test_run_guard_commands_run11_containment_and_index_fidelity(self):
        """Run #11 fixes: overlay symlink ancestors, dep-path symlink escapes, sole-guard containment, staged deletions, and nested tracked dep dirs."""
        import os as _os

        from tools import autocode_verify_plan as vp

        # 1. P1-guard-overlay-write-through (both external live target and dangling target) + P1-dependencies-reopen-symlink-escape + P2 nested dep merge + P1-guard-index-false-pass!
        ext_dir = self.tmp / "external_target"
        ext_dir.mkdir()
        repo = self.tmp / "guard-run11-repo"
        (repo / "venv" / "lib").mkdir(parents=True)
        (repo / ".gitignore").write_text("venv/bin/\nvenv/lib/mod.py\nignored_dir/\n", encoding="utf-8")
        (repo / "fixture.json").write_text('{"v": 1}\n', encoding="utf-8")
        (repo / "venv" / "lib" / "README.md").write_text("nested tracked doc\n", encoding="utf-8")
        _os.symlink(str(ext_dir.resolve()), repo / "dir_link")
        _os.symlink("ignored_dir", repo / "dangling_link")
        _os.symlink("venv/bin/tool", repo / "tool_link")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        # Ignored venv/bin/tool and nested venv/lib/mod.py on disk.
        (repo / "venv" / "bin").mkdir(parents=True)
        (repo / "venv" / "bin" / "tool").write_text("ORIGINAL_TOOL\n", encoding="utf-8")
        (repo / "venv" / "bin" / "tool").chmod(0o755)
        (repo / "venv" / "lib" / "mod.py").write_text("X = 1\n", encoding="utf-8")

        # Replace tracked dir_link and dangling_link with real directories containing payload files.
        (repo / "dir_link").unlink()
        (repo / "dir_link").mkdir()
        (repo / "dir_link" / "payload.txt").write_text("payload\n", encoding="utf-8")
        (repo / "dangling_link").unlink()
        (repo / "dangling_link").mkdir()
        (repo / "dangling_link" / "dangling_payload.txt").write_text("dangling\n", encoding="utf-8")

        # Stage deletion of fixture.json (git rm fixture.json) so cand_wt index MUST drop fixture.json!
        _git(repo, "rm", "-q", "fixture.json")

        pres, miss = vp.run_guard_commands(
            repo,
            base_sha,
            (
                "printf 'CLOBBERED' > tool_link",
                "test -f venv/lib/mod.py && test -f venv/lib/README.md",
                "git ls-files --error-unmatch fixture.json",
            ),
            link_dependencies=True,
        )
        # External dir must NOT receive payload.txt; live venv/bin/tool must NOT be clobbered!
        self.assertFalse((ext_dir / "payload.txt").exists())
        self.assertEqual("ORIGINAL_TOOL\n", (repo / "venv" / "bin" / "tool").read_text(encoding="utf-8"))
        # Nested dep merge (venv/lib/mod.py + README.md) and contained tool_link write both pass.
        self.assertIn("test -f venv/lib/mod.py && test -f venv/lib/README.md", pres)
        self.assertIn("printf 'CLOBBERED' > tool_link", pres)
        # Staged deletion of fixture.json MUST cause `git ls-files --error-unmatch fixture.json` to FAIL!
        self.assertTrue(any("git ls-files --error-unmatch fixture.json" in m for m in miss), (pres, miss))

        # 2. P1-first-guard-bypasses-containment: sole plan guard on no-suite repo stays contained via autocode verify --plan!
        sh_repo = self.tmp / "sole-guard-containment"
        sh_repo.mkdir()
        (sh_repo / "fixture.json").write_text('{"v": 1}\n', encoding="utf-8")
        (sh_repo / "abs_link").write_text("base\n", encoding="utf-8")
        _git(sh_repo, "init", "-q")
        _git(sh_repo, "add", "-A")
        _git(sh_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        sh_base = _git(sh_repo, "rev-parse", "HEAD")

        contract = fixture_body()
        contract["intended_outcome"] = "Keep sole guard contained."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Sole guard writes safely inside scratch tree",
                "verification_method": "guard: run `printf '{}' > abs_link`",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["abs_link", "fixture.json"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["abs_link", "fixture.json"]
        run_dir = self.tmp / "sole-guard-run"
        _make_approved_run(
            run_dir,
            contract,
            workspace=sh_repo,
            approved=True,
            base_commit=sh_base,
            origin="user_cli_edit",
        )
        (sh_repo / "abs_link").unlink()
        _os.symlink(str((sh_repo / "fixture.json").resolve()), sh_repo / "abs_link")

        code_ok, out_ok, _ = _run_verify_cli(sh_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertEqual("plan guard", rep_ok["test_command_source"])
        self.assertEqual(["printf '{}' > abs_link"], rep_ok["preserved_by"])
        # Live fixture.json MUST remain untouched!
        self.assertEqual('{"v": 1}\n', (sh_repo / "fixture.json").read_text(encoding="utf-8"))

    def test_verify_plan_config_json_not_doc_only_and_committed_branch_auto_base(self):
        # Config JSON edit must NOT be treated as doc_only; the test suite must still run.
        (self.root / "config.json").write_text('{"fee": 499}\n', encoding="utf-8")
        code_cfg, out_cfg, _ = _run_verify_cli(self.root, "--no-review", "--json")
        rep_cfg = json.loads(out_cfg)
        self.assertEqual(0, code_cfg, rep_cfg)
        self.assertFalse(rep_cfg.get("doc_only", False))
        self.assertTrue(rep_cfg["test_command"])
        (self.root / "config.json").unlink()

        # Committed branch change: without --plan -> nothing_to_check; with --plan -> auto-uses plan base_commit!
        approved_run = self.tmp / "branch-run"
        _make_approved_run(
            approved_run, self._superseded_contract(), workspace=self.root, approved=True, base_commit=self.base_sha
        )
        (self.root / "shipping.py").write_text(
            "def shipping_fee(cents: int) -> int:\n    return 0 if cents >= 5000 else 499\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_shipping.py").write_text(
            "import unittest\n\nfrom shipping import shipping_fee\n\n\n"
            "class ShippingTests(unittest.TestCase):\n"
            "    def test_fifty_dollar_order_ships_free(self):\n"
            "        self.assertEqual(shipping_fee(5000), 0)\n\n"
            "    def test_small_order_pays_standard_fee(self):\n"
            "        self.assertEqual(shipping_fee(1000), 499)\n",
            encoding="utf-8",
        )
        _git(self.root, "add", "-A")
        _git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "implement free shipping")

        code_no_plan, out_no_plan, _ = _run_verify_cli(self.root, "--no-review", "--json")
        self.assertEqual(0, code_no_plan)
        self.assertTrue(json.loads(out_no_plan)["nothing_to_check"])

        code_plan, out_plan, _ = _run_verify_cli(self.root, "--plan", str(approved_run), "--no-review", "--json")
        rep_plan = json.loads(out_plan)
        self.assertEqual(0, code_plan, rep_plan)
        self.assertFalse(rep_plan["nothing_to_check"])
        self.assertEqual(0, rep_plan["defects"])
        self.assertTrue(any("test_fifty_dollar_order_ships_free" in t for t in rep_plan["proven_by"]))

    def test_verify_plan_go_superseded_and_unapproved_deletion(self):
        if not shutil.which("go"):
            self.skipTest("go binary not installed")
        go_repo = self.tmp / "go-shop"
        go_repo.mkdir()
        (go_repo / "go.mod").write_text("module example.com/shop\n\ngo 1.21\n", encoding="utf-8")
        (go_repo / "shipping.go").write_text(
            "package shop\n\nfunc ShippingFee(cents int) int {\n\treturn 499\n}\n", encoding="utf-8"
        )
        (go_repo / "shipping_test.go").write_text(
            'package shop\n\nimport "testing"\n\n'
            'func TestFiftyDollarPaysFee(t *testing.T) {\n\tif ShippingFee(5000) != 499 { t.Fatal("want 499") }\n}\n'
            'func TestSmallOrderPaysFee(t *testing.T) {\n\tif ShippingFee(1000) != 499 { t.Fatal("want 499") }\n}\n',
            encoding="utf-8",
        )
        _git(go_repo, "init", "-q")
        _git(go_repo, "add", "-A")
        _git(go_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(go_repo, "rev-parse", "HEAD")

        contract = fixture_body()
        contract["intended_outcome"] = "Go orders >= $50 ship free."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "$50 orders ship free",
                "verification_method": "test: TestFiftyDollarShipsFree",
                "human_review": False,
                "supersedes": [{"file": "shipping_test.go", "test": "TestFiftyDollarPaysFee"}],
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["shipping.go", "shipping_test.go"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["shipping.go", "shipping_test.go"]
        run_dir = self.tmp / "go-plan-run"
        _make_approved_run(run_dir, contract, workspace=go_repo, approved=True, base_commit=base_sha)

        (go_repo / "shipping.go").write_text(
            "package shop\n\nfunc ShippingFee(cents int) int {\n\tif cents >= 5000 { return 0 }\n\treturn 499\n}\n",
            encoding="utf-8",
        )
        (go_repo / "shipping_test.go").write_text(
            'package shop\n\nimport "testing"\n\n'
            'func TestFiftyDollarShipsFree(t *testing.T) {\n\tif ShippingFee(5000) != 0 { t.Fatal("want 0") }\n}\n'
            'func TestSmallOrderPaysFee(t *testing.T) {\n\tif ShippingFee(1000) != 499 { t.Fatal("want 499") }\n}\n',
            encoding="utf-8",
        )
        code_no_plan, out_no_plan, _ = _run_verify_cli(go_repo, "--no-review", "--json")
        self.assertEqual(1, code_no_plan)
        self.assertTrue(any("TestFiftyDollarPaysFee" in t for t in json.loads(out_no_plan)["lost_tests"]))

        code_plan, out_plan, _ = _run_verify_cli(go_repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_plan = json.loads(out_plan)
        self.assertEqual(0, code_plan, rep_plan)
        self.assertEqual([], rep_plan["lost_tests"])
        self.assertTrue(any("TestFiftyDollarShipsFree" in t for t in rep_plan["proven_by"]))

        # Unapproved deletion of TestSmallOrderPaysFee must still fail.
        (go_repo / "shipping_test.go").write_text(
            'package shop\n\nimport "testing"\n\n'
            'func TestFiftyDollarShipsFree(t *testing.T) {\n\tif ShippingFee(5000) != 0 { t.Fatal("want 0") }\n}\n',
            encoding="utf-8",
        )
        code_del, out_del, _ = _run_verify_cli(go_repo, "--plan", str(run_dir), "--no-review", "--json")
        self.assertEqual(1, code_del)
        self.assertTrue(any("TestSmallOrderPaysFee" in t for t in json.loads(out_del)["lost_tests"]))

    def test_verify_plan_docs_only_diff_still_runs_approved_command_and_named_guards(self):
        """Run #12 P1-A: docs-only diffs must still execute approved `guard: run ...` and named `guard:` criteria."""
        repo = self.tmp / "docs-guard-repo"
        (repo / "docs").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / "docs" / "guide.md").write_text("# Guide\nREQUIRED_HEADER\n", encoding="utf-8")
        (repo / "tests" / "check_docs.sh").write_text(
            "#!/bin/sh\ngrep -q 'REQUIRED_HEADER' docs/guide.md\n", encoding="utf-8"
        )
        (repo / "tests" / "test_docs_contract.py").write_text(
            "from pathlib import Path\nimport unittest\n\n"
            "class DocsContractTests(unittest.TestCase):\n"
            "    def test_doc_contract(self):\n"
            "        self.assertIn('REQUIRED_HEADER', Path('docs/guide.md').read_text(encoding='utf-8'))\n",
            encoding="utf-8",
        )
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        # 1. Approved plan with `guard: run sh tests/check_docs.sh` on a docs-only diff.
        cmd_contract = fixture_body()
        cmd_contract["intended_outcome"] = "Update docs/guide.md while preserving REQUIRED_HEADER."
        cmd_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Docs guard stays green",
                "verification_method": "guard: run `sh tests/check_docs.sh`",
                "human_review": False,
            }
        ]
        cmd_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        cmd_contract["milestones"][0]["affected_paths"] = ["docs/guide.md"]
        if isinstance(cmd_contract.get("initial_task"), dict):
            cmd_contract["initial_task"]["affected_paths"] = ["docs/guide.md"]
        cmd_run = self.tmp / "docs-cmd-guard-run"
        _make_approved_run(
            cmd_run, cmd_contract, workspace=repo, approved=True, base_commit=base_sha, origin="user_cli_edit"
        )

        # Breaking the docs guard on a pure .md diff must fail closed (exit 1, defects >= 1)!
        (repo / "docs" / "guide.md").write_text("# Guide\nBROKEN\n", encoding="utf-8")
        code_bad, out_bad, _ = _run_verify_cli(repo, "--plan", str(cmd_run), "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad, rep_bad)
        self.assertGreaterEqual(rep_bad["defects"], 1)
        self.assertEqual("defects", rep_bad["test_outcome"])
        self.assertTrue(any("sh tests/check_docs.sh" in f for f in rep_bad["other_failures"]), rep_bad)

        # Preserving the docs guard on a pure .md diff runs the suite + plan guard and succeeds!
        (repo / "docs" / "guide.md").write_text("# Guide\nREQUIRED_HEADER\nMore prose.\n", encoding="utf-8")
        code_ok, out_ok, _ = _run_verify_cli(repo, "--plan", str(cmd_run), "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertEqual(0, rep_ok["defects"])
        self.assertEqual(["sh tests/check_docs.sh"], rep_ok["preserved_by"])
        self.assertFalse(rep_ok["untested"])
        self.assertEqual("shown", rep_ok["test_outcome"])

        # 2. Approved plan with named `guard: test_doc_contract` on a docs-only diff.
        named_contract = fixture_body()
        named_contract["intended_outcome"] = "Update docs/guide.md while keeping test_doc_contract green."
        named_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Named unit test guard stays green",
                "verification_method": "guard: test_doc_contract",
                "human_review": False,
            }
        ]
        named_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        named_contract["milestones"][0]["affected_paths"] = ["docs/guide.md"]
        if isinstance(named_contract.get("initial_task"), dict):
            named_contract["initial_task"]["affected_paths"] = ["docs/guide.md"]
        named_run = self.tmp / "docs-named-guard-run"
        _make_approved_run(
            named_run, named_contract, workspace=repo, approved=True, base_commit=base_sha, origin="user_cli_edit"
        )

        (repo / "docs" / "guide.md").write_text("# Guide\nMISSING\n", encoding="utf-8")
        code_nbad, out_nbad, _ = _run_verify_cli(repo, "--plan", str(named_run), "--no-review", "--json")
        rep_nbad = json.loads(out_nbad)
        self.assertEqual(1, code_nbad, rep_nbad)
        self.assertGreaterEqual(rep_nbad["defects"], 1)

        (repo / "docs" / "guide.md").write_text("# Guide\nREQUIRED_HEADER\nUpdated.\n", encoding="utf-8")
        code_nok, out_nok, _ = _run_verify_cli(repo, "--plan", str(named_run), "--no-review", "--json")
        rep_nok = json.loads(out_nok)
        self.assertEqual(0, code_nok, rep_nok)
        self.assertTrue(any("test_doc_contract" in t for t in rep_nok.get("preserved_by") or ()), rep_nok)
        self.assertFalse(rep_nok["untested"])
        self.assertEqual("shown", rep_nok["test_outcome"])

        # 3. Docs-only diff with an approved plan that has NO guards still runs the repo suite (catching regressions)
        #    while setting doc_only=True, test_outcome="not_applicable", and untested=False when tests stay green.
        no_guard_contract = fixture_body()
        no_guard_contract["intended_outcome"] = "Pure prose update."
        no_guard_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Prose is accurate",
                "verification_method": "review: docs prose check",
                "human_review": True,
            }
        ]
        no_guard_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        no_guard_contract["milestones"][0]["affected_paths"] = ["docs/guide.md"]
        if isinstance(no_guard_contract.get("initial_task"), dict):
            no_guard_contract["initial_task"]["affected_paths"] = ["docs/guide.md"]
        no_guard_run = self.tmp / "docs-no-guard-run"
        _make_approved_run(
            no_guard_run, no_guard_contract, workspace=repo, approved=True, base_commit=base_sha, origin="user_cli_edit"
        )
        code_ng, out_ng, _ = _run_verify_cli(repo, "--plan", str(no_guard_run), "--no-review", "--json")
        rep_ng = json.loads(out_ng)
        self.assertEqual(0, code_ng, rep_ng)
        self.assertTrue(rep_ng.get("doc_only"))
        self.assertIsNotNone(rep_ng["test_command"])
        self.assertEqual("not_applicable", rep_ng["test_outcome"])
        self.assertFalse(rep_ng["untested"])

    def test_run_guard_commands_index_staged_content_fidelity_and_fail_closed(self):
        """Run #12 P1-B: cand_wt replicates exact staged blobs (MM/AM/AD/D), excludes unsafe staged symlinks, and fails closed on index error."""
        import os as _os
        from unittest import mock

        from tools import autocode_verify_plan as vp

        repo = self.tmp / "guard-index-fidelity-repo"
        repo.mkdir()
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        (repo / "deleted.txt").write_text("gone\n", encoding="utf-8")
        (repo / "safe_target.txt").write_text("target\n", encoding="utf-8")
        _os.symlink("safe_target.txt", repo / "safe_link")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        # Create partially staged workspace: MM, AM, AD, D, safe staged symlink, and unsafe staged symlink.
        (repo / "tracked.txt").write_text("staged-bad\n", encoding="utf-8")
        _git(repo, "add", "tracked.txt")
        (repo / "tracked.txt").write_text("working-ok\n", encoding="utf-8")  # MM

        (repo / "added_mod.txt").write_text("staged-v1\n", encoding="utf-8")
        _git(repo, "add", "added_mod.txt")
        (repo / "added_mod.txt").write_text("working-v2\n", encoding="utf-8")  # AM

        (repo / "added_del.txt").write_text("staged-only\n", encoding="utf-8")
        _git(repo, "add", "added_del.txt")
        (repo / "added_del.txt").unlink()  # AD

        _git(repo, "rm", "-q", "deleted.txt")  # D

        _os.symlink("venv/bin/tool", repo / "unsafe_dep_link")
        _git(repo, "add", "unsafe_dep_link")

        # Guard checking tracked.txt staged blob == base MUST fail on candidate (catches MM staged blob, not stale HEAD!).
        pres, miss = vp.run_guard_commands(
            repo,
            base_sha,
            (
                'test "$(git show :tracked.txt)" = "base"',
                "git ls-files --error-unmatch safe_link",
                "git ls-files --error-unmatch deleted.txt",
            ),
        )
        self.assertIn("git ls-files --error-unmatch safe_link", pres)
        self.assertTrue(any('test "$(git show :tracked.txt)" = "base"' in m for m in miss), (pres, miss))
        self.assertTrue(any("git ls-files --error-unmatch deleted.txt" in m for m in miss), (pres, miss))

        # Verify exact MM/AM/AD/D index vs working-tree separation and unsafe staged symlink exclusion inside cand_wt!
        cand_wt = self.tmp / "direct-cand-wt"
        _git(repo, "worktree", "add", "--detach", "--quiet", str(cand_wt), "HEAD")
        try:
            self.assertTrue(vp._sync_candidate_worktree(repo, cand_wt))
            self.assertEqual("staged-bad", _git(cand_wt, "show", ":tracked.txt"))
            self.assertEqual("working-ok\n", (cand_wt / "tracked.txt").read_text(encoding="utf-8"))
            self.assertEqual("staged-v1", _git(cand_wt, "show", ":added_mod.txt"))
            self.assertEqual("working-v2\n", (cand_wt / "added_mod.txt").read_text(encoding="utf-8"))
            self.assertEqual("staged-only", _git(cand_wt, "show", ":added_del.txt"))
            self.assertFalse((cand_wt / "added_del.txt").exists())
            self.assertEqual("safe_target.txt", _git(cand_wt, "show", ":safe_link"))
            chk_del = subprocess.run(
                ["git", "ls-files", "--error-unmatch", "deleted.txt"], cwd=cand_wt, capture_output=True, check=False
            )
            self.assertNotEqual(0, chk_del.returncode)
            chk_unsafe = subprocess.run(
                ["git", "ls-files", "--error-unmatch", "unsafe_dep_link"], cwd=cand_wt, capture_output=True, check=False
            )
            self.assertNotEqual(0, chk_unsafe.returncode)
            # P2-1 stat-cache refresh: unmodified safe_target.txt must NOT show up as dirty in raw git diff-files.
            diff_files = subprocess.run(
                ["git", "diff-files", "--name-only"], cwd=cand_wt, capture_output=True, text=True, check=True
            ).stdout.splitlines()
            self.assertNotIn("safe_target.txt", diff_files)
            self.assertIn("tracked.txt", diff_files)
        finally:
            _git(repo, "worktree", "remove", "--force", str(cand_wt))

        # Fail closed when index update returns nonzero exit status.
        real_run = subprocess.run

        def failing_update_index(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd[:2] == ["git", "update-index"]:
                return subprocess.CompletedProcess(cmd, 1, b"", b"simulated index error")
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(vp.subprocess, "run", side_effect=failing_update_index):
            pres_err, miss_err = vp.run_guard_commands(repo, base_sha, ("true",))
        self.assertEqual([], pres_err)
        self.assertTrue(any("could not sync candidate scratch worktree" in m for m in miss_err), miss_err)

    def test_verify_plan_index_only_staged_changes_do_not_bypass_guards(self):
        """Run #13 P1-INDEX-ONLY-GUARD-BYPASS: staged-only changes (MM matching base on disk, or git rm --cached) still run plan guards via CLI."""
        from tools import autocode_verify as proof

        repo = self.tmp / "index-only-guard-repo"
        repo.mkdir()
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        (repo / "other.txt").write_text("keep\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        guard_cmd = 'test "$(git show :tracked.txt)" = "base" && git ls-files --error-unmatch other.txt'
        contract = fixture_body()
        contract["intended_outcome"] = "Preserve staged tracked.txt content and tracked other.txt."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Staged index guard stays green",
                "verification_method": f"guard: run `{guard_cmd}`",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["tracked.txt", "other.txt"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["tracked.txt", "other.txt"]
        run_dir = self.tmp / "index-only-guard-run"
        _make_approved_run(
            run_dir, contract, workspace=repo, approved=True, base_commit=base_sha, origin="user_cli_edit"
        )

        # 1. MM where staged blob violates guard while working copy matches base_commit -> proof.observe() is empty!
        (repo / "tracked.txt").write_text("staged-bad\n", encoding="utf-8")
        _git(repo, "add", "tracked.txt")
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        self.assertEqual({}, proof.observe(repo, base_sha)["changes"])

        code_mm, out_mm, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_mm = json.loads(out_mm)
        self.assertEqual(1, code_mm, rep_mm)
        self.assertFalse(rep_mm["nothing_to_check"])
        self.assertGreaterEqual(rep_mm["defects"], 1)
        self.assertIn("tracked.txt", rep_mm["changed_files"])
        self.assertEqual("staged_index", rep_mm["change"].get("snapshot_kind"))
        self.assertTrue(rep_mm["change"].get("index_signature"))
        self.assertEqual(rep_mm["change"]["index_signature"], rep_mm["change"]["snapshot"])
        self.assertTrue(any("git show :tracked.txt" in f for f in rep_mm["other_failures"]), rep_mm)

        # 2. Index-only `git rm --cached other.txt` with file still on disk matching base_commit -> must ALSO fail closed!
        _git(repo, "add", "tracked.txt")
        _git(repo, "rm", "--cached", "-q", "other.txt")
        self.assertEqual({}, proof.observe(repo, base_sha)["changes"])

        code_rm, out_rm, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_rm = json.loads(out_rm)
        self.assertEqual(1, code_rm, rep_rm)
        self.assertFalse(rep_rm["nothing_to_check"])
        self.assertGreaterEqual(rep_rm["defects"], 1)
        self.assertIn("other.txt", rep_rm["changed_files"])

        # 3. Restore index to match base_commit -> clean workspace returns nothing_to_check=True, exit 0.
        _git(repo, "add", "other.txt")
        code_clean, out_clean, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_clean = json.loads(out_clean)
        self.assertEqual(0, code_clean, rep_clean)
        self.assertTrue(rep_clean["nothing_to_check"])

        # 4. Run #21/#22 P1: disk edit removes 'base' while index still has 'base' staged -> working_tree guard
        # MUST inspect disk bytes (both without a suite and with a passing detected suite), failing closed!
        (repo / "tracked.txt").write_text("changed_on_disk\n", encoding="utf-8")
        code_split, out_split, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_split = json.loads(out_split)
        self.assertEqual(1, code_split, rep_split)
        self.assertEqual("working_tree", rep_split["change"]["snapshot_kind"])
        self.assertIn("tracked.txt", rep_split["changed_files"])

        (repo / "test_pass.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        _git(repo, "add", "test_pass.py")
        code_suite_split, out_suite_split, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_suite_split = json.loads(out_suite_split)
        self.assertEqual(1, code_suite_split, rep_suite_split)
        self.assertEqual("working_tree", rep_suite_split["change"]["snapshot_kind"])
        self.assertTrue(str(rep_suite_split.get("test_command_source") or "").startswith("detected:"), rep_suite_split)

        # 5. Astra 6.3 / Run #24 P1: file-reading guard MUST catch a staged-only regression (disk unchanged),
        # and --base HEAD after committing a broken change MUST be refused rather than overriding plan base_commit!
        file_guard_contract = fixture_body()
        file_guard_contract["intended_outcome"] = "Keep tracked.txt content equal to base."
        file_guard_contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "File-based guard stays green",
                "verification_method": "guard: run `grep -qx base tracked.txt`",
                "human_review": False,
            }
        ]
        file_guard_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        file_guard_contract["milestones"][0]["affected_paths"] = ["tracked.txt"]
        if isinstance(file_guard_contract.get("initial_task"), dict):
            file_guard_contract["initial_task"]["affected_paths"] = ["tracked.txt"]
        file_guard_run = self.tmp / "file-guard-staged-run"
        _make_approved_run(
            file_guard_run,
            file_guard_contract,
            workspace=repo,
            approved=True,
            base_commit=base_sha,
            origin="user_cli_edit",
        )
        _git(repo, "reset", "--hard", base_sha)
        (repo / "tracked.txt").write_text("broken_staged\n", encoding="utf-8")
        _git(repo, "add", "tracked.txt")
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        code_file_staged, out_file_staged, _ = _run_verify_cli(
            repo, "--plan", str(file_guard_run), "--no-review", "--json"
        )
        rep_file_staged = json.loads(out_file_staged)
        self.assertEqual(1, code_file_staged, rep_file_staged)
        self.assertEqual("staged_index", rep_file_staged["change"]["snapshot_kind"])

        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "commit broken staged")
        code_base_override, out_base_override, _ = _run_verify_cli(
            repo, "--plan", str(file_guard_run), "--base", "HEAD", "--no-review", "--json"
        )
        self.assertEqual(2, code_base_override, out_base_override)
        self.assertIn("does not match approved plan base_commit", json.loads(out_base_override)["error"])

    def test_run_guard_commands_blocks_dep_parent_traversal_symlink_escape_in_base_and_candidate(self):
        """Run #13 P1-DEPENDENCY-LINK-CONTAINMENT: symlinks traversing `<dep_dir>/..` cannot escape via linked venv/ into live checkout."""
        import os as _os

        from tools import autocode_verify_plan as vp

        repo = self.tmp / "dep-dotdot-escape-repo"
        (repo / "sub").mkdir(parents=True)
        (repo / ".gitignore").write_text("venv/\n", encoding="utf-8")
        (repo / "fixture.json").write_text('{"v": 1}\n', encoding="utf-8")
        _os.symlink("venv/../fixture.json", repo / "escape")
        _os.symlink("../venv/sub/../../fixture.json", repo / "sub" / "deep_escape")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD")

        # Create live ignored venv/sub on disk so linking venv/ would otherwise redirect `venv/..` into live repo!
        (repo / "venv" / "sub").mkdir(parents=True)
        (repo / "venv" / "marker").write_text("ok\n", encoding="utf-8")

        pres, miss = vp.run_guard_commands(
            repo,
            base_sha,
            (
                "printf 'CLOBBERED_BASE_OR_CAND' > escape",
                "printf 'CLOBBERED_DEEP' > sub/deep_escape",
                "git checkout -- escape 2>/dev/null || true; printf 'CLOBBERED_CHECKOUT' > escape",
                "test -f venv/marker",
            ),
            link_dependencies=True,
        )
        self.assertEqual([], miss, (pres, miss))
        self.assertEqual(4, len(pres))
        # Live checkout fixture.json MUST remain 100% untouched across both base_wt and cand_wt!
        self.assertEqual('{"v": 1}\n', (repo / "fixture.json").read_text(encoding="utf-8"))

    def test_mcp_and_configure_requirements_file_and_plan_wiring(self):
        """GLM 5.4 Track A2 audit: cover MCP requirements_file/plan forwarding, configure resume refusal, and dispatch roots parity."""
        from types import SimpleNamespace
        from unittest import mock

        from tools import autocode_configure as configure
        from tools import autocode_mcp as mcp
        from tools import autocode_project_kinds as project_kinds
        from tools.autocode_assignment import advisory_test_edit

        # 1. MCP tool schemas expose requirements_file on start and plan on verify, and forward them cleanly.
        schemas = {tool["name"]: tool["inputSchema"]["properties"] for tool in mcp.TOOLS}
        self.assertIn("requirements_file", schemas["autocode_start"])
        self.assertIn("plan", schemas["autocode_verify"])
        fake_step = mock.MagicMock()
        fake_step.start.return_value = {"status": "ok"}
        fake_step.verify.return_value = {"status": "ok"}
        mcp.HANDLERS["autocode_start"](fake_step, {"brief": "Demo", "requirements_file": "/tmp/reqs.json"})
        self.assertEqual("/tmp/reqs.json", fake_step.start.call_args.kwargs["requirements_file"])
        mcp.HANDLERS["autocode_verify"](fake_step, {"plan": "/tmp/run-dir"})
        self.assertEqual("/tmp/run-dir", fake_step.verify.call_args.kwargs["plan"])

        # 2. Resume refusal when --requirements-file is passed against an already-started run.
        state = {"settings": {}}
        args = SimpleNamespace(requirements_file=str(self.tmp / "reqs.json"))
        with self.assertRaisesRegex(ValueError, "--requirements-file"):
            configure._refuse_new_run_flags(args, state, started=True, single_model=False)

        # 3. Track A3 dispatch roots parity: nested project test like web/test/pager.js is recognized with roots.
        base_files = {"web/package.json": "sha1", "web/src/pager.js": "sha2"}
        cur_files = {**base_files, "web/test/pager.js": "sha3"}
        roots = project_kinds.project_roots(base_files.keys() | cur_files.keys())
        self.assertIn("web", roots)
        self.assertTrue(advisory_test_edit("web/test/pager.js", base_files, cur_files, roots=roots))

    def test_verify_plan_unresolvable_saved_base_commit_fails_closed(self):
        """Regression test for PR #4611 Bug #8: missing saved plan base_commit must raise CheckError, not fall back to HEAD."""
        bad_base_run = self.tmp / "bad-base-run"
        _make_approved_run(
            bad_base_run,
            self._superseded_contract(),
            workspace=self.root,
            approved=True,
            base_commit="deadbeef" * 5,
        )
        with self.assertRaisesRegex(change_check.CheckError, "base_commit"):
            change_check.check(self.root, plan=bad_base_run, review=False)

    def test_run25_staged_only_suite_replay_diff_scoping_and_missing_saved_workspace(self):
        """Run #25 P1-1, P2-2, P2-3: staged-only verify --plan runs detected suites on staged bytes, scopes staged_index_diff, and fails closed on missing saved workspace."""
        # 1. Missing saved workspace in approved plan state.json must fail closed (CheckError).
        from tools import autocode_verify_plan as vp

        missing_ws_run = self.tmp / "missing-ws-run"
        _make_approved_run(
            missing_ws_run,
            self._superseded_contract(),
            workspace=self.root,
            approved=True,
            base_commit=self.base_sha,
        )
        saved_state = json.loads((missing_ws_run / "state.json").read_text(encoding="utf-8"))
        saved_state["workspace"] = str(self.tmp / "nonexistent-git-workspace")
        (missing_ws_run / "state.json").write_text(json.dumps(saved_state), encoding="utf-8")
        with self.assertRaisesRegex(change_check.CheckError, "no longer exists"):
            change_check.check(self.root, plan=missing_ws_run, review=False)

        # 2. Staged-only docs/code regression in a repo WITH a detected test suite AND a command guard:
        #    detected suite MUST run against materialized staged bytes (never skipped and never reading unchanged disk!).
        repo = self.tmp / "run25-staged-suite-repo"
        (repo / "docs").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / "docs" / "guide.md").write_text("# Guide\nREQUIRED_TOKEN\n", encoding="utf-8")
        (repo / "other.md").write_text("other\n", encoding="utf-8")
        (repo / "tests" / "test_docs.py").write_text(
            "import pathlib, unittest\n\n"
            "class DocTest(unittest.TestCase):\n"
            "    def test_guide_token(self):\n"
            "        text = (pathlib.Path(__file__).resolve().parents[1] / 'docs' / 'guide.md').read_text(encoding='utf-8')\n"
            "        self.assertIn('REQUIRED_TOKEN', text)\n",
            encoding="utf-8",
        )
        _git(repo, "init", "-q")
        _git(repo, "add", ".")
        _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "base")
        base_sha = _git(repo, "rev-parse", "HEAD").strip()

        contract = fixture_body()
        contract["intended_outcome"] = "Update docs/guide.md while keeping doc tests and command guard green."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Trivial guard passes while suite guards REQUIRED_TOKEN",
                "verification_method": "guard: run `test -f docs/guide.md`",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["docs/guide.md"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["docs/guide.md"]
        run_dir = self.tmp / "run25-staged-suite-run"
        _make_approved_run(
            run_dir, contract, workspace=repo, approved=True, base_commit=base_sha, origin="user_cli_edit"
        )

        # Stage broken guide.md + harmless other.md in index ONLY, then restore disk back to base_sha!
        (repo / "docs" / "guide.md").write_text("# Guide\nBROKEN_NO_TOKEN\n", encoding="utf-8")
        (repo / "other.md").write_text("other-updated\n", encoding="utf-8")
        _git(repo, "add", "docs/guide.md", "other.md")
        (repo / "docs" / "guide.md").write_text("# Guide\nREQUIRED_TOKEN\n", encoding="utf-8")
        (repo / "other.md").write_text("other\n", encoding="utf-8")

        # Scoped staged_index_diff only includes requested path.
        scoped_diff = vp.staged_index_diff(repo, base_sha, files=("docs/guide.md",))
        assert scoped_diff is not None
        self.assertIn("BROKEN_NO_TOKEN", scoped_diff)
        self.assertNotIn("other-updated", scoped_diff)

        # verify --plan must run the detected test suite against staged guide.md and catch the regression!
        code_bad, out_bad, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_bad = json.loads(out_bad)
        self.assertEqual(1, code_bad, rep_bad)
        self.assertEqual("staged_index", rep_bad["change"]["snapshot_kind"])
        self.assertTrue(str(rep_bad.get("test_command_source") or "").startswith("detected:"), rep_bad)
        self.assertGreaterEqual(rep_bad["defects"], 1)
        self.assertEqual([], rep_bad["unverified"])

    def test_issue_4612_git_guard_preserves_approved_base_after_commit(self):
        """#4612-1 (Track A): git diff --exit-code HEAD -- protected.py must compare against approved base A even after committing at B."""
        repo = self.tmp / "git-guard-committed-repo"
        repo.mkdir()
        (repo / "protected.py").write_text("SECRET = 1\n", encoding="utf-8")
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", ".")
        _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "base-A")
        base_a = _git(repo, "rev-parse", "HEAD").strip()

        contract = fixture_body()
        contract["intended_outcome"] = "Update app.py without modifying protected.py."
        contract["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "protected.py matches approved base",
                "verification_method": "guard: run `git diff --exit-code HEAD -- protected.py`",
                "human_review": False,
            }
        ]
        contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
        contract["milestones"][0]["affected_paths"] = ["app.py"]
        if isinstance(contract.get("initial_task"), dict):
            contract["initial_task"]["affected_paths"] = ["app.py"]
        run_dir = self.tmp / "git-guard-committed-run"
        _make_approved_run(run_dir, contract, workspace=repo, approved=True, base_commit=base_a, origin="user_cli_edit")

        # 1. Uncommitted edit to protected.py must fail guard.
        (repo / "protected.py").write_text("SECRET = 2\n", encoding="utf-8")
        code_uncommitted, out_uncommitted, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_uncommitted = json.loads(out_uncommitted)
        self.assertEqual(1, code_uncommitted, rep_uncommitted)
        self.assertGreaterEqual(rep_uncommitted["defects"], 1)

        # 2. Commit the EXACT same breaking bytes at B -> verify --plan against A MUST STILL FAIL!
        _git(repo, "add", "protected.py")
        _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "commit-B")
        code_committed, out_committed, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_committed = json.loads(out_committed)
        self.assertEqual(1, code_committed, rep_committed)
        self.assertGreaterEqual(rep_committed["defects"], 1)

        # 3. Positive control: restore protected.py to A and commit only app.py edit at C -> MUST PASS!
        (repo / "protected.py").write_text("SECRET = 1\n", encoding="utf-8")
        (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(repo, "add", "protected.py", "app.py")
        _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "commit-C")
        code_ok, out_ok, _ = _run_verify_cli(repo, "--plan", str(run_dir), "--no-review", "--json")
        rep_ok = json.loads(out_ok)
        self.assertEqual(0, code_ok, rep_ok)
        self.assertEqual(0, rep_ok["defects"], rep_ok)

    def test_guard_title_keeps_test_prefix(self):
        title = "Tests closing balance"
        body = {"acceptance_criteria": [{"id": "A", "verification_method": "guard: " + title}]}
        with self.subTest("plan"):
            self.assertEqual((title,), verify_plan._extract_criteria(body)[1])
        with self.subTest("fallback"):
            case = verify_plan._guard_case_entries((title,), None)[0][1]
            self.assertEqual(title, case.get("title"))
            self.assertNotIn("test_name", case)

    def test_issue_4612_named_guards_enforce_node_titles_and_rust_selectors(self):
        """#4612-2 (Track A): free-text Node titles and Rust native selectors must be extracted and enforced."""
        # 1. Rust selector extraction & matching (never silently dropped to empty guards!).
        rust_body = fixture_body()
        rust_body["acceptance_criteria"] = [
            {
                "id": "AC1",
                "criterion": "Exact multiple page count preserved",
                "verification_method": "guard: tests::exact_multiple",
                "human_review": False,
            }
        ]
        _criteria, rust_guards, rust_cmds, rust_guard_only = verify_plan._extract_criteria(rust_body)
        self.assertTrue(rust_guard_only)
        self.assertEqual((), rust_cmds)
        self.assertEqual(("tests::exact_multiple",), rust_guards)

        base_cargo = {
            "receipt": {
                "exit_code": 0,
                "results": {"passed": ["tests/pager.rs::tests::unrelated"], "complete": True},
            }
        }
        cand_cargo = {
            "checks": {
                "suite_on_candidate": {
                    "exit_code": 0,
                    "results": {"passed": ["tests/pager.rs::tests::unrelated"], "complete": True},
                }
            }
        }
        preserved_miss, missing_miss = verify_plan.check_guards(base_cargo, cand_cargo, rust_guards, framework="cargo")
        self.assertEqual([], preserved_miss)
        self.assertEqual(1, len(missing_miss))
        self.assertIn("tests::exact_multiple", missing_miss[0])

        base_cargo_ok = {
            "receipt": {
                "exit_code": 0,
                "results": {"passed": ["tests/pager.rs::tests::exact_multiple"], "complete": True},
            }
        }
        cand_cargo_ok = {
            "checks": {
                "suite_on_candidate": {
                    "exit_code": 0,
                    "results": {"passed": ["tests/pager.rs::tests::exact_multiple"], "complete": True},
                }
            }
        }
        preserved_ok, missing_ok = verify_plan.check_guards(
            base_cargo_ok, cand_cargo_ok, rust_guards, framework="cargo"
        )
        self.assertEqual([], missing_ok)
        self.assertEqual(["tests/pager.rs::tests::exact_multiple"], preserved_ok)

        # 2. End-to-end Node suite with only 'unrelated example' MUST FAIL guard: Tests a partial last page!
        if shutil.which("node"):
            node_repo = self.tmp / "node-named-guard-repo"
            (node_repo / "test").mkdir(parents=True)
            (node_repo / "package.json").write_text(
                '{"name": "pager", "private": true, "scripts": {"test": "node --test test/*.test.js"}}\n',
                encoding="utf-8",
            )
            (node_repo / "pager.js").write_text("exports.pages = (n, size) => Math.ceil(n / size);\n", encoding="utf-8")
            (node_repo / "test" / "pager.test.js").write_text(
                "const test = require('node:test');\n"
                "const assert = require('node:assert');\n"
                "test('unrelated example', () => { assert.strictEqual(1, 1); });\n",
                encoding="utf-8",
            )
            _git(node_repo, "init", "-q")
            _git(node_repo, "add", ".")
            _git(node_repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "base")
            node_base = _git(node_repo, "rev-parse", "HEAD").strip()

            node_contract = fixture_body()
            node_contract["intended_outcome"] = "Refactor pager without changing behavior."
            node_contract["acceptance_criteria"] = [
                {
                    "id": "AC1",
                    "criterion": "Partial last page count preserved",
                    "verification_method": "guard: Tests a partial last page",
                    "human_review": False,
                }
            ]
            node_contract["milestones"][0]["acceptance_criteria"] = ["AC1"]
            node_contract["milestones"][0]["affected_paths"] = ["pager.js"]
            if isinstance(node_contract.get("initial_task"), dict):
                node_contract["initial_task"]["affected_paths"] = ["pager.js"]
            node_run = self.tmp / "node-named-guard-run"
            _make_approved_run(
                node_run,
                node_contract,
                workspace=node_repo,
                approved=True,
                base_commit=node_base,
                origin="user_cli_edit",
            )

            # Refactor pager.js -> missing guard MUST FAIL!
            (node_repo / "pager.js").write_text(
                "exports.pages = (n, size) => Math.floor((n + size - 1) / size);\n", encoding="utf-8"
            )
            code_miss, out_miss, _ = _run_verify_cli(node_repo, "--plan", str(node_run), "--no-review", "--json")
            rep_miss = json.loads(out_miss)
            self.assertEqual(1, code_miss, rep_miss)
            self.assertGreaterEqual(rep_miss["defects"], 1, rep_miss)
            self.assertTrue(
                any("Tests a partial last page" in msg for msg in rep_miss["other_failures"]),
                rep_miss,
            )

            # Positive control: when 'Tests a partial last page' actually exists on base and candidate -> PASSES!
            (node_repo / "pager.js").write_text("exports.pages = (n, size) => Math.ceil(n / size);\n", encoding="utf-8")
            (node_repo / "test" / "pager.test.js").write_text(
                "const test = require('node:test');\n"
                "const assert = require('node:assert');\n"
                "const { pages } = require('../pager');\n"
                "test('unrelated example', () => { assert.strictEqual(1, 1); });\n"
                "test('Tests a partial last page', () => { assert.strictEqual(pages(5, 2), 3); });\n",
                encoding="utf-8",
            )
            _git(node_repo, "add", ".")
            _git(node_repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "with-guard")
            node_base2 = _git(node_repo, "rev-parse", "HEAD").strip()
            node_run2 = self.tmp / "node-named-guard-run2"
            _make_approved_run(
                node_run2,
                node_contract,
                workspace=node_repo,
                approved=True,
                base_commit=node_base2,
                origin="user_cli_edit",
            )
            (node_repo / "pager.js").write_text(
                "exports.pages = (n, size) => Math.floor((n + size - 1) / size);\n", encoding="utf-8"
            )
            code_pass, out_pass, _ = _run_verify_cli(node_repo, "--plan", str(node_run2), "--no-review", "--json")
            rep_pass = json.loads(out_pass)
            self.assertEqual(0, code_pass, rep_pass)
            self.assertEqual(0, rep_pass["defects"], rep_pass)
            self.assertTrue(
                any("Tests a partial last page" in tid for tid in rep_pass.get("preserved_by") or ()),
                rep_pass,
            )


if __name__ == "__main__":
    unittest.main()
