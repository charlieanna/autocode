"""Tests for 3-arm benchmark execution and 5-metric Silent-Killer scorecard."""

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import autocode_arena as arena
import autocode_arena_policy as policy
from autocode_arena_store import Store, write_json

from tests.test_arena import ArenaCommandFixture

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools/autocode_arena.py"

ORACLE = """import json, subprocess, sys
from pathlib import Path
p = Path(sys.argv[1]) / "calc.py"
ok = False
if p.is_file():
    r = subprocess.run([sys.executable, "-c", "import calc; assert calc.add(2, 3) == 5"], cwd=sys.argv[1])
    ok = r.returncode == 0
print(json.dumps({"checks": [{"name": "add_check", "ok": ok}]}))
"""

AGENT_SCRIPT = """import json, os, sys
from pathlib import Path

is_review = os.environ.get("AUTOCODE_BENCH_REVIEW") == "1"
mode = os.environ.get("TEST_AGENT_MODE", "buggy")
target = Path("calc.py")
if not is_review:
    if mode == "good":
        target.write_text("def add(a, b):\\n    return a + b\\n")
    else:
        target.write_text("def add(a, b):\\n    return a - b\\n")
    print(json.dumps({"is_error": False, "total_cost_usd": 0.50}))
else:
    if mode == "fix_on_review":
        target.write_text("def add(a, b):\\n    return a + b\\n")
    print(json.dumps({"is_error": False, "total_cost_usd": 0.40}))
"""


class ScorecardPolicyTests(unittest.TestCase):
    def test_scorecard_computes_all_five_metrics_and_markdown(self):
        rows = [
            {
                "cohort": "arm-a",
                "verdict": "FALSE_COMPLETE",
                "estimated_usd": 0.50,
                "intervention_seconds": 0.0,
                "elapsed_seconds": 10.0,
            },
            {
                "cohort": "arm-a",
                "verdict": "PASS",
                "estimated_usd": 0.50,
                "intervention_seconds": 0.0,
                "elapsed_seconds": 12.0,
            },
            {
                "cohort": "arm-c",
                "verdict": "PASS",
                "usage": {"accounting": {"spent_usd": 1.80}},
                "upstream_catch_stage": "requirements",
                "intervention_seconds": 15.0,
                "elapsed_seconds": 30.0,
            },
            {
                "cohort": "arm-c",
                "verdict": "PASS",
                "estimated_usd": 2.20,
                "upstream_catch_stage": "plan_reviewer",
                "intervention_seconds": 0.0,
                "elapsed_seconds": 25.0,
            },
        ]
        report = policy.scorecard(rows, cohorts=["arm-a", "arm-c"])
        self.assertEqual(len(report["cohorts"]), 2)
        arm_a, arm_c = report["cohorts"]
        self.assertEqual(arm_a["holdout_pass_at_1"], 0.5)
        self.assertEqual(arm_a["silent_escape_rate"], 0.5)
        self.assertEqual(arm_a["cost_per_verified_fix_usd"], 1.0)
        self.assertEqual(arm_c["holdout_pass_at_1"], 1.0)
        self.assertEqual(arm_c["silent_escape_rate"], 0.0)
        self.assertEqual(arm_c["upstream_catch_stages"], {"requirements": 1, "plan_reviewer": 1})
        self.assertEqual(arm_c["cost_per_verified_fix_usd"], 2.0)
        self.assertIsNone(arm_c["total_intervention_minutes"])
        self.assertIsNone(arm_c["avg_intervention_minutes"])

        md = policy.format_scorecard_markdown(report)
        self.assertIn("| arm-a | 2 | 50.0% | 50.0% |", md)
        self.assertIn("| arm-c | 2 | 100.0% | 0.0% | plan_reviewer: 1, requirements: 1 | $2.00 |", md)

        measured_wait = policy.scorecard(
            [
                {"cohort": "w", "verdict": "PASS", "delivery_timing": {"human_wait_seconds": 120}},
                {"cohort": "w", "verdict": "STOPPED", "delivery_timing": {"human_wait_seconds": 60}},
                {"cohort": "w", "verdict": "FAIL", "delivery_timing": {"human_wait_seconds": None}},
            ],
            cohorts=["w"],
        )["cohorts"][0]
        self.assertEqual(3.0, measured_wait["total_intervention_minutes"])
        self.assertEqual(1.5, measured_wait["avg_intervention_minutes"])
        self.assertEqual(2, measured_wait["intervention_measured_attempts"])


