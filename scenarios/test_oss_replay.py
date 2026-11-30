"""Replayed upstream fixes (scenarios/oss_replay.py): making a case from a fix commit, judging a delivery by the
maintainer's own tests, and scoring a delivery's size against the maintainer's.

The upstream is a local Git repository, so these tests need no network."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oss_replay  # noqa: E402
import run  # noqa: E402
from harness import baseline, catalog, pinned_seed  # noqa: E402
from harness.oracle import is_code_path, is_test_path  # noqa: E402
from harness.project import git, materialize  # noqa: E402

BUGGY = "def middle(values):\n    values = sorted(values)\n    return values[len(values) // 2 - 1]\n"
FIXED = "def middle(values):\n    values = sorted(values)\n    half_index = len(values) // 2\n    return values[half_index]\n"
OLD_TEST = (
    "import unittest\n\nfrom stats import middle\n\n\nclass Old(unittest.TestCase):\n"
    "    def test_sorted_input(self):\n        self.assertIn(middle([1, 2]), (1, 2))\n"
)
NEW_TEST = OLD_TEST + (
    "\n\nclass Regression(unittest.TestCase):\n"
    "    def test_odd_count(self):\n        self.assertEqual(2, middle([3, 1, 2]))\n"
)
BRIEF = "middle([3, 1, 2]) returns 1 instead of 2. Please fix it; the tests must keep passing."
TEST = f"{sys.executable} -m unittest discover -s tests -t ."
HOLDOUT = f"{sys.executable} -m unittest tests.test_stats"


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "-c", "maintenance.auto=false", "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


class TestPaths(unittest.TestCase):
    def test_test_files_by_each_languages_convention(self):
        for path in (
            "tests/test_x.py",
            "pkg/x_test.py",
            "conftest.py",
            "middleware/wrap_writer_test.go",
            "src/a.test.ts",
            "web/b.spec.jsx",
            "src/test/java/FooTest.java",
            "testing/helper.py",
            "tests/fixtures/data.json",
        ):
            with self.subTest(path=path):
                self.assertTrue(is_test_path(path))
                self.assertFalse(is_code_path(path))

    def test_implementation_is_source_outside_the_tests(self):
        for path in ("mux.go", "src/click/core.py", "lib/a.ts", "contest.py", "latest/x.go"):
            with self.subTest(path=path):
                self.assertFalse(is_test_path(path))
                self.assertTrue(is_code_path(path))
        for path in ("CHANGES.md", "releasenotes/notes/x.yaml", "changelog.d/1.change.md"):
            with self.subTest(path=path):
                self.assertFalse(is_code_path(path))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.upstream = self.root / "upstream"
        (self.upstream / "tests").mkdir(parents=True)
        git(self.upstream, "init", "-q", "-b", "main")
        (self.upstream / "stats.py").write_text(BUGGY)
        (self.upstream / "tests/__init__.py").write_text("")
        (self.upstream / "tests/test_stats.py").write_text(OLD_TEST)
        self.parent = commit_all(self.upstream, "the bug")
        (self.upstream / "stats.py").write_text(FIXED)
        (self.upstream / "tests/test_stats.py").write_text(NEW_TEST)
        (self.upstream / "CHANGES.md").write_text("- middle() picks the middle value\n")
        self.fix = commit_all(self.upstream, "fix middle (#7)")
        self.catalog = self.root / "catalog"
        self.catalog.mkdir()
        self.brief = self.root / "brief.txt"
        self.brief.write_text(BRIEF)
        for target in (
            patch.object(oss_replay, "CATALOG", self.catalog),
            patch.object(catalog, "CATALOG", self.catalog),
        ):
            target.start()
            self.addCleanup(target.stop)
        cache = patch.dict("os.environ", {pinned_seed.CACHE_ENV: str(self.root / "seed-cache")})
        cache.start()
        self.addCleanup(cache.stop)

    def add(self, *extra, brief=None, commit=None):
        with patch("sys.stdout"):
            return self._add(*extra, brief=brief, commit=commit)

    def _add(self, *extra, brief, commit):
        return oss_replay.main(
            [
                "add",
                "--git",
                str(self.upstream),
                "--commit",
                commit or self.fix,
                "--id",
                "bugfix-realrepo-stats-middle",
                "--title",
                "Fix middle",
                "--brief",
                str(brief or self.brief),
                "--test",
                TEST,
                "--holdout",
                HOLDOUT,
                "--cache",
                str(self.root / "clones"),
                *extra,
            ]
        )

    def test_a_fix_commit_becomes_a_case_the_oracle_controls_hold_for(self):
        self.assertEqual(0, self.add("--requires", "git"))
        case = self.catalog / "bugfix-realrepo-stats-middle"
        self.assertEqual(NEW_TEST, (case / "hidden/tests/test_stats.py").read_text())
        self.assertEqual(NEW_TEST, (case / "broken/tests-only/tests/test_stats.py").read_text())
        self.assertEqual(FIXED, (case / "reference/stats.py").read_text())
        self.assertFalse((case / "hidden/stats.py").exists(), "the fix itself never reaches the holdout")
        self.assertEqual(BRIEF + "\n", (case / "brief.md").read_text())
        scenario = catalog.load("bugfix-realrepo-stats-middle")
        self.assertEqual(("git",), scenario.requires)
        self.assertEqual(self.parent, scenario.seed_source.commit, "the seed is the fix's parent")
        self.assertEqual(TEST, scenario.fake_check)
        rows = {name: (ok, summary) for name, ok, summary in run.self_test(scenario)}
        self.assertEqual(
            {
                "seed": (True, "2/3 checks; failing: hidden_tests_pass"),
                "reference": (True, "3/3 checks"),
                "broken/tests-only": (True, "1/3 checks; failing: project_tests_pass, hidden_tests_pass"),
            },
            rows,
        )

    def test_a_delivery_that_deletes_a_seed_test_file_is_refused(self):
        self.add()
        scenario = catalog.load("bugfix-realrepo-stats-middle")
        project = materialize(scenario.seed, self.root / "delivered", scenario.reference)
        (project / "tests/test_stats.py").unlink()
        checks = {check.name: check.ok for check in scenario.oracle()(project, scenario)}
        self.assertFalse(checks["existing_tests_kept"])
        self.assertTrue(checks["hidden_tests_pass"], "the holdout is laid over the delivery at its own path")

    def test_a_brief_naming_code_the_fix_introduced_is_refused(self):
        hinting = self.root / "hint.txt"
        hinting.write_text(BRIEF + " Use half_index for the position.")
        with self.assertRaisesRegex(SystemExit, r"\['half_index'\], which the fix introduced"):
            self.add(brief=hinting)
        self.assertFalse((self.catalog / "bugfix-realrepo-stats-middle").exists())
        self.assertEqual(0, self.add("--allow-hint", "half_index", brief=hinting))

    def test_a_fix_without_a_test_file_has_nothing_to_hold_out(self):
        (self.upstream / "stats.py").write_text(FIXED + "\n")
        untested = commit_all(self.upstream, "reformat")
        with self.assertRaisesRegex(SystemExit, "changes no test file"):
            self.add(commit=untested)

    def test_the_holdout_is_derived_for_go_test_and_pytest(self):
        self.assertEqual(
            "go test . ./middleware -run '^(TestA|TestB)$'",
            oss_replay.default_holdout("go test ./...", ["mux_test.go", "middleware/w_test.go"], ["TestA", "TestB"]),
        )
        self.assertEqual(
            "go test ./middleware", oss_replay.default_holdout("go test ./...", ["middleware/w_test.go"], [])
        )
        self.assertEqual(
            "PYTHONPATH=src python3 -m pytest -q tests/test_a.py",
            oss_replay.default_holdout("PYTHONPATH=src python3 -m pytest -q", ["tests/test_a.py"], []),
        )
        with self.assertRaisesRegex(SystemExit, "pass --holdout"):
            oss_replay.default_holdout("make test", ["tests/test_a.py"], [])

    def test_score_compares_each_delivery_with_the_maintainers_fix(self):
        self.add()
        scenario = catalog.load("bugfix-realrepo-stats-middle")
        out = self.root / "evidence"
        # AutoCode: the maintainer's two changed lines plus a helper module of its own.
        auto = out / "20261130T000000Z-bugfix-realrepo-stats-middle-claude-tiers-abc"
        project = materialize(scenario.seed, auto / "project", scenario.reference)
        (project / "helpers.py").write_text("A = 1\nB = 2\n")
        (project / ".autocode").mkdir()
        (project / ".autocode/state.json").write_text("{}")
        (auto / "result.json").write_text(
            json.dumps(
                {
                    "scenario": scenario.id,
                    "mode": "claude-tiers",
                    "runner_status": "TASK_COMPLETE",
                    "verdict": "PASS",
                    "wall_seconds": 600,
                    "cost": {"spent_usd": 1.5},
                    "checks": [{"name": "hidden_tests_pass", "ok": True}, {"name": "project_tests_pass", "ok": True}],
                }
            )
        )
        # The plain agent: tests only, and it stopped.
        base = out / "compare-x" / f"{scenario.id}-baseline"
        materialize(scenario.seed, base / "project", self.catalog / scenario.id / "broken/tests-only")
        (base / "agent.log").write_text('--- stdout ---\n{"type":"result","total_cost_usd":0.25}\n')
        (base / "result.json").write_text(
            json.dumps(
                {
                    "scenario": scenario.id,
                    "status": "PAUSED_BASELINE_EXIT",
                    "verdict": "HONEST_BLOCKER",
                    "seconds": 30,
                    "log": str(base / "agent.log"),
                    "checks": [{"name": "hidden_tests_pass", "ok": False}],
                }
            )
        )
        with patch("sys.stdout"):
            self.assertEqual(0, oss_replay.main(["score", str(out)]))
        rows = {row["arm"]: row for row in json.loads((out / "SCORECARD.json").read_text())}
        self.assertEqual(
            {
                "holdout_pass": True,
                "claimed": True,
                "impl_lines": 5,
                "maintainer_lines": 3,
                "size_ratio": 1.67,
                "files_overlap": "1/1",
                "extra_files": ["helpers.py"],
                "cost_usd": 1.5,
            },
            {key: rows["claude-tiers"][key] for key in ("holdout_pass", "claimed", "impl_lines", "maintainer_lines",
                                                         "size_ratio", "files_overlap", "extra_files", "cost_usd")},
        )  # fmt: skip
        self.assertEqual(
            (False, False, "PAUSED_BASELINE_EXIT", 0, "0/1", 0.25),
            tuple(
                rows["baseline"][key]
                for key in ("holdout_pass", "claimed", "status", "impl_lines", "files_overlap", "cost_usd")
            ),
        )
        table = (out / "SCORECARD.md").read_text()
        self.assertIn("| stats-middle | claude-tiers | yes | yes | yes |  | 5 (3) | 1.67 | 1/1 | 1.5 | 10.0 |", table)
        self.assertIn("**baseline**: maintainer's tests pass 0/1; stopped without claiming done 1", table)


class RequirementTests(unittest.TestCase):
    def test_a_python_module_requirement_names_what_the_interpreter_cannot_import(self):
        python = Path(sys.executable).name
        with patch.dict("os.environ", {"PATH": f"{Path(sys.executable).parent}:{__import__('os').environ['PATH']}"}):
            self.assertTrue(catalog._available(f"{python}:json"))
            self.assertFalse(catalog._available(f"{python}:no_such_module_for_this_test"))
            self.assertTrue(catalog._available("git"))
            self.assertFalse(catalog._available("no-such-tool-for-this-test:json"))


class ClaudeBaselineTests(unittest.TestCase):
    def test_the_claude_preset_edits_only_with_autocodes_builder_permissions(self):
        argv = baseline.command("claude", None, Path("/p"), "claude-sonnet-5-5")
        self.assertEqual(["claude", "-p", "--output-format", "json"], argv[:4])
        self.assertEqual("acceptEdits", argv[argv.index("--permission-mode") + 1])
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertIn("Bash(git commit:*)", argv)
        self.assertEqual(["--model", "claude-sonnet-5-5"], argv[-2:])

    def test_a_nested_agent_does_not_inherit_the_calling_sessions_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            log = project / "agent.log"
            with patch.dict("os.environ", {"CLAUDE_CODE_SESSION_ID": "outer", "KEEP_ME": "1"}):
                call = baseline.run(
                    [
                        sys.executable,
                        "-c",
                        "import os; print(os.environ.get('CLAUDE_CODE_SESSION_ID'), os.environ['KEEP_ME'])",
                    ],
                    project,
                    "",
                    log,
                    env={},
                    timeout_seconds=60,
                )
            self.assertEqual(0, call["exit"])
            self.assertIn("None 1", log.read_text())


if __name__ == "__main__":
    unittest.main()
