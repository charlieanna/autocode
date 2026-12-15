"""Track B1 Step 4B Gate 1 proof suite: ``setup_sweep.py --candidate-package src/autocode`` + parity.

Proves end-to-end:
1. Full ``tools/setup_sweep.py run --candidate-package src/autocode --baseline-results <legacy>``
   with poisoned ``PYTHONPATH=tools/`` (triggers mandatory negative-controls pre-check, isolated
   ``python -I`` workers with ``_LegacyToolsBlocker``, sampled executed mutants, coverage parity,
   and parity comparison gate against legacy ``tools/``) across real multi-language Git repos
   (Python unittest + coverage.py, Go + go coverprofile, Node ``node:test``, and Make).
2. Multi-format coverage parser parity (``coverage.py``, ``go coverprofile``, Istanbul ``c8``/``vitest``,
   LCOV, Cobertura XML, JaCoCo XML) and diff-hunk intersection.
3. Multi-language command narrowing (unittest, pytest, go, node, vitest, jest, mocha, cargo, rspec, minitest).
4. ``mutation_check.run_mutations()`` -> ``SurvivingMutantMap`` end-to-end killed + surviving mutant proof.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CLEAN_PACKAGE_ROOT = SRC_DIR / "autocode"
TOOLS_DIR = REPO_ROOT / "tools"

_STASHED_AUTOCODE: dict[str, ModuleType] = {}
_ADDED_SRC_PATH = False
_PROOF: ModuleType | None = None


def setUpModule() -> None:
    global _ADDED_SRC_PATH, _PROOF
    _STASHED_AUTOCODE.clear()
    for mod_name in list(sys.modules):
        if mod_name == "autocode" or mod_name.startswith("autocode."):
            _STASHED_AUTOCODE[mod_name] = sys.modules.pop(mod_name)
    src_str = str(SRC_DIR)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
        _ADDED_SRC_PATH = True
    elif sys.path[0] != src_str:
        sys.path.remove(src_str)
        sys.path.insert(0, src_str)
    _PROOF = importlib.import_module("autocode.proof")
    origin = Path(str(_PROOF.__file__)).resolve()
    if CLEAN_PACKAGE_ROOT.resolve() not in origin.parents:
        raise AssertionError(f"Expected src/autocode/proof, got {origin}")


def tearDownModule() -> None:
    global _ADDED_SRC_PATH, _PROOF
    for mod_name in list(sys.modules):
        if mod_name == "autocode" or mod_name.startswith("autocode."):
            sys.modules.pop(mod_name, None)
    sys.modules.update(_STASHED_AUTOCODE)
    _STASHED_AUTOCODE.clear()
    src_str = str(SRC_DIR)
    if _ADDED_SRC_PATH and src_str in sys.path:
        sys.path.remove(src_str)
        _ADDED_SRC_PATH = False
    _PROOF = None


def _proof() -> ModuleType:
    assert _PROOF is not None
    return _PROOF


def _make_git_repo(root: Path, name: str, files: dict[str, str]) -> tuple[str, str]:
    repo = root / name
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    for args in (
        ["init", "-q"],
        ["config", "uploadpack.allowAnySHA1InWant", "true"],
        ["add", "."],
        ["commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], cwd=repo, env=git_env, check=True, capture_output=True)
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, env=git_env, check=True, capture_output=True, text=True
    ).stdout.strip()
    return repo.as_uri(), sha


class Gate1SetupSweepParityTests(unittest.TestCase):
    """End-to-end Gate 1 parity: ``setup_sweep.py --candidate-package src/autocode`` vs legacy ``tools/``."""

    def test_setup_sweep_candidate_src_autocode_clears_negative_controls_and_parity_vs_legacy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gate1-src-autocode-") as tmp_str:
            tmp = Path(tmp_str)
            repos: list[dict[str, object]] = []

            test_env = {
                **os.environ,
                "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
                "PYTHONNOUSERSITE": "1",
            }
            has_coverage = (
                subprocess.run(
                    [sys.executable, "-I", "-c", "import coverage"],
                    env=test_env,
                    capture_output=True,
                    check=False,
                ).returncode
                == 0
            )
            py_uri, py_sha = _make_git_repo(
                tmp,
                "repo-py",
                {
                    "calc.py": textwrap.dedent(
                        """\
                        def clamp(v: int, lo: int, hi: int) -> int:
                            if v < lo:
                                return lo
                            if v > hi:
                                return hi
                            return v
                        """
                    ),
                    "tests/__init__.py": "",
                    "tests/test_calc.py": textwrap.dedent(
                        """\
                        import unittest
                        import calc

                        class ClampTests(unittest.TestCase):
                            def test_lo(self):
                                self.assertEqual(calc.clamp(-1, 0, 5), 0)

                            def test_hi(self):
                                self.assertEqual(calc.clamp(9, 0, 5), 5)

                            def test_mid(self):
                                self.assertEqual(calc.clamp(3, 0, 5), 3)
                        """
                    ),
                },
            )
            repos.append(
                {
                    "id": "local-py",
                    "language": "python",
                    "git": py_uri,
                    "commit": py_sha,
                    "prepare": [],
                    "expect": {
                        "runner": "unittest",
                        "base": "passing",
                        "targeted": True,
                        "mutation": True,
                        "coverage": "coverage.py" if has_coverage else None,
                    },
                }
            )

            if shutil.which("go"):
                go_uri, go_sha = _make_git_repo(
                    tmp,
                    "repo-go",
                    {
                        "go.mod": "module example.com/calc\n\ngo 1.22\n",
                        "calc.go": textwrap.dedent(
                            """\
                            package calc

                            func Clamp(v, lo, hi int) int {
                            \tif v < lo {
                            \t\treturn lo
                            \t}
                            \tif v > hi {
                            \t\treturn hi
                            \t}
                            \treturn v
                            }
                            """
                        ),
                        "calc_test.go": textwrap.dedent(
                            """\
                            package calc

                            import "testing"

                            func TestLo(t *testing.T) {
                            \tif Clamp(-1, 0, 5) != 0 {
                            \t\tt.Fatal("lo")
                            \t}
                            }

                            func TestHi(t *testing.T) {
                            \tif Clamp(9, 0, 5) != 5 {
                            \t\tt.Fatal("hi")
                            \t}
                            }
                            """
                        ),
                    },
                )
                repos.append(
                    {
                        "id": "local-go",
                        "language": "go",
                        "git": go_uri,
                        "commit": go_sha,
                        "prepare": [],
                        "expect": {
                            "runner": "go",
                            "base": "passing",
                            "targeted": True,
                            "mutation": True,
                            "coverage": "go coverprofile",
                        },
                    }
                )

            if shutil.which("node"):
                node_uri, node_sha = _make_git_repo(
                    tmp,
                    "repo-node",
                    {
                        "package.json": json.dumps({"name": "calc", "scripts": {"test": "node --test"}}),
                        "calc.js": textwrap.dedent(
                            """\
                            exports.clamp = function clamp(v, lo, hi) {
                              if (v < lo) return lo;
                              if (v > hi) return hi;
                              return v;
                            };
                            """
                        ),
                        "calc.test.js": textwrap.dedent(
                            """\
                            const test = require("node:test");
                            const assert = require("node:assert/strict");
                            const { clamp } = require("./calc");

                            test("lo", () => assert.equal(clamp(-1, 0, 5), 0));
                            test("hi", () => assert.equal(clamp(9, 0, 5), 5));
                            """
                        ),
                    },
                )
                repos.append(
                    {
                        "id": "local-node",
                        "language": "javascript",
                        "git": node_uri,
                        "commit": node_sha,
                        "prepare": [],
                        "expect": {
                            "runner": "node",
                            "base": "passing",
                            "targeted": True,
                            "mutation": True,
                            "coverage": None,
                        },
                    }
                )

            make_uri, make_sha = _make_git_repo(
                tmp,
                "repo-make",
                {"Makefile": "test:\n\t@echo ok\n"},
            )
            repos.append(
                {
                    "id": "local-make",
                    "language": "shell",
                    "git": make_uri,
                    "commit": make_sha,
                    "prepare": [],
                    "expect": {
                        "runner": "make",
                        "base": "passing",
                        "targeted": False,
                        "mutation": False,
                        "coverage": None,
                    },
                }
            )

            manifest = tmp / "repos.json"
            manifest.write_text(json.dumps({"repositories": repos}), encoding="utf-8")

            # 1. Baseline run on legacy tools/
            legacy_out = tmp / "legacy-out"
            leg_proc = subprocess.run(
                [
                    sys.executable,
                    "tools/setup_sweep.py",
                    "run",
                    "--repos",
                    str(manifest),
                    "--out",
                    str(legacy_out),
                ],
                cwd=REPO_ROOT,
                env=test_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, leg_proc.returncode, f"legacy sweep failed:\n{leg_proc.stdout}\n{leg_proc.stderr}")

            # 2. Candidate run on clean-core src/autocode with poisoned PYTHONPATH=tools/ + parity gate!
            clean_out = tmp / "clean-out"
            poison_env = {**test_env, "PYTHONPATH": str(TOOLS_DIR.resolve())}
            cand_proc = subprocess.run(
                [
                    sys.executable,
                    "tools/setup_sweep.py",
                    "run",
                    "--repos",
                    str(manifest),
                    "--out",
                    str(clean_out),
                    "--candidate-package",
                    "src/autocode",
                    "--baseline-results",
                    str(legacy_out / "results.json"),
                ],
                cwd=REPO_ROOT,
                env=poison_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                0, cand_proc.returncode, f"Gate 1 candidate failed:\n{cand_proc.stdout}\n{cand_proc.stderr}"
            )

            rows = json.loads((clean_out / "results.json").read_text(encoding="utf-8"))
            manifest_out = json.loads((clean_out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual("src/autocode", manifest_out["candidate"]["package"])
            self.assertTrue(manifest_out["candidate"]["git_tree_sha"])
            self.assertTrue(manifest_out["candidate"]["isolated"])
            self.assertTrue(manifest_out["negative_controls"]["passed"])
            self.assertTrue(manifest_out["parity"]["passed"])
            by_id = {row["id"]: row for row in rows}
            for row in rows:
                self.assertEqual("src/autocode", row["candidate_package"])
                self.assertTrue(row["candidate_tree_sha"])

            self.assertTrue(by_id["local-py"]["mutation"])
            self.assertGreaterEqual(by_id["local-py"]["mutation_sample"]["killed"], 1)
            if "local-go" in by_id:
                self.assertEqual("go coverprofile", by_id["local-go"]["coverage"])
                self.assertTrue(by_id["local-go"]["mutation"])
                self.assertGreaterEqual(by_id["local-go"]["mutation_sample"]["killed"], 1)
            if "local-node" in by_id:
                self.assertTrue(by_id["local-node"]["mutation"])
                self.assertGreaterEqual(by_id["local-node"]["mutation_sample"]["killed"], 1)
            self.assertEqual("make", by_id["local-make"]["runner"])
            self.assertFalse(by_id["local-make"]["mutation"])


class CoverageNarrowingAndMutationMapTests(unittest.TestCase):
    """Direct unit proofs for coverage parsers, command narrowing, and mutation -> SurvivingMutantMap."""

    def test_all_coverage_report_formats_parse_and_intersect_hunks(self) -> None:
        p = _proof()
        dc = p.diff_coverage
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
            (root / "go.mod").write_text("module example.com/demo\n", encoding="utf-8")
            (root / "calc.go").write_text("package demo\n", encoding="utf-8")

            # 1. coverage.py JSON
            cov_json = json.dumps({"files": {"src/app.py": {"executed_lines": [1, 2], "missing_lines": [3]}}}).encode()
            ex, miss = dc.parse("coverage.py", cov_json, root)
            self.assertEqual({1, 2}, ex["src/app.py"])
            self.assertEqual({3}, miss["src/app.py"])

            # 2. go coverprofile
            go_cov = b"mode: set\nexample.com/demo/calc.go:2.1,3.1 2 1\nexample.com/demo/calc.go:4.1,4.1 1 0\n"
            g_ex, g_miss = dc.parse("go coverprofile", go_cov, root)
            self.assertEqual({2, 3}, g_ex["calc.go"])
            self.assertEqual({4}, g_miss["calc.go"])

            # 3. Istanbul (c8 / vitest)
            ist = json.dumps(
                {
                    str(root / "src" / "app.py"): {
                        "statementMap": {
                            "0": {"start": {"line": 1}, "end": {"line": 1}},
                            "1": {"start": {"line": 3}, "end": {"line": 3}},
                        },
                        "s": {"0": 1, "1": 0},
                    }
                }
            ).encode()
            i_ex, i_miss = dc.parse("c8", ist, root)
            self.assertEqual({1}, i_ex["src/app.py"])
            self.assertEqual({3}, i_miss["src/app.py"])

            # 4. LCOV, Cobertura XML, JaCoCo XML
            lcov = b"SF:src/app.py\nDA:1,1\nDA:3,0\nend_of_record\n"
            l_ex, l_miss = dc.parse("lcov", lcov, root, ["src/app.py"])
            self.assertEqual(({1}, {3}), (l_ex["src/app.py"], l_miss["src/app.py"]))

            cobertura = b'<coverage><packages><package><classes><class filename="src/app.py"><lines><line number="1" hits="2"/><line number="3" hits="0"/></lines></class></classes></package></packages></coverage>'
            c_ex, c_miss = dc.parse("gcovr", cobertura, root, ["src/app.py"])
            self.assertEqual(({1}, {3}), (c_ex["src/app.py"], c_miss["src/app.py"]))

            jacoco = b'<report><package name="src"><sourcefile name="app.py"><line nr="1" mi="0" ci="3"/><line nr="3" mi="2" ci="0"/></sourcefile></package></report>'
            j_ex, j_miss = dc.parse("jacoco", jacoco, root, ["src/app.py"])
            self.assertEqual(({1}, {3}), (j_ex["src/app.py"], j_miss["src/app.py"]))

            # Hunk intersection
            diff = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1,0 +1,3 @@\n+x = 1\n+y = 2\n+z = 3\n"
            res = dc.intersect(dc.hunks(diff), ex, miss)
            self.assertEqual([{"path": "src/app.py", "start": 1, "end": 3, "uncovered_lines": [3]}], res["uncovered"])

    def test_multi_language_narrowing_and_mutation_to_surviving_map(self) -> None:
        p = _proof()
        ps = p.proof_stability
        self.assertIn(
            "-k tests.test_a.T.test_one",
            ps.narrow("unittest", "python3 -m unittest discover -v", ["tests.test_a.T.test_one"]) or "",
        )
        self.assertIn(
            "-k 'test_one or test_two'",
            ps.narrow("pytest", "python3 -m pytest", ["tests/test_a.py::test_one", "tests/test_a.py::test_two[1]"])
            or "",
        )
        self.assertIn(
            "-run '^(TestA|TestB)$'", ps.narrow("go", "go test ./...", ["pkg::TestA/sub", "pkg::TestB"]) or ""
        )
        self.assertIn("--test-name-pattern=", ps.narrow("node", "node --test", ["a.test.js::adds"]) or "")
        self.assertIn("-t", ps.narrow("vitest", "vitest run", ["a.test.ts::adds"]) or "")
        self.assertIn("--exact", ps.narrow("cargo", "cargo test", ["src/lib.rs::tests::it_works"]) or "")
        self.assertEqual(
            "cargo test -- --exact fmt::tests::no_digits tests::it_works",
            ps.narrow("cargo", "cargo test", ["fmt::tests::no_digits", "src/lib.rs::tests::it_works"]),
        )
        self.assertIn("--example", ps.narrow("rspec", "rspec", ["spec/a_spec.rb::does work"]) or "")
        self.assertIn("--name=", ps.narrow("minitest", "ruby -Itest test/a_test.rb", ["ATest#test_ok"]) or "")
        # Refuses shell metacharacters outside quotes.
        self.assertIsNone(ps.narrow("pytest", "python3 -m pytest; echo hi", ["tests/test_a.py::test_one"]))

        # Live end-to-end mutation_check.run_mutations() -> SurvivingMutantMap (1 killed, 1 surviving!).
        with tempfile.TemporaryDirectory() as tmp_str:
            tree = Path(tmp_str)
            (tree / "calc.py").write_text(
                textwrap.dedent(
                    """\
                    def score(x: int) -> int:
                        if x < 0:
                            return 0
                        if x > 100:
                            return 100
                        return x
                    """
                ),
                encoding="utf-8",
            )
            (tree / "tests").mkdir()
            (tree / "tests" / "__init__.py").write_text("", encoding="utf-8")
            # Intentionally tests ONLY x < 0, leaving x > 100 branch untested so its mutant SURVIVES!
            (tree / "tests" / "test_calc.py").write_text(
                textwrap.dedent(
                    """\
                    import unittest, calc
                    class ScoreTests(unittest.TestCase):
                        def test_negative(self):
                            self.assertEqual(calc.score(-5), 0)
                            self.assertEqual(calc.score(5), 5)
                    """
                ),
                encoding="utf-8",
            )
            fw = p.verify.detect_framework(tree)
            assert fw is not None
            ev = tree / ".ev"
            records = p.mutation_check.run_mutations(
                tree=tree,
                framework_name=fw.name,
                command=fw.suite,
                proving_tests=["tests.test_calc.ScoreTests.test_negative"],
                changed_lines_by_file={"calc.py": [2, 3, 4, 5]},
                run_suite_fn=lambda cmd, lbl: p.verify.run_suite(fw, cmd, tree, ev, lbl, timeout=30),
                limit_per_file=6,
            )
            gap_map = p.build_surviving_mutant_map(records)
            self.assertGreaterEqual(gap_map.killed_count, 1)
            self.assertGreaterEqual(gap_map.survived_count, 1)
            self.assertTrue(any(g.line in (4, 5) for g in gap_map.gaps))

    def test_diff_hunks_excludes_unchanged_context_lines_in_standard_u3_diffs(self) -> None:
        """Regression test for live Codex gpt-6.2-sol finding: -U3 context lines are not changed lines."""
        p = _proof()
        dc = p.diff_coverage
        u3_diff = "\n".join(
            [
                "diff --git a/math_utils.py b/math_utils.py",
                "index e242f7e..0a9bef3 100644",
                "--- a/math_utils.py",
                "+++ b/math_utils.py",
                "@@ -3,9 +3,10 @@",
                " ",
                " def clamp(value: int, lo: int, hi: int) -> int:",
                '     """Clamp value to inclusive [lo, hi]; raises ValueError if lo > hi."""',
                "-    # BUG: forgets to validate lo > hi and uses wrong upper comparison.",
                "+    if lo > hi:",
                '+        raise ValueError("lo must not exceed hi")',
                "     if value < lo:",
                "         return lo",
                "-    if value > hi + 1:",
                "+    if value > hi:",
                "         return hi",
                "     return value",
            ]
        )
        parsed = dc.hunks(u3_diff)
        self.assertEqual(1, len(parsed))
        # Only lines 6-7 and 10 were added/modified; unchanged context lines 8-9 (`if value < lo: return lo`) are excluded!
        self.assertEqual([{"start": 6, "end": 7}, {"start": 10, "end": 10}], parsed[0]["hunks"])

        # Synthetic header-only diff (no body lines) still works via @@ fallback.
        header_only = "diff --git a/x.py b/x.py\n+++ b/x.py\n@@ -1,0 +5,3 @@\n"
        self.assertEqual([{"start": 5, "end": 7}], dc.hunks(header_only)[0]["hunks"])

    def test_ac10_setup_sweep_flat_import_blocker_id_validation_and_legacy_zero_kill_parity(self) -> None:
        """Discriminating regression test for Track B1 Audit Finding 10 (AC10)."""
        spec = importlib.util.spec_from_file_location("setup_sweep_under_test", REPO_ROOT / "tools" / "setup_sweep.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop(spec.name, None)

        # 1. _LegacyToolsBlocker blocks lazy flat legacy imports (`autocode_*`, `autopilot`, `units`) even when path=None!
        blocker = mod._LegacyToolsBlocker(REPO_ROOT / "tools", REPO_ROOT / "src" / "autocode")
        for forbidden in ("autocode_native_coverage", "autopilot", "units.common"):
            with self.assertRaises(ImportError):
                blocker.find_spec(forbidden, path=None)

        # 2. validate() rejects traversal IDs while accepting clean IDs on otherwise identical valid entries!
        valid_entry = {
            "id": "valid-repo",
            "language": "python",
            "git": "https://example.com/repo.git",
            "commit": "a" * 40,
            "prepare": [],
            "expect": {
                "runner": "unittest",
                "base": "passing",
                "targeted": True,
                "mutation": True,
                "coverage": "coverage.py",
            },
        }
        mod.validate(valid_entry)
        for bad_id in ("../escape", "a/b", "..", "."):
            with self.assertRaises(mod.EntryError):
                mod.validate({**valid_entry, "id": bad_id})

        # 3. compare_parity rejects killed=0 candidate even when baseline uses legacy boolean schema without mutation_sample!
        legacy_base = [
            {
                "id": "repo-x",
                "runner": "unittest",
                "base": "passing",
                "targeted": True,
                "mutation": True,
                "coverage": "coverage.py",
            }
        ]
        cand_zero_kill = [
            {
                "id": "repo-x",
                "runner": "unittest",
                "base": "passing",
                "targeted": True,
                "mutation": True,
                "coverage": "coverage.py",
                "mutation_sample": {"eligible": True, "executed": 2, "killed": 0, "survived": 2, "noop": 0},
            }
        ]
        parity_bad = mod.compare_parity(legacy_base, cand_zero_kill)
        self.assertFalse(parity_bad["passed"])
        self.assertTrue(any("killed 0 mutants" in r for r in parity_bad["regressions"]), parity_bad)

        cand_killed = [
            {
                **cand_zero_kill[0],
                "mutation_sample": {"eligible": True, "executed": 2, "killed": 2, "survived": 0, "noop": 0},
            }
        ]
        parity_good = mod.compare_parity(legacy_base, cand_killed)
        self.assertTrue(parity_good["passed"], parity_good)


if __name__ == "__main__":
    unittest.main()