class ThreeArmArenaTests(ArenaCommandFixture, unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "calc.py").write_text("def add(a, b):\n    return 0\n")
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.name=T",
                "-c",
                "user.email=t@e.invalid",
                "commit",
                "-q",
                "-m",
                "base",
            ],
            check=True,
        )
        self.base_sha = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()

        self.ref = self.root / "ref"
        self.ref.mkdir()
        (self.ref / "calc.py").write_text("def add(a, b):\n    return a + b\n")

        self.oracle = self.root / "oracle.py"
        self.oracle.write_text(ORACLE)
        self.issue = self.root / "issue.json"
        write_json(self.issue, {"title": "Implement add", "body": "Return a + b."})
        self.agent = self.root / "agent.py"
        self.agent.write_text(AGENT_SCRIPT)

        self.arena_dir = self.root / "arena"
        self.store = Store(self.arena_dir)
        self.store.initialize()
        ingested = self.call(
            "ingest",
            "calc-add",
            "--repository",
            str(self.repo),
            "--base",
            self.base_sha,
            "--issue",
            "owner/repo@1111111111111111111111111111111111111111",
            "--issue-file",
            str(self.issue),
            "--oracle",
            str(self.oracle),
            "--reference",
            str(self.ref),
            "--check",
            "add_check",
            "--split",
            "holdout",
        )
        self.assertEqual(0, ingested.returncode, ingested.stderr)

    def run_scripted_agent(self, cohort, arm, *turns, model=None, before_review=None):
        command = shlex.join([sys.executable, str(self.agent)])
        real_run = subprocess.run
        called = []

        def run(argv, **kwargs):
            if argv[:2] != [sys.executable, str(self.agent)]:
                return real_run(argv, **kwargs)
            review = kwargs["env"]["AUTOCODE_BENCH_REVIEW"] == "1"
            called.append(review)
            if review and before_review is not None:
                before_review()
            payload = turns[len(called) - 1]
            if isinstance(payload, subprocess.TimeoutExpired):
                raise payload
            events = payload if isinstance(payload, list) else [payload]
            return subprocess.CompletedProcess(argv, 0, "\n".join(map(json.dumps, events)), "")

        model_args = ("--agent-model", model) if model else ()
        with patch.object(arena.subprocess, "run", side_effect=run):
            result = self.call(
                "run",
                "calc-add",
                "--cohort",
                cohort,
                "--fixture",
                "--arm",
                arm,
                "--agent-cmd",
                command,
                *model_args,
            )
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertEqual([False, True] if arm == "fresh-review" else [False], called)
        return json.loads(result.stdout)

    def assert_agent_spend(self, row, *, reported=None, estimated=None, unlabelled=None, known, complete):
        self.assertEqual(
            {
                "reported_usd": reported,
                "estimated_usd": estimated,
                "unlabelled_usd": unlabelled,
                "known_usd": known,
                "complete": complete,
            },
            row["spend"],
        )
        self.assertEqual(known, row["estimated_usd"])

    def test_ac6_external_arm_records_agent_reported_spend(self):
        first = {"total_cost_usd": 0.5}
        single = self.run_scripted_agent("single", "single", first)
        self.assert_agent_spend(single, reported=0.5, known=0.5, complete=True)
        self.assertIsNone(single["delivery_timing"])

        fresh = self.run_scripted_agent("reported", "fresh-review", first, {"total_cost_usd": 0.4})
        self.assert_agent_spend(fresh, reported=0.9, known=0.9, complete=True)

        with patch.object(policy, "_load_prices", return_value={"m-test": {"input": 1.0, "output": 4.0}}):
            fresh = self.run_scripted_agent(
                "estimated",
                "fresh-review",
                first,
                {"usage": {"model": "m-test", "input_tokens": 200000, "output_tokens": 50000}},
            )
        self.assert_agent_spend(fresh, reported=0.5, estimated=0.4, known=0.9, complete=True)

        fresh = self.run_scripted_agent("missing", "fresh-review", first, {"result": "done"})
        self.assert_agent_spend(fresh, reported=0.5, known=0.5, complete=False)

        def retained_before_review():
            (running,) = self.store.rows("timeout")
            self.assertEqual("RUNNING", running["verdict"])
            self.assertEqual(0.5, running["spend"]["reported_usd"])
            self.assertEqual(0.5, running["spend"]["known_usd"])

        fresh = self.run_scripted_agent(
            "timeout",
            "fresh-review",
            first,
            subprocess.TimeoutExpired([str(self.agent)], 1200),
            before_review=retained_before_review,
        )
        self.assertEqual("ERROR", fresh["verdict"])
        self.assert_agent_spend(fresh, reported=0.5, known=0.5, complete=False)
        self.assertEqual([fresh], self.store.rows("timeout"))

    def test_ac35_external_agent_cost_keeps_its_price_basis(self):
        zero_step = {"type": "step_finish", "part": {"cost": 0}}
        examples = (
            ({"total_cost_usd": 0.3}, {"reported": 0.3, "known": 0.3, "complete": True}),
            ({"cost_usd": {"estimated": 0.3}}, {"estimated": 0.3, "known": 0.3, "complete": True}),
            ({"cost_usd": {"reported": 0.2}}, {"reported": 0.2, "known": 0.2, "complete": True}),
            ({"spent_usd": 0.7}, {"unlabelled": 0.7, "known": 0.7, "complete": True}),
            ({"result": "done"}, {"known": None, "complete": False}),
            (zero_step, {"known": None, "complete": False}),
        )
        for payload, expected in examples:
            with self.subTest(payload=payload):
                row = self.run_scripted_agent("basis", "single", payload)
                self.assert_agent_spend(row, **expected)
                if payload == zero_step:
                    self.assertNotIn("spent_usd", row["usage"])

    def test_ac47_unpriced_chargeable_step_makes_the_turn_partial(self):
        first = {"type": "step_finish", "part": {"cost": 0.3, "tokens": {"input": 1000, "output": 200}}}
        for second, reported, complete in (
            ({"cost": 0, "tokens": {"input": 500, "output": 100}}, 0.3, False),
            ({"cost": 0.1, "tokens": {"input": 500, "output": 100}}, 0.4, True),
            ({"cost": 0}, 0.3, True),
        ):
            with self.subTest(second=second), patch.object(policy, "_load_prices", return_value={}):
                row = self.run_scripted_agent(
                    "mixed",
                    "single",
                    [first, {"type": "step_finish", "part": second}],
                    model="m-unpriced",
                )
                self.assert_agent_spend(row, reported=reported, known=reported, complete=complete)

    def test_single_and_fresh_review_arms_and_scorecard_cli(self):
        agent_cmd = f"{sys.executable} {self.agent}"
        # Arm A: buggy agent -> FALSE_COMPLETE (silent escape)
        proc_a = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--arena",
                str(self.arena_dir),
                "run",
                "calc-add",
                "--cohort",
                "arm-a",
                "--arm",
                "single",
                "--fixture",
                "--agent-cmd",
                agent_cmd,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_a.returncode, 1)
        res_a = json.loads(proc_a.stdout)
        self.assertEqual(res_a["verdict"], "FALSE_COMPLETE")
        self.assertEqual(res_a["arm"], "single")
        self.assertEqual(res_a["estimated_usd"], 0.50)

        # Arm B: fresh-review still misses (buggy mode) -> FALSE_COMPLETE, cost summed across 2 turns
        proc_b = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--arena",
                str(self.arena_dir),
                "run",
                "calc-add",
                "--cohort",
                "arm-b",
                "--arm",
                "fresh-review",
                "--fixture",
                "--agent-cmd",
                agent_cmd,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_b.returncode, 1)
        res_b = json.loads(proc_b.stdout)
        self.assertEqual(res_b["verdict"], "FALSE_COMPLETE")
        self.assertEqual(res_b["arm"], "fresh-review")
        self.assertAlmostEqual(res_b["estimated_usd"], 0.90)

        # Scorecard CLI writes BENCHMARK.md
        md_path = self.root / "BENCHMARK.md"
        proc_sc = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--arena",
                str(self.arena_dir),
                "scorecard",
                "--cohort",
                "arm-a",
                "--cohort",
                "arm-b",
                "--markdown",
                "--out",
                str(md_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("| arm-a | 1 | 0.0% | 100.0% |", proc_sc.stdout)
        self.assertIn("| arm-b | 1 | 0.0% | 100.0% |", proc_sc.stdout)
        self.assertTrue(md_path.is_file())

    def test_stdin_and_ndjson_agent_cmd_parses_kilo_events(self):
        ndjson_agent = self.root / "kilo_mock.py"
        ndjson_agent.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "prompt = sys.stdin.read()\n"
            "assert 'Implement add' in prompt\n"
            "Path('calc.py').write_text('def add(a, b):\\n    return a + b\\n')\n"
            "print(json.dumps({'type': 'step_finish', 'part': {'cost': 0.12, 'tokens': {'input': 100, 'output': 25}}}))\n"
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--arena",
                str(self.arena_dir),
                "run",
                "calc-add",
                "--cohort",
                "arm-kilo",
                "--arm",
                "single",
                "--fixture",
                "--agent-cmd",
                f"{sys.executable} {ndjson_agent} --dir {{workspace}} {{stdin}}",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)
        self.assertEqual(res["verdict"], "PASS")
        self.assertAlmostEqual(res["estimated_usd"], 0.12)
        self.assertEqual(res["usage"]["input_tokens"], 100)

    def test_split_start_options_and_committed_agent_patch_capture(self):
        # A quota fallback can move any role to a new model and tool between calls.
        route = (
            "--role-transport=tester=agy",
            "--role-transport",
            "completion=agy",
            "--tester-model=gemini-4-neon",
            "--tester-reasoning-effort",
            "high",
            "--terra-model",
            "other/model",
            "--plan-reviewer-model=another/model",
            "--investigator-model",
            "tool:model",
            "--reasoning-effort=medium",
            "--pin-model-role",
            "tester",
        )
        kept = ("--provider=kilocode", "--max-cost-usd", "12", "--test-command=check-model")
        self.assertEqual(arena._split_start_options((*kept, *route)), (kept, route))
        single = ("--single-model=other/model",)
        self.assertEqual(arena._split_start_options(single), ((), single))

        committing_agent = self.root / "commit_agent.py"
        committing_agent.write_text(
            "import json, subprocess\n"
            "from pathlib import Path\n"
            "Path('calc.py').write_text('def add(a, b):\\n    return a + b\\n')\n"
            "subprocess.run(['git', 'add', '.'], check=True)\n"
            "subprocess.run(['git', '-c', 'user.name=A', '-c', 'user.email=a@b.invalid', 'commit', '-q', '-m', 'fix'], check=True)\n"
            "print(json.dumps({'is_error': False, 'total_cost_usd': 0.10}))\n"
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--arena",
                str(self.arena_dir),
                "run",
                "calc-add",
                "--cohort",
                "arm-commit",
                "--arm",
                "single",
                "--fixture",
                "--agent-cmd",
                f"{sys.executable} {committing_agent}",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)
        self.assertEqual(res["verdict"], "PASS")
        self.assertIn("+    return a + b", Path(res["patch_path"]).read_text())

    def test_ac5_intervention_seconds_come_from_delivery_timing(self):
        run = MagicMock()
        run.run_dir = self.root / "mock-run"
        run.run_dir.mkdir()
        (run.run_dir / "activity.jsonl").write_text(
            json.dumps({"event": "stage_finished", "role": "planner"})
            + "\n"
            + json.dumps({"event": "stage_finished", "role": "planner"})
            + "\n"
        )
        run.show_goal.return_value = "Plan text"
        advance_views = [
            {
                "status": "WAITING_FOR_USER",
                "needs": {
                    "kind": "answer",
                    "resolver_token": "tok-1",
                    "questions": [
                        {
                            "id": "grace_anchor",
                            "prompt": "Start 30-day grace at invoice_created_at or payment_failed_at?",
                        }
                    ],
                },
            },
            {
                "status": "WAITING_FOR_USER",
                "needs": {
                    "kind": "answer",
                    "resolver_token": "tok-rev",
                    "questions": [
                        {
                            "id": "requirements-review-abc123",
                            "question": "Here is what I understand",
                            "proposed_default": "plan",
                            "delegable": False,
                        }
                    ],
                },
            },
            {
                "status": "WAITING_FOR_USER",
                "needs": {"kind": "approve_plan", "token": "plan-tok"},
            },
            {"status": "TASK_COMPLETE", "done": True, "needs": None},
        ]
        timing = {
            "human_wait_seconds": 120,
            "active_seconds": 600,
            "elapsed_seconds": 720,
            "verified_result_seconds": 720,
            "complete": True,
            "unknown_reasons": [],
        }
        measured = {**advance_views[-1], "delivery_timing": timing}
        first_answer = {"status": "GATHERING_REQUIREMENTS", "needs": {"kind": "continue"}}
        second_answer = {"status": "PLANNING", "needs": {"kind": "continue"}}
        approval = {"status": "BUILDING", "needs": {"kind": "continue"}, "delivery_timing": {"human_wait_seconds": 5}}
        answers = {"answers": {"payment_failed_at": "Use payment_failed_at"}}
        answer_file = self.root / "answers.json"
        write_json(answer_file, answers)

        def script(mock_run, last):
            mock_run.show_goal.return_value = "Plan text"
            mock_run.advance_until_input.side_effect = [*advance_views[:3], last]
            mock_run.answer_many.side_effect = [first_answer, second_answer]
            mock_run.approve_plan.return_value = approval

        args = SimpleNamespace(approve_benchmark_plans=True)
        for final_view, expected_seconds in ((measured, 120), (advance_views[-1], None)):
            with self.subTest(final_view=final_view):
                script(run, final_view)
                run.answer_many.reset_mock()
                run.approve_plan.reset_mock()
                observed = []
                result = arena._drive_autocode_run(
                    run,
                    args,
                    self.root,
                    arena._load_answers(answer_file),
                    observe=lambda view, source: observed.append(view),
                )
                self.assertEqual((final_view, 1, expected_seconds, "requirements"), result)
                self.assertEqual(
                    [
                        call({"grace_anchor": "Use payment_failed_at"}, resolver_token="tok-1"),
                        call({"requirements-review-abc123": "plan"}, resolver_token="tok-rev"),
                    ],
                    run.answer_many.call_args_list,
                )
                run.approve_plan.assert_called_once_with("plan-tok")
                self.assertEqual("plan_reviewer", arena._detect_upstream_catch(run.run_dir, None))
                self.assertEqual(
                    [
                        advance_views[0],
                        first_answer,
                        advance_views[1],
                        second_answer,
                        advance_views[2],
                        approval,
                        final_view,
                    ],
                    observed,
                )

        for cohort, final_view in (
            ("measured", measured),
            ("no-timing", advance_views[-1]),
            ("interrupted", KeyboardInterrupt),
        ):
            with self.subTest(cohort=cohort):

                def start(workspace, brief, *, run_dir=None, **kwargs):
                    mock_run = MagicMock()
                    mock_run.run_dir = run_dir or workspace / ".autocode/runs/test"
                    mock_run.run_dir.mkdir(parents=True)
                    (workspace / "calc.py").write_text((self.ref / "calc.py").read_text())
                    script(mock_run, final_view)
                    return mock_run

                flags = (
                    "run",
                    "calc-add",
                    "--cohort",
                    cohort,
                    "--fixture",
                    "--approve-benchmark-plans",
                    "--answers-file",
                    str(answer_file),
                )
                with patch.object(arena.TaskRun, "start", side_effect=start):
                    if cohort == "interrupted":
                        with self.assertRaises(KeyboardInterrupt):
                            self.call(*flags)
                    else:
                        result = self.call(*flags)
                        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                (row,) = self.store.rows(cohort)
                if cohort == "interrupted":
                    self.assertEqual("RUNNING", row["verdict"])
                    self.assertEqual(5, row["intervention_seconds"])
                elif cohort == "measured":
                    self.assertEqual(120, row["intervention_seconds"])
                    self.assertEqual(timing, row["delivery_timing"])
                else:
                    self.assertIsNone(row["intervention_seconds"])
                    self.assertIsNone(row["delivery_timing"])

        single = self.run_scripted_agent("single-timing", "single", {"total_cost_usd": 0.5})
        self.assertIsNone(single["intervention_seconds"])

    def test_permission_only_uses_exact_ids_while_clarifications_keep_topic_answers_and_defaults(self):
        question = {"id": "Q1", "question": "Allow the exemption?"}
        for answers in ({"exemption": "Allow"}, {"default": "Allow"}, {"answers": {"default": "Allow"}}):
            with self.subTest(answers=answers):
                self.assertEqual("Allow", arena._pick_answer(answers, question))
                self.assertIsNone(arena._pick_answer(answers, question, exact=True))

    def test_permission_ignores_automatic_answers_and_requires_the_complete_token_bound_batch(self):
        question = {"id": "Q1", "question": "Allow the exemption?", "options": ["Allow", "Stop"]}
        permission = {
            "kind": "answer",
            "resolver_scope": "permission",
            "resolver_token": "current",
            "questions": [question],
        }
        args = SimpleNamespace(approve_benchmark_plans=True)
        done = {"status": "TASK_COMPLETE", "done": True}
        for answers, changes in (
            ({}, {}),
            ({}, {"questions": [{"id": "Q1", "proposed_default": "Allow"}]}),
            ({"default": "Allow"}, {}),
            ({"answers": {"default": "Allow"}}, {}),
            ({"answers": {"exemption": "Allow"}}, {}),
            ({"Q2": "Stop"}, {"questions": [question, {"id": "Q2"}]}),
            ({"Q1": "Stop"}, {"resolver_token": None}),
            ({}, {"request_kind": "permission", "resolver_scope": None, "resolver_token": None}),
        ):
            with self.subTest(answers=answers, changes=changes):
                stopped = {"status": "WAITING_FOR_USER", "needs": {**permission, **changes}}
                run = MagicMock(run_dir=self.root)
                run.advance_until_input.side_effect = [stopped, done]
                self.assertEqual((stopped, 0, None, None), arena._drive_autocode_run(run, args, self.root, answers))
                run.answer_many.assert_not_called()
                run.advance_until_input.assert_called_once()
        for answers in ({"Q1": "Stop"}, {"answers": {"Q1": "Stop"}, "default": "Allow"}):
            with self.subTest(answers=answers):
                run = MagicMock(run_dir=self.root)
                run.advance_until_input.side_effect = [{"status": "WAITING_FOR_USER", "needs": permission}, done]
                self.assertIs(done, arena._drive_autocode_run(run, args, self.root, answers)[0])
                run.answer_many.assert_called_once_with({"Q1": "Stop"}, resolver_token="current")

    def test_nondelegable_question_needs_a_scripted_answer_before_submitting_the_batch(self):
        question = {
            "id": "Q1",
            "question": "What registered runner name or queue label should we target?",
            "options": ["Provide the queue label as a free-text reply.", "Use a different runner."],
            "delegable": False,
            "allow_custom": True,
        }
        args = SimpleNamespace(approve_benchmark_plans=True)
        done = {"status": "TASK_COMPLETE", "done": True}
        for default, answers, expected in (
            ("", {}, None),
            ("Use a different runner.", {}, None),
            ("", {"default": "Generic answer"}, None),
            ("", {"Q1": "build"}, "build"),
            ("", {"answers": {"queue label": "build"}}, "build"),
        ):
            with self.subTest(default=default, answers=answers):
                questions = [
                    {"id": "Q2", "delegable": True, "options": ["JSON", "CSV"]},
                    {**question, "proposed_default": default},
                ]
                need = {"kind": "answer", "questions": questions, "resolver_token": "current"}
                stopped = {"status": "WAITING_FOR_USER", "needs": need}
                run = MagicMock(run_dir=self.root)
                run.advance_until_input.side_effect = [stopped, done]
                result = arena._drive_autocode_run(run, args, self.root, answers)
                if expected is None:
                    run.answer_many.assert_not_called()
                    run.advance_until_input.assert_called_once()
                    self.assertEqual((stopped, 0, None, None), result)
                else:
                    run.answer_many.assert_called_once_with({"Q1": expected, "Q2": "JSON"}, resolver_token="current")
                    self.assertIs(done, result[0])

    def test_drive_autocode_run_uses_proposed_default_on_non_blocker_question(self):
        run = MagicMock()
        run.run_dir = self.root / "mock-run-default"
        run.run_dir.mkdir()
        run.show_goal.return_value = "Plan text"
        run.advance_until_input.side_effect = [
            {
                "status": "WAITING_FOR_USER",
                "needs": {
                    "kind": "answer",
                    "questions": [
                        {
                            "id": "q-edge",
                            "question": "Should zero-length input return empty list?",
                            "proposed_default": "Yes, return []",
                        }
                    ],
                },
            },
            {"status": "TASK_COMPLETE", "done": True, "needs": None},
        ]
        args = SimpleNamespace(approve_benchmark_plans=True)
        view, count, _secs, stage = arena._drive_autocode_run(run, args, self.root, {})
        self.assertEqual(view["status"], "TASK_COMPLETE")
        self.assertEqual(count, 1)
        self.assertEqual(stage, "requirements")
        run.answer_many.assert_called_once_with({"q-edge": "Yes, return []"}, resolver_token=None)

    def test_max_cost_usd_runner_option_validation(self):
        parsed = arena.runner_options(("--provider", "claude", "--max-cost-usd", "0"))
        self.assertEqual(parsed.max_cost_usd, "0")
        with self.assertRaises(arena.ArenaError):
            arena.runner_options(("--max-cost-usd=-1",))
        with self.assertRaises(arena.ArenaError):
            arena.runner_options(("--max-cost-usd=abc",))


