"""The setup sweep (tools/setup_sweep.py): AutoCode's own setup steps on pinned repositories, no model."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path

import setup_sweep

ROOT = Path(__file__).resolve().parents[1]
EXPECT = {"runner": "unittest", "base": "passing", "targeted": True, "mutation": True, "coverage": None}


def entry(**changes):
    return {
        "id": "demo",
        "language": "python",
        "git": "https://example.invalid/demo.git",
        "commit": "0" * 40,
        "prepare": [],
        "expect": dict(EXPECT),
        **changes,
    }


def git(cwd, *args):
    environment = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t"}
    environment["GIT_COMMITTER_EMAIL"] = "t@t"
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=environment)


class Entries(unittest.TestCase):
    def test_the_pinned_list_is_well_formed_and_pins_full_commits(self):
        entries = setup_sweep.load()
        self.assertGreaterEqual(len(entries), 45)
        self.assertGreaterEqual(len({e["language"] for e in entries}), 8)
        for item in entries:
            self.assertRegex(item["commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(item["git"].startswith("https://github.com/"), item["id"])
            expect = item["expect"]
            if not (expect["base"] == "passing" and expect["targeted"] and expect["coverage"]):
                self.assertTrue(item.get("note"), f"{item['id']} expects less than every step and says not why")

    def test_the_nightly_job_sweeps_every_language_and_reports_on_its_issue(self):
        workflow = (ROOT / ".github/workflows/setup-sweep.yml").read_text()
        groups = re.findall(r'languages: "([^"]+)"', workflow)
        swept = [language for group in groups for language in group.split()]
        self.assertEqual(len(swept), len(set(swept)), "a language in two groups is swept twice")
        self.assertLessEqual({e["language"] for e in setup_sweep.load()}, set(swept))
        self.assertIn("ci_nightly_issue.py --kind setup-sweep", workflow)

    def test_an_entry_without_every_expectation_is_refused(self):
        expect = dict(EXPECT)
        del expect["coverage"]
        with self.assertRaisesRegex(setup_sweep.EntryError, "expect needs exactly"):
            setup_sweep.validate(entry(expect=expect))

    def test_a_moving_reference_is_not_a_pin(self):
        with self.assertRaisesRegex(setup_sweep.EntryError, "full 40-character"):
            setup_sweep.validate(entry(commit="main"))

    def test_an_unknown_health_is_refused(self):
        with self.assertRaisesRegex(setup_sweep.EntryError, "expect.base"):
            setup_sweep.validate(entry(expect={**EXPECT, "base": "green"}))

    def test_no_base_health_only_without_a_runner(self):
        setup_sweep.validate(entry(expect={**EXPECT, "runner": None, "base": None}))
        with self.assertRaisesRegex(setup_sweep.EntryError, "expect.base"):
            setup_sweep.validate(entry(expect={**EXPECT, "base": None}))

    def test_selection_by_id_language_and_shard(self):
        items = [entry(id=f"r{n}", language="go" if n % 2 else "python") for n in range(6)]
        self.assertEqual([e["id"] for e in setup_sweep.select(items, only=["r3"])], ["r3"])
        self.assertEqual([e["id"] for e in setup_sweep.select(items, languages=["go"])], ["r1", "r3", "r5"])
        self.assertEqual([e["id"] for e in setup_sweep.select(items, shard=(2, 3))], ["r1", "r4"])
        with self.assertRaisesRegex(setup_sweep.EntryError, "no entry named nope"):
            setup_sweep.select(items, only=["nope"])


class Judging(unittest.TestCase):
    def test_every_difference_from_the_expectation_is_reported(self):
        seen = {"runner": "pytest", "base": "broken", "targeted": True, "mutation": True, "coverage": None}
        self.assertEqual(
            setup_sweep.differences(entry(), seen),
            ["runner: expected 'unittest', saw 'pytest'", "base: expected 'passing', saw 'broken'"],
        )

    def test_a_repository_that_could_not_be_prepared_differs(self):
        self.assertEqual(
            setup_sweep.differences(entry(), {"error": "prepare: npm ci: exit 1"}), ["prepare: npm ci: exit 1"]
        )

    def test_two_tests_from_the_ends_of_the_suite_are_targeted(self):
        self.assertEqual(setup_sweep.pick_tests(["b.t2", "a.t1", "c.t3"]), ["a.t1", "c.t3"])
        self.assertEqual(setup_sweep.pick_tests(["a.t1"]), ["a.t1"])
        self.assertEqual(setup_sweep.pick_tests([]), [])


class Observe(unittest.TestCase):
    """One pinned repository, served from a local Git repository, through every step."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.folder)])
        source = self.folder / "upstream"
        (source / "tests").mkdir(parents=True)
        (source / "pager.py").write_text("def pages(items, size):\n    return -(-len(items) // size)\n")
        (source / "tests" / "__init__.py").write_text("")
        (source / "tests" / "test_pager.py").write_text(
            textwrap.dedent(
                """\
                import unittest

                import pager


                class Pages(unittest.TestCase):
                    def test_empty(self):
                        self.assertEqual(pager.pages([], 2), 0)

                    def test_partial(self):
                        self.assertEqual(pager.pages([1, 2, 3], 2), 2)

                    def test_whole(self):
                        self.assertEqual(pager.pages([1, 2], 2), 1)
                """
            )
        )
        git(source, "init", "-q")
        git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(source, "add", ".")
        git(source, "commit", "-qm", "seed")
        self.commit = git(source, "rev-parse", "HEAD").stdout.strip()
        self.url = source.as_uri()

    def test_a_unittest_project_is_detected_run_narrowed_and_judged(self):
        item = entry(git=self.url, commit=self.commit)
        seen = setup_sweep.observe(item, self.folder / "out")
        self.assertEqual(seen.get("error"), None, seen)
        self.assertEqual((seen["runner"], seen["base"]), ("unittest", "passing"), seen["notes"])
        self.assertEqual(seen["tests"]["passed"], 3)
        self.assertEqual(len(seen["targeted_tests"]), 2)
        self.assertTrue(seen["targeted"], seen["notes"])
        self.assertTrue(seen["mutation"])
        self.assertEqual(setup_sweep.differences(item, {**seen, "coverage": None}), [])

    def test_a_suite_that_names_no_test_is_measured_through_its_own_command_after_it_ran(self):
        # make reports only an exit code, so nothing is narrowed and the proof measures the suite's own
        # command. A native tool (JaCoCo, gcov) reads what that command's run left, so it runs first.
        source = self.folder / "make"
        source.mkdir()
        (source / "Makefile").write_text("test:\n\ttouch ran-by-suite\n")
        git(source, "init", "-q")
        git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(source, "add", ".")
        git(source, "commit", "-qm", "seed")
        commit = git(source, "rev-parse", "HEAD").stdout.strip()
        asked = []

        def prepare(framework, command, tree, evidence):
            asked.append((command, (Path(tree) / "ran-by-suite").is_file()))
            return None

        with unittest.mock.patch.object(setup_sweep.diff_coverage, "prepare", prepare):
            seen = setup_sweep.observe(entry(git=source.as_uri(), commit=commit), self.folder / "out")
        self.assertEqual((seen["runner"], seen["base"], seen["targeted"]), ("make", "passing", False), seen)
        self.assertEqual([(seen["command"], True)], asked)

    def test_a_failing_prepare_step_is_the_repository_s_error(self):
        item = entry(git=self.url, commit=self.commit, prepare=["exit 3"])
        seen = setup_sweep.observe(item, self.folder / "out")
        self.assertIn("prepare: exit 3: exit 3", seen["error"])

    def test_a_pin_the_source_does_not_have_is_a_fetch_error(self):
        seen = setup_sweep.observe(entry(git=self.url, commit="1" * 40), self.folder / "out")
        self.assertTrue(seen["error"].startswith("fetch:"), seen)

    def test_the_command_line_writes_results_and_fails_on_a_difference(self):
        repos = self.folder / "repos.json"
        item = entry(git=self.url, commit=self.commit, expect={**EXPECT, "runner": "pytest"})
        repos.write_text(json.dumps({"repositories": [item]}))
        out = self.folder / "cli"
        code = setup_sweep.main(["run", "--repos", str(repos), "--out", str(out)])
        self.assertEqual(code, 1)
        results = json.loads((out / "results.json").read_text())
        self.assertEqual(results[0]["problems"], ["runner: expected 'pytest', saw 'unittest'"])
        self.assertIn("| demo | python | unittest | passing | 3 |", (out / "summary.md").read_text())
        self.assertFalse((out / "demo" / "checkout").exists())

    def test_a_difference_carries_the_end_of_its_prepare_log_into_the_job_output(self):
        # #4212: the job log is what stays readable when the uploaded artifacts are not.
        repos = self.folder / "repos.json"
        expect = {**EXPECT, "base": "failing"}
        differing = entry(git=self.url, commit=self.commit, prepare=["echo WARN skipped optional dependency"])
        matching = entry(id="same", git=self.url, commit=self.commit, prepare=["echo installed"])
        repos.write_text(json.dumps({"repositories": [{**differing, "expect": expect}, matching]}))
        out = self.folder / "tail"
        self.assertEqual(setup_sweep.main(["run", "--repos", str(repos), "--out", str(out)]), 1)
        results = {row["id"]: row for row in json.loads((out / "results.json").read_text())}
        self.assertIn(
            "prepare tail: $ echo WARN skipped optional dependency\nWARN skipped optional dependency\n",
            results["demo"]["notes"],
        )
        self.assertEqual(results["same"]["notes"], [])


