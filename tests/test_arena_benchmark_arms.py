"""Tests for 3-arm benchmark execution and 5-metric Silent-Killer scorecard."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import autocode_arena as arena
import autocode_arena_policy as policy
from autocode_arena_store import write_json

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
        self.assertEqual(arm_c["total_intervention_minutes"], 0.25)

        md = policy.format_scorecard_markdown(report)
        self.assertIn("| arm-a | 2 | 50.0% | 50.0% |", md)
        self.assertIn("| arm-c | 2 | 100.0% | 0.0% | plan_reviewer: 1, requirements: 1 | $2.00 |", md)


class ThreeArmArenaTests(unittest.TestCase):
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
        subprocess.run([sys.executable, str(CLI), "--arena", str(self.arena_dir), "init"], check=True)
        subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--arena",
                str(self.arena_dir),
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
            ],
            check=True,
        )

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
        persist, start_only = arena._split_start_options(
            (
                "--provider=kilocode",
                "--role-transport=tester=agy",
                "--role-transport",
                "completion=agy",
                "--tester-model=gemini-4-neon",
            )
        )
        self.assertEqual(persist, ("--provider=kilocode", "--tester-model=gemini-4-neon"))
        self.assertEqual(start_only, ("--role-transport=tester=agy", "--role-transport", "completion=agy"))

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

    def test_drive_autocode_run_handles_needs_input_with_answers(self):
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
        run.advance_until_input.side_effect = [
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
        args = SimpleNamespace(approve_benchmark_plans=True)
        answers = {"answers": {"payment_failed_at": "Use payment_failed_at"}}
        view, count, secs, stage = arena._drive_autocode_run(run, args, self.root, answers)
        self.assertEqual(view["status"], "TASK_COMPLETE")
        self.assertEqual(count, 1)
        self.assertEqual(secs, 15.0)
        self.assertEqual(stage, "requirements")
        self.assertEqual(run.answer_many.call_count, 2)
        run.answer_many.assert_any_call({"grace_anchor": "Use payment_failed_at"}, resolver_token="tok-1")
        run.answer_many.assert_any_call({"requirements-review-abc123": "plan"}, resolver_token="tok-rev")
        run.approve_plan.assert_called_once_with("plan-tok")
        self.assertEqual(arena._detect_upstream_catch(run.run_dir, None), "plan_reviewer")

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