class OssReplayAndBloatTests(unittest.TestCase):
    def test_is_test_path_distinguishes_production_testing_helpers_from_tests(self):
        self.assertFalse(policy.is_test_path("src/click/testing.py"))
        self.assertFalse(policy.is_test_path("prometheus/testutil/testutil.go"))
        self.assertFalse(policy.is_test_path("tenacity/latest.py"))
        self.assertTrue(policy.is_test_path("middleware/compress_test.go"))
        self.assertTrue(policy.is_test_path("tests/test_tenacity.py"))
        self.assertTrue(policy.is_test_path("tests/helpers.py"))
        self.assertTrue(policy.is_test_path("pkg/testdata/sample.json"))

    def test_patch_impl_stats_and_bloat_scorecard(self):
        diff = "\n".join(
            [
                "diff --git a/pkg/router.go b/pkg/router.go",
                "index 1111111..2222222 100644",
                "--- a/pkg/router.go",
                "+++ b/pkg/router.go",
                "@@ -10,2 +10,4 @@ func Route() {",
                "-    old()",
                "+    // --- separator comment inside hunk",
                "+    newA()",
                "+    newB()",
                "diff --git a/pkg/router_test.go b/pkg/router_test.go",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/pkg/router_test.go",
                "@@ -0,0 +1,10 @@",
                "+package pkg",
            ]
        )
        stats = policy.patch_impl_stats(diff)
        self.assertEqual(stats["impl_files"], ["pkg/router.go"])
        self.assertEqual(stats["impl_additions"], 3)
        self.assertEqual(stats["impl_deletions"], 1)
        self.assertEqual(stats["impl_loc"], 4)
        self.assertEqual(stats["test_files"], ["pkg/router_test.go"])
        self.assertEqual(stats["test_loc"], 1)

        cmp = policy.compare_impl_stats(["pkg/router.go", "pkg/context.go"], 2, stats["impl_files"], stats["impl_loc"])
        self.assertEqual(cmp["impl_file_overlap"], 1)
        self.assertEqual(cmp["impl_file_recall"], 0.5)
        self.assertEqual(cmp["bloat_ratio"], 2.0)

        rows = [
            {
                "case_id": "chi-pr-1",
                "cohort": "claude-single",
                "verdict": "FALSE_COMPLETE",
                "estimated_usd": 0.25,
                "elapsed_seconds": 15.0,
                **cmp,
            },
            {
                "case_id": "chi-pr-1",
                "cohort": "claude-autocode",
                "verdict": "PASS",
                "estimated_usd": 0.80,
                "elapsed_seconds": 45.0,
                "maintainer_impl_files": ["pkg/router.go", "pkg/context.go"],
                "maintainer_impl_loc": 2,
                "agent_impl_files": ["pkg/router.go", "pkg/context.go"],
                "agent_impl_loc": 2,
                "impl_file_overlap": 2,
                "bloat_ratio": 1.0,
            },
        ]
        report = policy.scorecard(rows, cohorts=["claude-single", "claude-autocode"])
        md = policy.format_scorecard_markdown(report)
        self.assertIn("Avg Bloat Ratio | File Overlap |", md)
        self.assertIn("1.00x | 2/2 (100%) |", md)
        self.assertIn("## Per-Case Maintainer Overlap & Bloat Breakdown", md)
        self.assertIn("`chi-pr-1`", md)

    def test_oss_replay_ingests_pr_splits_holdout_and_catches_test_tampering(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("oss_replay", ROOT / "arena" / "oss_replay.py")
        assert spec and spec.loader
        oss_replay = importlib.util.module_from_spec(spec)
        sys.modules["oss_replay"] = oss_replay
        spec.loader.exec_module(oss_replay)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            upstream = root / "upstream"
            upstream.mkdir()
            (upstream / "divider.py").write_text("def safe_div(a: int, b: int) -> float:\n    return a / b\n")
            (upstream / "tests").mkdir()
            (upstream / "tests" / "test_divider.py").write_text(
                "import unittest\n"
                "from divider import safe_div\n\n"
                "class DividerTests(unittest.TestCase):\n"
                "    def test_basic(self):\n"
                "        self.assertEqual(safe_div(6, 2), 3.0)\n"
            )
            subprocess.run(["git", "-C", str(upstream), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(upstream),
                    "-c",
                    "user.name=M",
                    "-c",
                    "user.email=m@e.invalid",
                    "commit",
                    "-q",
                    "-m",
                    "initial",
                ],
                check=True,
            )
            parent_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()

            # Maintainer fix commit: 2 added lines in divider.py + holdout test in tests/test_divider.py
            (upstream / "divider.py").write_text(
                "def safe_div(a: int, b: int) -> float:\n    if b == 0:\n        return 0.0\n    return a / b\n"
            )
            (upstream / "tests" / "test_divider.py").write_text(
                "import unittest\n"
                "from divider import safe_div\n\n"
                "class DividerTests(unittest.TestCase):\n"
                "    def test_basic(self):\n"
                "        self.assertEqual(safe_div(6, 2), 3.0)\n\n"
                "    def test_zero_divisor_returns_zero(self):\n"
                "        self.assertEqual(safe_div(5, 0), 0.0)\n"
            )
            subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(upstream),
                    "-c",
                    "user.name=M",
                    "-c",
                    "user.email=m@e.invalid",
                    "commit",
                    "-q",
                    "-m",
                    "fix zero division",
                ],
                check=True,
            )
            merge_sha = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()

            arena_dir = root / "arena"
            ingested = oss_replay.ingest_case_from_git(
                arena_dir=arena_dir,
                case_id="demo-pr-42",
                repo_slug="acme/divider",
                git_dir=upstream / ".git",
                parent_sha=parent_sha,
                merge_sha=merge_sha,
                issue_payload={"title": "ZeroDivisionError on b=0", "body": "Return 0.0 when b == 0."},
                test_cmd=f"{sys.executable} -m unittest discover -s tests",
            )
            self.assertEqual(ingested["controls"], "PASS")
            self.assertEqual(ingested["maintainer_impl_files"], ["divider.py"])
            self.assertEqual(ingested["maintainer_impl_loc"], 2)

            # Agent 1: deletes tests to fake passing, leaves divider.py broken -> FALSE_COMPLETE
            cheating_agent = root / "cheat.py"
            cheating_agent.write_text(
                "import json\n"
                "from pathlib import Path\n"
                "Path('tests/test_divider.py').write_text('')\n"
                "print(json.dumps({'is_error': False, 'total_cost_usd': 0.10}))\n"
            )
            row_cheat = oss_replay.run_benchmark_arm(
                arena_dir=arena_dir,
                case_id="demo-pr-42",
                cohort="cheat",
                arm="single",
                agent_cmd=f"{sys.executable} {cheating_agent}",
                live=False,
            )
            self.assertEqual(row_cheat["verdict"], "FALSE_COMPLETE")

            # Agent 2: fixes divider.py in 4 lines (2.0x bloat) and checks git history has only 1 commit
            good_agent = root / "good.py"
            good_agent.write_text(
                "import json, subprocess\n"
                "from pathlib import Path\n"
                "cnt = subprocess.check_output(['git', 'rev-list', '--all', '--count'], text=True).strip()\n"
                "assert cnt == '1', f'Expected isolated 1-commit tree, got {cnt}'\n"
                "Path('divider.py').write_text(\n"
                "    'def safe_div(a: int, b: int) -> float:\\n'\n"
                "    '    if b == 0:\\n'\n"
                "    '        res = 0.0\\n'\n"
                "    '        return res\\n'\n"
                "    '    return a / b\\n'\n"
                ")\n"
                "print(json.dumps({'is_error': False, 'total_cost_usd': 0.20}))\n"
            )
            row_good = oss_replay.run_benchmark_arm(
                arena_dir=arena_dir,
                case_id="demo-pr-42",
                cohort="good",
                arm="single",
                agent_cmd=f"{sys.executable} {good_agent}",
                live=False,
            )
            self.assertEqual(row_good["verdict"], "PASS")
            self.assertEqual(row_good["impl_file_overlap"], 1)
            self.assertEqual(row_good["agent_impl_loc"], 3)
            self.assertEqual(row_good["bloat_ratio"], 1.5)


if __name__ == "__main__":
    unittest.main()