class Gate1CandidateHarnessTests(unittest.TestCase):
    """Gate 1 candidate-package isolation, executed sampled mutants, negative controls, and parity."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="setup-sweep-gate1-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.sweep = ROOT / "tools" / "setup_sweep.py"

    def _build_working_proof_candidate(self, dest: Path) -> Path:
        """Build a standalone ``cand_autocode/proof/`` package with the real pure Python mutator."""
        pkg = setup_sweep._build_zero_kill_candidate(dest, mode="noop")
        shutil.copy2(ROOT / "tools" / "autocode_mutants.py", pkg / "proof" / "mutants.py")
        return pkg

    def test_negative_controls_cli_passes_all_five_checks(self):
        out = self.folder / "neg"
        code = setup_sweep.main(["negative-controls", "--out", str(out)])
        self.assertEqual(0, code)
        report = json.loads((out / "negative_controls.json").read_text(encoding="utf-8"))
        self.assertTrue(report["passed"], report)
        for name in (
            "import_broken_candidate",
            "legacy_tools_leak_candidate",
            "zero_kill_noop_mutator",
            "zero_kill_surviving_mutator",
            "positive_canary",
        ):
            self.assertTrue(report["checks"][name]["passed"], report["checks"][name])
        self.assertGreaterEqual(report["checks"]["positive_canary"]["mutation_sample"]["killed"], 1)

    def test_candidate_package_end_to_end_isolation_sampled_mutants_and_parity(self):
        canary = setup_sweep._make_canary_repo(self.folder)
        repos = self.folder / "repos.json"
        repos.write_text(json.dumps({"repositories": [canary]}), encoding="utf-8")

        # Baseline using legacy tools/ (coverage masked via monkeypatch-free direct baseline rows).
        base_out = self.folder / "base-out"
        cand_pkg = self._build_working_proof_candidate(self.folder / "good-cand")

        poison_env = {**os.environ, "PYTHONPATH": str(ROOT / "tools")}
        r_base = subprocess.run(
            [sys.executable, str(self.sweep), "run", "--repos", str(repos), "--out", str(base_out)],
            capture_output=True,
            text=True,
            check=False,
        )
        base_rows = json.loads((base_out / "results.json").read_text(encoding="utf-8"))
        # Normalize baseline coverage to None so our minimal candidate (diff_coverage.prepare -> None) matches.
        for row in base_rows:
            row["coverage"] = None
            row["problems"] = []
        norm_base = self.folder / "base-norm.json"
        norm_base.write_text(json.dumps(base_rows), encoding="utf-8")

        cand_out = self.folder / "cand-out"
        r_cand = subprocess.run(
            [
                sys.executable,
                str(self.sweep),
                "run",
                "--repos",
                str(repos),
                "--out",
                str(cand_out),
                "--candidate-package",
                str(cand_pkg),
                "--baseline-results",
                str(norm_base),
            ],
            capture_output=True,
            text=True,
            env=poison_env,
            check=False,
        )
        self.assertEqual(0, r_cand.returncode, f"stdout={r_cand.stdout}\nstderr={r_cand.stderr}\nbase={r_base.stdout}")
        cand_rows = json.loads((cand_out / "results.json").read_text(encoding="utf-8"))
        manifest = json.loads((cand_out / "manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest["negative_controls"]["passed"])
        self.assertTrue(manifest["parity"]["passed"])
        self.assertTrue(manifest["candidate"]["isolated"])
        self.assertTrue(cand_rows[0]["candidate_tree_sha"])
        self.assertNotEqual(cand_rows[0]["candidate_tree_sha"], base_rows[0]["candidate_tree_sha"])
        self.assertTrue(cand_rows[0]["mutation"])
        self.assertGreaterEqual(cand_rows[0]["mutation_sample"]["executed"], 1)
        self.assertGreaterEqual(cand_rows[0]["mutation_sample"]["killed"], 1)

    def test_candidate_package_blocks_broken_transitive_leak_and_zero_kill_mutators(self):
        canary = setup_sweep._make_canary_repo(self.folder)
        repos = self.folder / "repos.json"
        repos.write_text(json.dumps({"repositories": [canary]}), encoding="utf-8")
        poison_env = {**os.environ, "PYTHONPATH": str(ROOT / "tools")}

        # 1. Import-broken candidate.
        broken = self.folder / "broken"
        broken.mkdir()
        (broken / "autocode_verify.py").write_text("def broken(:\n", encoding="utf-8")
        r_broken = subprocess.run(
            [
                sys.executable,
                str(self.sweep),
                "run",
                "--repos",
                str(repos),
                "--out",
                str(self.folder / "out-broken"),
                "--candidate-package",
                str(broken),
            ],
            capture_output=True,
            text=True,
            env=poison_env,
            check=False,
        )
        self.assertEqual(1, r_broken.returncode)

        # 2. Transitive sys.path leakage candidate (manually injects tools/ inside a wrapper module).
        sneaky = self._build_working_proof_candidate(self.folder / "sneaky")
        tools_literal = repr(str((ROOT / "tools").resolve()))
        (sneaky / "proof" / "diff_coverage.py").write_text(
            f"import sys\nsys.path.insert(0, {tools_literal})\nimport autocode_util\n"
            "def prepare(*_a, **_k): return None\ndef parse(*_a, **_k): return {}, {}\n",
            encoding="utf-8",
        )
        r_sneaky = subprocess.run(
            [
                sys.executable,
                str(self.sweep),
                "run",
                "--repos",
                str(repos),
                "--out",
                str(self.folder / "out-sneaky"),
                "--candidate-package",
                str(sneaky),
                "--skip-negative-controls",
            ],
            capture_output=True,
            text=True,
            env=poison_env,
            check=False,
        )
        self.assertEqual(1, r_sneaky.returncode)
        sneaky_rows = json.loads((self.folder / "out-sneaky" / "results.json").read_text(encoding="utf-8"))
        self.assertIn("transitive legacy tools/ leakage", sneaky_rows[0]["error"])

        # 3. Zero-kill noop and comment-only mutator candidates must both fail Gate 1 pre-checks.
        for mode in ("noop", "comment"):
            bad_pkg = setup_sweep._build_zero_kill_candidate(self.folder / f"zero-{mode}", mode=mode)
            r_bad = subprocess.run(
                [
                    sys.executable,
                    str(self.sweep),
                    "run",
                    "--repos",
                    str(repos),
                    "--out",
                    str(self.folder / f"out-{mode}"),
                    "--candidate-package",
                    str(bad_pkg),
                ],
                capture_output=True,
                text=True,
                env=poison_env,
                check=False,
            )
            self.assertEqual(1, r_bad.returncode, f"mode={mode} unexpectedly passed: {r_bad.stdout}")

    def test_sampled_mutants_execute_on_go_and_skip_non_narrowable_make(self):
        # Non-narrowable make repo -> eligible=False, executed=0, mutation=False.
        mk_repo = self.folder / "make-repo"
        mk_repo.mkdir()
        (mk_repo / "Makefile").write_text("test:\n\t@true\n", encoding="utf-8")
        git(mk_repo, "init", "-q")
        git(mk_repo, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(mk_repo, "add", ".")
        git(mk_repo, "commit", "-qm", "seed")
        mk_commit = git(mk_repo, "rev-parse", "HEAD").stdout.strip()
        seen_mk = setup_sweep.observe(
            entry(id="mk", language="c", git=mk_repo.as_uri(), commit=mk_commit), self.folder / "mk-out"
        )
        self.assertFalse(seen_mk["mutation"])
        self.assertFalse(seen_mk["mutation_sample"]["eligible"])
        self.assertEqual(0, seen_mk["mutation_sample"]["executed"])

        if not shutil.which("go"):
            self.skipTest("go binary not installed")
        go_repo = self.folder / "go-repo"
        go_repo.mkdir()
        (go_repo / "go.mod").write_text("module example.com/pricing\n\ngo 1.21\n", encoding="utf-8")
        (go_repo / "pricing.go").write_text(
            "package pricing\n\nfunc Fee(cents int) int {\n\tif cents >= 5000 {\n\t\treturn 0\n\t}\n\treturn 499\n}\n",
            encoding="utf-8",
        )
        (go_repo / "pricing_test.go").write_text(
            'package pricing\n\nimport "testing"\n\n'
            'func TestFree(t *testing.T) { if Fee(5000) != 0 { t.Fatal("want 0") } }\n'
            'func TestPaid(t *testing.T) { if Fee(1000) != 499 { t.Fatal("want 499") } }\n',
            encoding="utf-8",
        )
        git(go_repo, "init", "-q")
        git(go_repo, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(go_repo, "add", ".")
        git(go_repo, "commit", "-qm", "seed")
        go_commit = git(go_repo, "rev-parse", "HEAD").stdout.strip()
        seen_go = setup_sweep.observe(
            entry(id="go-demo", language="go", git=go_repo.as_uri(), commit=go_commit), self.folder / "go-out"
        )
        self.assertEqual(
            ("go", "passing", True, True),
            (seen_go["runner"], seen_go["base"], seen_go["targeted"], seen_go["mutation"]),
        )
        self.assertGreaterEqual(seen_go["mutation_sample"]["executed"], 1)
        self.assertGreaterEqual(seen_go["mutation_sample"]["killed"], 1)

    def test_compare_parity_gates_eligible_executed_killed_and_per_repo_regressions(self):
        base_rows = [
            {
                "id": "r1",
                "runner": "unittest",
                "base": "passing",
                "targeted": True,
                "mutation": True,
                "coverage": "coverage.py",
                "mutation_sample": {"eligible": True, "executed": 3, "killed": 2, "noop": 0},
            },
            {
                "id": "r2",
                "runner": "make",
                "base": "passing",
                "targeted": False,
                "mutation": False,
                "coverage": None,
                "mutation_sample": {"eligible": False, "executed": 0, "killed": 0, "noop": 0},
            },
        ]
        cand_rows = [
            {
                "id": "r1",
                "runner": "unittest",
                "base": "passing",
                "targeted": True,
                "mutation": True,
                "coverage": "coverage.py",
                "mutation_sample": {"eligible": True, "executed": 3, "killed": 2, "noop": 0},
            },
            {
                "id": "r2",
                "runner": "make",
                "base": "passing",
                "targeted": False,
                "mutation": False,
                "coverage": None,
                "mutation_sample": {"eligible": False, "executed": 0, "killed": 0, "noop": 0},
            },
        ]
        ok = setup_sweep.compare_parity(base_rows, cand_rows)
        self.assertTrue(ok["passed"], ok)
        self.assertEqual(1, ok["candidate_counts"]["eligible_mutation_repos"])
        self.assertEqual(1, ok["candidate_counts"]["executed_mutant_repos"])
        self.assertEqual(1, ok["candidate_counts"]["killed_mutant_repos"])

        regressed = [
            {
                **base_rows[0],
                "mutation": False,
                "mutation_sample": {"eligible": True, "executed": 0, "killed": 0, "noop": 0},
            },
            base_rows[1],
        ]
        bad = setup_sweep.compare_parity(base_rows, regressed)
        self.assertFalse(bad["passed"])
        self.assertTrue(any("executed_mutant_repos" in msg for msg in bad["regressions"]))
        self.assertTrue(any("killed_mutant_repos" in msg for msg in bad["regressions"]))
        self.assertTrue(any("r1: mutation regressed" in msg for msg in bad["regressions"]))

    def test_sampled_mutation_kills_require_a_reported_failure(self):
        chosen = ["suite::test_changed"]
        for receipt, expected in (
            ({"exit_code": 2, "results": None}, "not_run"),
            ({"exit_code": 1, "results": {"failed": ["suite::test_other"]}}, "not_run"),
            ({"exit_code": 1, "results": {"failed": chosen}}, "killed"),
            ({"exit_code": 0, "results": {"passed": chosen}}, "survived"),
            ({"exit_code": None, "timed_out": True}, "timeout"),
        ):
            with self.subTest(receipt=receipt):
                self.assertEqual(expected, setup_sweep._sample_outcome(receipt, chosen))

    def test_parity_accepts_identical_surviving_samples(self):
        row = {"id": "demo", "mutation": True, "mutation_sample": {"executed": 3, "killed": 0}}
        self.assertTrue(setup_sweep.compare_parity([row], [row])["passed"])
        killed = {**row, "mutation_sample": {"executed": 3, "killed": 1}}
        self.assertFalse(setup_sweep.compare_parity([killed], [row])["passed"])

    def test_bounded_python_mutant_memory_sets_and_restores_linux_rlimit_as(self):
        import resource

        calls = []
        orig = (resource.RLIM_INFINITY, resource.RLIM_INFINITY)
        with (
            unittest.mock.patch.object(setup_sweep.sys, "platform", "linux"),
            unittest.mock.patch.object(resource, "getrlimit", return_value=orig),
            unittest.mock.patch.object(resource, "setrlimit", side_effect=lambda k, v: calls.append((k, v))),
        ):
            with setup_sweep._bounded_python_mutant_memory(enabled=True):
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0], (resource.RLIMIT_AS, (3 * 1024**3, resource.RLIM_INFINITY)))
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], (resource.RLIMIT_AS, orig))


if __name__ == "__main__":
    unittest.main()
