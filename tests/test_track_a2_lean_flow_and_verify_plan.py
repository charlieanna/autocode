"""Track A2 tests: `--requirements-file`, `agent-step plan`, `autocode verify --plan RUN`,
pass-to-pass `guard:` refactors, and file-type-aware doc/mixed verification."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_step as agent_step
import autocode_args
import autocode_change_check as change_check
import autocode_change_review as change_review
import autocode_goal_lifecycle as lifecycle
import autocode_plan_file as plan_file
import autocode_protected_oracles as protected_oracles
import autocode_requirements_file as requirements_file
import autocode_verify as proof
import autocode_verify_plan as verify_plan
from goal_fixtures import body as fixture_body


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
    lifecycle.install_draft(state, contract_body, origin="test")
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

        # Exported approved plan file works identically to a run directory.
        export_path = self.tmp / "PLAN.md"
        export_path.write_text(
            plan_file.export(self._superseded_contract(), revision=1, approved=True), encoding="utf-8"
        )
        code_exp, out_exp, _ = _run_verify_cli(self.root, "--plan", str(export_path), "--no-review", "--json")
        rep_exp = json.loads(out_exp)
        self.assertEqual(0, code_exp, rep_exp)
        self.assertEqual(0, rep_exp["defects"])
        self.assertEqual([], rep_exp["lost_tests"])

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
        self.assertIsNone(report["test_command"])
        self.assertEqual("not_applicable", report["test_outcome"])
        self.assertFalse(report["untested"])
        self.assertEqual([], report["gaps"])
        self.assertEqual("no_defects", report["outcome"])
        self.assertIn("No defects found by the review.", change_check.render(report))

        # With --no-review on a doc-only diff, neither tests nor review checked it -> not_checked.
        no_review = change_check.check(self.root, review=False)
        self.assertEqual("not_checked", no_review["outcome"])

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


if __name__ == "__main__":
    unittest.main()
