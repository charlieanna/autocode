"""Track B1 Step 4A proof suite: Tier 1A effective baseline, supersedes, guards, file-type rules, and mutator parity.

Proves:
1. Strict zero-``tools/`` isolation for ``src/autocode/proof/`` (subprocess ``python -I`` + blocker).
2. Zero-``.zip`` ``EffectiveBaseline`` with SHA-256-pinned ``base_patch`` overlay (real Git repo):
   - ``bugfix-superseded-test`` approved replacement -> PASS
   - unapproved replacement of an effective-base-overlaid test -> FAIL (regressed)
   - sneaky deletion of an unlisted original test -> FAIL (lost_tests)
   - vacuous test passing on unfixed base -> FAIL (no fail-to-pass)
   - tampered ``base_patch_sha256``, corrupt patch, and symlink escape -> fail-closed BaselineError
   - caller's Git index & worktree remain untouched; uncommitted/untracked candidate edits detected.
3. File-type-aware & pass-to-pass proof rules:
   - docs-only diff -> DOCS_ONLY (no fake code tests)
   - ``guard:`` named test & ``guard: run <cmd>`` pass-to-pass refactor -> PASS without failing-on-base
   - mixed RFC/Markdown + code diff -> deterministic code proof + doc_files surfaced for QA.
4. Source-bound ``SurvivingMutantMap`` (``(file, blob_sha256, line)`` tamper-evident ``gap_id``).
5. Exact side-by-side parity of ``src/autocode/proof/mutants.py`` & ``text_mutants.py`` vs legacy
   ``tools/autocode_mutants.py`` & ``tools/autocode_text_mutants.py`` across 8 languages.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import ModuleType

import autocode_mutants as legacy_mutants
import autocode_project_kinds as legacy_kinds
import autocode_text_mutants as legacy_text_mutants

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


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _make_git_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    return _git(repo, "rev-parse", "HEAD")


def _run_unittest_receipt(tree: Path):
    """Run real ``python -m unittest discover -v`` in ``tree`` and parse a normalized CommandReceipt."""
    p = _proof()
    cmd = f"{sys.executable} -m unittest discover -s tests -p 'test_*.py' -v"
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py", "-v"],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for line in output.splitlines():
        m = re.match(r"^(\S+)\s+\(([^)]+)\)\s+\.\.\.\s+(ok|FAIL|ERROR|skipped.*)$", line.strip())
        if not m:
            continue
        method, cls_path, status = m.group(1), m.group(2), m.group(3)
        tid = cls_path if cls_path.endswith(f".{method}") else f"{cls_path}.{method}"
        if status == "ok":
            passed.append(tid)
        elif status.startswith("skipped"):
            skipped.append(tid)
        else:
            failed.append(tid)
    complete = bool(re.search(r"^Ran \d+ tests? in ", output, re.M))
    return p.CommandReceipt(
        command=cmd,
        exit_code=proc.returncode,
        results=p.SuiteResults(
            passed=tuple(sorted(passed)),
            failed=tuple(sorted(failed)),
            skipped=tuple(sorted(skipped)),
            complete=complete,
        ),
        tail=output[-400:],
    )


class ProofIsolationTests(unittest.TestCase):
    def test_isolated_subprocess_imports_proof_with_zero_tools_modules(self) -> None:
        probe = f"""
import importlib, pathlib, sys
tools_dir = pathlib.Path({str(TOOLS_DIR.resolve())!r}).resolve()
src_dir = pathlib.Path({str(SRC_DIR.resolve())!r}).resolve()

class LegacyToolsBlocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "autocode_cli" or fullname.startswith(("autocode_cli.", "tools.", "autocode_")):
            raise ImportError(f"blocked legacy import: {{fullname}}")
        return None

sys.meta_path.insert(0, LegacyToolsBlocker())
sys.path = [str(src_dir), *[p for p in sys.path if pathlib.Path(p).resolve() != tools_dir]]

mod = importlib.import_module("autocode.proof")
assert hasattr(mod, "materialize_effective_base")
assert hasattr(mod, "judge_proof")
assert hasattr(mod, "python_mutants")
assert hasattr(mod, "text_mutants")

leaked = [
    (name, str(pathlib.Path(m.__file__).resolve()))
    for name, m in list(sys.modules.items())
    if getattr(m, "__file__", None) and pathlib.Path(m.__file__).resolve().is_relative_to(tools_dir)
]
assert not leaked, f"Leaked tools/ modules: {{leaked}}"
print("PROOF_ISOLATION_OK")
"""
        env = {**os.environ, "PYTHONPATH": str(TOOLS_DIR)}
        res = subprocess.run([sys.executable, "-I", "-c", probe], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(0, res.returncode, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("PROOF_ISOLATION_OK", res.stdout)


class Tier1AEffectiveBaseAndSupersedesTests(unittest.TestCase):
    """Real Git repo proof of Tier 1A #2: _effective_base + base_patch overlay + bugfix-superseded-test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="autocode-b1-proof-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        (self.repo / "tests").mkdir(parents=True)
        (self.repo / "shipping.py").write_text(
            textwrap.dedent(
                """\
                def shipping_fee(cents: int) -> int:
                    if cents > 5000:
                        return 0
                    return 499
                """
            ),
            encoding="utf-8",
        )
        (self.repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "tests" / "test_shipping.py").write_text(
            textwrap.dedent(
                """\
                import unittest
                import shipping

                class ShippingTests(unittest.TestCase):
                    def test_ten_dollar_order_fee(self):
                        self.assertEqual(shipping.shipping_fee(1000), 499)
                """
            ),
            encoding="utf-8",
        )
        _git(self.repo, "init", "-q")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-qm", "initial base")
        self.base_commit = _git(self.repo, "rev-parse", "HEAD")

        # Build a SHA-256-pinned base_patch that adds test_fifty_dollar_order_fee to tests/test_shipping.py
        # (reproducing simplification-architecture-plan.md:150 effective-baseline overlay walkthrough!).
        self.base_patch = textwrap.dedent(
            """\
            diff --git a/tests/test_shipping.py b/tests/test_shipping.py
            --- a/tests/test_shipping.py
            +++ b/tests/test_shipping.py
            @@ -4,3 +4,6 @@ import shipping
             class ShippingTests(unittest.TestCase):
                 def test_ten_dollar_order_fee(self):
                     self.assertEqual(shipping.shipping_fee(1000), 499)
            +
            +    def test_fifty_dollar_order_fee(self):
            +        self.assertEqual(shipping.shipping_fee(5000), 499)
            """
        ).encode("utf-8")
        self.base_patch_sha = hashlib.sha256(self.base_patch).hexdigest()

    def test_base_patch_sha_mismatch_corrupt_patch_and_symlink_escape_fail_closed(self) -> None:
        p = _proof()
        with self.assertRaises(p.BaselineError):
            p.materialize_effective_base(
                self.repo,
                self.base_commit,
                self.root / "s1",
                base_patch=self.base_patch,
                base_patch_sha256="0" * 64,
            )
        with self.assertRaises(p.BaselineError):
            p.materialize_effective_base(
                self.repo,
                self.base_commit,
                self.root / "s2",
                base_patch=b"not a valid unified diff\n",
            )
        # Symlink escaping workspace root must fail closed during diff/replay.
        outside = self.root / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        (self.repo / "escape_link.py").symlink_to(outside)
        baseline = p.materialize_effective_base(self.repo, self.base_commit, self.root / "s3")
        with self.assertRaises(p.BaselineError):
            p.diff_against_effective_base(baseline)

    def test_effective_base_overlay_supersedes_approved_vs_unapproved_vs_sneaky_deletion(self) -> None:
        p = _proof()
        status_before = _git(self.repo, "status", "--porcelain")

        # Materialize effective base = base_commit + pinned base_patch (zero .zip!).
        baseline = p.materialize_effective_base(
            self.repo,
            self.base_commit,
            self.root / "scratch",
            base_patch=self.base_patch,
            base_patch_sha256=self.base_patch_sha,
        )
        # Caller's Git status is completely untouched!
        self.assertEqual(status_before, _git(self.repo, "status", "--porcelain"))
        self.assertIn("tests/test_shipping.py", baseline.test_files)
        self.assertIn("test_fifty_dollar_order_fee", baseline.text_of("tests/test_shipping.py") or "")

        # Candidate fixes the bug (>= 5000 ships free) and replaces test_fifty_dollar_order_fee with
        # test_fifty_dollar_order_ships_free (uncommitted working-tree edits, like interactive verify --plan!).
        (self.repo / "shipping.py").write_text(
            textwrap.dedent(
                """\
                def shipping_fee(cents: int) -> int:
                    if cents >= 5000:
                        return 0
                    return 499
                """
            ),
            encoding="utf-8",
        )
        (self.repo / "tests" / "test_shipping.py").write_text(
            textwrap.dedent(
                """\
                import unittest
                import shipping

                class ShippingTests(unittest.TestCase):
                    def test_ten_dollar_order_fee(self):
                        self.assertEqual(shipping.shipping_fee(1000), 499)

                    def test_fifty_dollar_order_ships_free(self):
                        self.assertEqual(shipping.shipping_fee(5000), 0)
                """
            ),
            encoding="utf-8",
        )
        trees = p.build_replay_trees(baseline, self.root / "scratch")
        eb_receipt = _run_unittest_receipt(trees.effective_base)
        cand_receipt = _run_unittest_receipt(trees.candidate)
        b_ct_receipt = _run_unittest_receipt(trees.base_with_candidate_tests)
        c_bt_receipt = _run_unittest_receipt(trees.candidate_with_base_tests)

        base_texts = {path: baseline.text_of(path) or "" for path in baseline.test_files}
        approved_sup = [p.SupersededTest("tests/test_shipping.py", "test_fifty_dollar_order_fee", "AC1")]

        # 1. APPROVED supersedes -> PASS!
        v_pass = p.judge_proof(
            changes=trees.changes,
            candidate_receipt=cand_receipt,
            base_with_candidate_tests_receipt=b_ct_receipt,
            effective_base_receipt=eb_receipt,
            candidate_with_base_tests_receipt=c_bt_receipt,
            superseded=approved_sup,
            effective_base_texts=base_texts,
            roots=baseline.roots,
        )
        self.assertEqual("PASS", v_pass.status, f"failures={v_pass.failures}, unverified={v_pass.unverified}")
        self.assertTrue(any("test_fifty_dollar_order_ships_free" in t for t in v_pass.fail_to_pass))
        self.assertTrue(any("test_fifty_dollar_order_fee" in t for t in v_pass.superseded_matched))
        self.assertTrue(any("test_ten_dollar_order_fee" in t for t in v_pass.pass_to_pass))

        # 2. UNAPPROVED removal/replacement (supersedes=[]) -> FAIL!
        v_fail_unsup = p.judge_proof(
            changes=trees.changes,
            candidate_receipt=cand_receipt,
            base_with_candidate_tests_receipt=b_ct_receipt,
            effective_base_receipt=eb_receipt,
            candidate_with_base_tests_receipt=c_bt_receipt,
            superseded=[],
            effective_base_texts=base_texts,
            roots=baseline.roots,
        )
        self.assertEqual("FAIL", v_fail_unsup.status)
        self.assertTrue(any("test_fifty_dollar_order_fee" in t for t in v_fail_unsup.regressed_tests))

        # 3. Sneaky unapproved deletion of unlisted original test_ten_dollar_order_fee -> FAIL (lost_tests)!
        (self.repo / "tests" / "test_shipping.py").write_text(
            textwrap.dedent(
                """\
                import unittest
                import shipping

                class ShippingTests(unittest.TestCase):
                    def test_fifty_dollar_order_ships_free(self):
                        self.assertEqual(shipping.shipping_fee(5000), 0)
                """
            ),
            encoding="utf-8",
        )
        trees_sneaky = p.build_replay_trees(baseline, self.root / "scratch-sneaky")
        v_sneaky = p.judge_proof(
            changes=trees_sneaky.changes,
            candidate_receipt=_run_unittest_receipt(trees_sneaky.candidate),
            base_with_candidate_tests_receipt=_run_unittest_receipt(trees_sneaky.base_with_candidate_tests),
            effective_base_receipt=eb_receipt,
            candidate_with_base_tests_receipt=_run_unittest_receipt(trees_sneaky.candidate_with_base_tests),
            superseded=approved_sup,
            effective_base_texts=base_texts,
            roots=baseline.roots,
        )
        self.assertEqual("FAIL", v_sneaky.status)
        self.assertTrue(any("test_ten_dollar_order_fee" in t for t in v_sneaky.lost_tests))

        # 4. Incomplete per-test results NEVER allow supersedes to waive a failing original suite!
        incomplete_c_bt = p.CommandReceipt(
            command="unittest",
            exit_code=1,
            results=p.SuiteResults(
                failed=("tests.test_shipping.ShippingTests.test_fifty_dollar_order_fee",), complete=False
            ),
        )
        v_incomplete = p.judge_proof(
            changes=trees.changes,
            candidate_receipt=cand_receipt,
            base_with_candidate_tests_receipt=b_ct_receipt,
            effective_base_receipt=eb_receipt,
            candidate_with_base_tests_receipt=incomplete_c_bt,
            superseded=approved_sup,
            effective_base_texts=base_texts,
            roots=baseline.roots,
        )
        self.assertEqual("FAIL", v_incomplete.status)

    def test_vacuous_test_passing_on_unfixed_base_fails(self) -> None:
        p = _proof()
        baseline = p.materialize_effective_base(self.repo, self.base_commit, self.root / "vac-scratch")
        # Candidate adds a vacuous test that passes on unfixed base too!
        (self.repo / "tests" / "test_shipping.py").write_text(
            textwrap.dedent(
                """\
                import unittest
                import shipping

                class ShippingTests(unittest.TestCase):
                    def test_ten_dollar_order_fee(self):
                        self.assertEqual(shipping.shipping_fee(1000), 499)

                    def test_vacuous(self):
                        self.assertTrue(True)
                """
            ),
            encoding="utf-8",
        )
        trees = p.build_replay_trees(baseline, self.root / "vac-scratch")
        v = p.judge_proof(
            changes=trees.changes,
            candidate_receipt=_run_unittest_receipt(trees.candidate),
            base_with_candidate_tests_receipt=_run_unittest_receipt(trees.base_with_candidate_tests),
            effective_base_receipt=_run_unittest_receipt(trees.effective_base),
            candidate_with_base_tests_receipt=_run_unittest_receipt(trees.candidate_with_base_tests),
        )
        self.assertEqual("FAIL", v.status)
        self.assertTrue(any("no fail-to-pass" in msg for msg in v.failures))


class Tier1AFileTypeGuardAndGapMapTests(unittest.TestCase):
    """Tier 1A #3: docs-only, guard: pass-to-pass refactors, mixed RFC+code, supersedes validation, gap_id."""

    def test_stable_baseline_requires_crossed_replays_and_new_red_to_green(self) -> None:
        p = _proof()
        old, keep, new = "test_env::test_old", "test_api::test_keep", "test_api::test_new"

        def red(failed=(old,), passed=(keep,), **kwargs):
            kwargs.setdefault("failure_messages", {old: "bad environment"})
            return p.CommandReceipt("pytest", 1, results=p.SuiteResults(failed=failed, passed=passed, **kwargs))

        receipts = dict(
            changes={"app.py": "modified", "tests/test_api.py": "modified"},
            effective_base_receipt=red(),
            candidate_with_base_tests_receipt=red(),
            base_with_candidate_tests_receipt=red((old, new)),
            candidate_receipt=red(passed=(keep, new)),
        )
        verdict = p.judge_proof(**receipts)
        self.assertEqual("PASS", verdict.status, verdict)
        self.assertEqual((new,), verdict.fail_to_pass)
        for override in (
            dict(candidate_receipt=red((old, "extra"), (keep, new))),
            dict(candidate_receipt=red(passed=(new,))),
            dict(candidate_receipt=red(passed=(keep, new), aborted=True)),
            dict(candidate_with_base_tests_receipt=None),
            dict(effective_base_receipt=red(failure_messages={})),
            dict(candidate_receipt=red(passed=(keep, new), failure_messages={old: "new assertion"})),
            dict(candidate_with_base_tests_receipt=red(complete=False)),
            dict(base_with_candidate_tests_receipt=red((new,))),
            dict(base_with_candidate_tests_receipt=red(passed=(keep, new))),
            dict(effective_base_receipt=red(collection_errors=("broken",))),
        ):
            with self.subTest(override=override):
                self.assertNotEqual("PASS", p.judge_proof(**(receipts | override)).status)

    def test_pytest_keeps_skipped_and_failing_subtests_distinct(self) -> None:
        if importlib.util.find_spec("_pytest") is None or importlib.util.find_spec("_pytest.subtests") is None:
            self.skipTest("requires pytest with native subtests")
        verify = _proof().verify
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module = root / "test_sample.py"
            framework = verify.Framework("pytest", f"{shlex.quote(sys.executable)} -m pytest -q")
            for fixed in (False, True):
                module.write_text(
                    "import unittest\n"
                    "class Checks(unittest.TestCase):\n"
                    "    def test_values(self):\n"
                    "        for n in (1, 2, 3):\n"
                    "            with self.subTest():\n"
                    "                if n == 2: self.skipTest('optional')\n"
                    f"                self.assertTrue({fixed} or n == 1)\n"
                )
                receipt = verify.run_suite(framework, framework.suite, root, root / "results", str(fixed))
                self.assertEqual(int(not fixed), receipt["exit_code"], receipt["tail"])
                result = receipt["results"]
                self.assertEqual(1, len(result["skipped"]))
                if not fixed:
                    self.assertEqual(1, len(result["failed"]))
                    failed = result["failed"][0]
                    skipped = result["skipped"][0]
                    self.assertNotEqual(skipped, failed)
                else:
                    self.assertIn(failed, result["passed"])
                    self.assertEqual([skipped], result["skipped"])
                    self.assertNotIn(skipped, result["passed"])

    def test_junit_failure_message_keeps_assertion_values_without_pytest_object_reprs(self) -> None:
        verify = importlib.import_module("autocode.proof.verify")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "suite.xml"
            path.write_text(
                '<testsuite><testcase name="old"><failure message="assert 0xf != 3&#10; +  where 3 = &lt;A object at 0x1aF&gt;.n"/></testcase>'
                '<testcase name="time"><failure message="assert 3 == 0&#10; +  where 3 = &lt;Result duration=0.01s&gt;.ret"/></testcase>'
                '<testcase name="detail"><failure message="different&#10;actual: 0.02s"/></testcase>'
                '<testcase name="unknown"><failure/></testcase></testsuite>'
            )
            self.assertEqual(
                {"old": "assert 0xf != 3", "time": "assert 3 == 0", "detail": "different\nactual: 0.02s"},
                verify.parse_junit_xml(path)["failure_messages"],
            )

    def test_original_runner_identifies_nonstandard_test_modules_for_both_replays(self) -> None:
        lp = importlib.import_module("autocode.loop")
        for module in ("checks/arithmetic.py", "specimens/nested/examples.py"):
            with self.subTest(module=module), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "observed"
                original = "from maths import double\ndef test_zero(): assert double(0) == 0\n"
                if module.startswith("specimens/"):
                    original = (
                        "from maths import double\nclass TestValue:\n    def test_zero(self): assert double(0) == 0\n"
                    )
                unrelated = "other/" + Path(module).name
                base = _make_git_repo(
                    repo,
                    {
                        "pytest.ini": f"[pytest]\npython_files = {module}\n",
                        "maths.py": "def double(n): return n\n",
                        module: original,
                        unrelated: original,
                    },
                )
                (repo / "maths.py").write_text("def double(n): return n * 2\n")
                (repo / unrelated).write_text(original + "# Same basename only\n")
                (repo / module).write_text(original + "def test_four(): assert double(4) == 8\n")
                plan = lp.CanonicalPlan(
                    revision=1, summary="Double", milestones=(lp.PlanMilestone("M1", "Fix", "Double"),)
                )
                result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertEqual("PASS", result.verdict.status, result.verdict)
                self.assertTrue(any("test_four" in t for t in result.verdict.fail_to_pass))
                self.assertTrue(any(module in note for note in result.verdict.notes))
                self.assertFalse(any(unrelated in note for note in result.verdict.notes))

    def test_stable_baseline_still_runs_product_mutations(self) -> None:
        lp = importlib.import_module("autocode.loop")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "red"
            base = _make_git_repo(
                repo,
                {
                    "pytest.ini": "[pytest]\n",
                    "maths.py": "def double(n): return n\n",
                    "tests/__init__.py": "",
                    "tests/test_env.py": "import unittest\nclass Env(unittest.TestCase):\n    def test_env(self): self.fail()\n",
                },
            )
            (repo / "maths.py").write_text("def double(n): return n * 2\n")
            (repo / "tests/test_double.py").write_text(
                "import unittest, maths\nclass Maths(unittest.TestCase):\n    def test_double(self): self.assertEqual(maths.double(4), 8)\n"
            )
            plan = lp.CanonicalPlan(revision=1, summary="Double", milestones=(lp.PlanMilestone("M1", "Fix", "Double"),))
            result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertEqual("PASS", result.verdict.status, result.verdict)
            self.assertGreater(result.verdict.gap_map.killed_count, 0)
            if importlib.util.find_spec("coverage"):
                self.assertEqual("ok", result.coverage_status)
                from unittest.mock import patch

                verify = importlib.import_module("autocode.proof.verify")
                run = verify.run_suite

                def changed_failure(framework, command, tree, evidence_dir, label, **kwargs):
                    receipt = run(framework, command, tree, evidence_dir, label, **kwargs)
                    if label == "run":
                        receipt["results"]["failure_messages"].clear()
                    return receipt

                with patch.object(verify, "run_suite", changed_failure):
                    changed = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertEqual("failed", changed.coverage_status)

    def test_group_guard_requires_all_members(self) -> None:
        p = _proof()
        first, second = "tests.test_api::test_first", "tests.test_api::test_second"
        both = p.SuiteResults(passed=(first, second), complete=True)
        for other in (
            p.SuiteResults(passed=(first,), skipped=(second,), complete=True),
            p.SuiteResults(passed=(first,), failed=(second,), complete=True),
            p.SuiteResults(passed=(first,), complete=True),
        ):
            for base, candidate in ((both, other), (other, both)):
                verdict = p.judge_proof(
                    changes={"app.py": "modified"},
                    effective_base_receipt=p.CommandReceipt("pytest", 0, results=base),
                    candidate_receipt=p.CommandReceipt("pytest", 0, results=candidate),
                    candidate_with_base_tests_receipt=p.CommandReceipt("pytest", 0, results=both),
                    guards=[p.GuardCriterion("AC1", test_name="tests/test_api.py")],
                    guard_only=True,
                )
                self.assertEqual(
                    "PASS" if base is other and not other.skipped and not other.failed else "FAIL", verdict.status
                )

    def test_node_suite_uses_original_runner_identity(self) -> None:
        j = importlib.import_module("autocode.proof.judgment")
        verify = importlib.import_module("autocode.proof.verify")
        path = "tests/a.test.js"
        rows = [{"protocol": "autocode-node-tests"}]
        for suite in ("one", "two"):
            rows.extend(
                [
                    dict(type="start", file=path, nesting=0, name=suite),
                    dict(type="start", file=path, nesting=1, name="same"),
                    dict(type="pass", file=path, nesting=1, name="same", test_type="test"),
                    dict(type="pass", file=path, nesting=0, name=suite, test_type="suite"),
                ]
            )
        rows.append({"type": "end"})
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report"
            report.write_text("\n".join(map(json.dumps, rows)))
            ids = verify.parse_node_reporter_output(report)["passed"]
        self.assertEqual([path + "::one > same", path + "::two > same"], ids)
        text = {path: "describe('one', () => { test('same', fn) }); describe('two', () => { test('same', fn) })"}
        self.assertEqual(ids[:1], j._match_guard_test(path + ": one > same", ids))
        self.assertEqual([], j._match_guard_test("other.test.js: one > same", ids))
        entry = j.SupersededTest(path, "one > same")
        self.assertEqual([], j.validate_supersedes([entry], text, base_ids=ids))
        self.assertTrue(
            j.validate_supersedes(
                [entry], text, base_ids=ids, guards=[j.GuardCriterion("M1", test_name=path + ": one > same")]
            )
        )
        self.assertTrue(j.validate_supersedes([entry], text, base_ids=ids[1:]))
        self.assertTrue(j.validate_supersedes([entry], text, base_ids=[*ids, ids[0]]))
        self.assertTrue(j.validate_supersedes([entry], text))
        self.assertTrue(j.validate_supersedes([j.SupersededTest(path, "same")], text, base_ids=ids))
        self.assertFalse(j.matches_superseded(entry, ids[1]))

    def test_coverage_reports_only_changed_python_sources(self) -> None:
        from unittest.mock import patch

        p = _proof()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fw = p.verify.Framework("unittest", f"{shlex.quote(sys.executable)} -m unittest discover")
            paths = ["one.py", "lib dir/two's.py"]
            with patch.object(p.diff_coverage, "_probe_ok", return_value=True):
                spec = p.diff_coverage.prepare(fw, fw.suite, root, root / "evidence", product_paths=paths)
            self.assertEqual(["--", *paths], shlex.split(spec["finalize"])[-3:])
            self.assertIn("unittest discover", spec["command"])
            self.assertNotIn("--ignore-errors", spec["finalize"])

    def test_src_import_isolation(self) -> None:
        verify = importlib.import_module("autocode.proof.verify")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.assertEqual(str(root), verify._clean_env({"PYTHONPATH": ""}, cwd=root)["PYTHONPATH"])
            (root / "src").mkdir()
            env = verify._clean_env({"PYTHONPATH": "external"}, cwd=root)
            self.assertEqual([str(root / "src"), "external"], env["PYTHONPATH"].split(os.pathsep))

    def test_pytest_guard_junit_binding(self) -> None:
        match = importlib.import_module("autocode.proof.judgment")._match_guard_test
        ids = [
            "tests.test_api.TestApi::test_value[1]",
            "tests.test_api.TestApi::test_value[2]",
            "tests.test_api::test_value",
            "other.test_api.TestApi::test_value[1]",
            "tests.test_api_more.TestApi::test_value[1]",
        ]
        self.assertEqual(ids[:3], match("tests/test_api.py", ids))
        self.assertEqual(ids[:2], match("tests/test_api.py::TestApi::test_value", ids))
        self.assertEqual(ids[:1], match("tests/test_api.py::TestApi::test_value[1]", ids))
        self.assertEqual(ids[2:3], match("tests/test_api.py::test_value", ids))
        self.assertEqual([], match("wrong/test_api.py::TestApi::test_value", ids))

    def test_docs_only_mixed_and_guard_refactor_verdicts(self) -> None:
        p = _proof()
        # 1. Docs-only diff -> DOCS_ONLY with zero code test receipts required.
        v_docs = p.judge_proof(changes={"docs/rfc.md": "added", "README.md": "modified"})
        self.assertEqual("DOCS_ONLY", v_docs.status)
        self.assertEqual("docs_only", v_docs.diff_kind)
        self.assertEqual(("README.md", "docs/rfc.md"), v_docs.doc_files)

        # 2. Behavior-preserving refactor (`guard:` named test) -> PASS without failing-on-base!
        base_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_existing_behavior",), complete=True),
        )
        cand_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_existing_behavior",), complete=True),
        )
        v_guard = p.judge_proof(
            changes={"app.py": "modified"},
            candidate_receipt=cand_ok,
            effective_base_receipt=base_ok,
            candidate_with_base_tests_receipt=cand_ok,
            guards=[p.GuardCriterion("AC1", test_name="test_existing_behavior")],
            guard_only=True,
        )
        self.assertEqual("PASS", v_guard.status)
        self.assertTrue(v_guard.guard_only)
        self.assertIn("tests/test_app.py::test_existing_behavior", v_guard.pass_to_pass)

        # Guard test failing on base -> FAIL (guards nothing!).
        base_fail = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(failed=("tests/test_app.py::test_existing_behavior",), complete=True),
        )
        v_guard_bad_base = p.judge_proof(
            changes={"app.py": "modified"},
            candidate_receipt=cand_ok,
            effective_base_receipt=base_fail,
            guards=[p.GuardCriterion("AC1", test_name="test_existing_behavior")],
            guard_only=True,
        )
        self.assertEqual("FAIL", v_guard_bad_base.status)

        # 3. `guard: run <cmd>` pass-to-pass command refactor -> PASS; candidate fail -> FAIL; timeout -> UNVERIFIED.
        cmd = "ruby test/pager_test.rb"
        v_cmd_ok = p.judge_proof(
            changes={"lib/pager.rb": "modified"},
            candidate_receipt=p.CommandReceipt(cmd, 0),
            guards=[p.GuardCriterion("AC1", command=cmd)],
            guard_command_receipts={cmd: (p.CommandReceipt(cmd, 0), p.CommandReceipt(cmd, 0))},
            guard_only=True,
        )
        self.assertEqual("PASS", v_cmd_ok.status)
        v_cmd_fail = p.judge_proof(
            changes={"lib/pager.rb": "modified"},
            candidate_receipt=p.CommandReceipt(cmd, 0),
            guards=[p.GuardCriterion("AC1", command=cmd)],
            guard_command_receipts={cmd: (p.CommandReceipt(cmd, 0), p.CommandReceipt(cmd, 1))},
            guard_only=True,
        )
        self.assertEqual("FAIL", v_cmd_fail.status)
        v_cmd_timeout = p.judge_proof(
            changes={"lib/pager.rb": "modified"},
            candidate_receipt=p.CommandReceipt(cmd, 0),
            guards=[p.GuardCriterion("AC1", command=cmd)],
            guard_command_receipts={cmd: (p.CommandReceipt(cmd, 0), p.CommandReceipt(cmd, None, timed_out=True))},
            guard_only=True,
        )
        self.assertEqual("UNVERIFIED", v_cmd_timeout.status)

        # 4. Mixed RFC + code diff -> code verified deterministically AND doc_files preserved!
        b_fail = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(failed=("tests/test_app.py::test_new",), complete=True),
        )
        c_pass = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_new",), complete=True),
        )
        v_mixed = p.judge_proof(
            changes={"docs/design.md": "added", "app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=c_pass,
            base_with_candidate_tests_receipt=b_fail,
        )
        self.assertEqual("PASS", v_mixed.status)
        self.assertEqual("mixed", v_mixed.diff_kind)
        self.assertEqual(("docs/design.md",), v_mixed.doc_files)

    def test_supersedes_validation_cross_language_matching_and_source_bound_gap_map(self) -> None:
        p = _proof()
        # Validation catches duplicates, guard conflicts, missing files, undefined tests, and sibling ambiguity.
        base_texts = {
            "pkg/a_test.go": "func TestShared(t *testing.T) {}\nfunc TestOnlyA(t *testing.T) {}\n",
            "pkg/b_test.go": "func TestShared(t *testing.T) {}\n",
        }
        errs = p.validate_supersedes(
            [
                p.SupersededTest("pkg/a_test.go", "TestOnlyA", "AC1"),
                p.SupersededTest("pkg/a_test.go", "TestOnlyA", "AC2"),  # duplicate
                p.SupersededTest("pkg/a_test.go", "TestShared", "AC3"),  # sibling ambiguity in pkg/
                p.SupersededTest("pkg/a_test.go", "TestMissing", "AC4"),  # undefined
                p.SupersededTest("pkg/nope_test.go", "TestX", "AC5"),  # missing file
            ],
            base_texts,
            guards=[p.GuardCriterion("G1", test_name="TestOnlyA")],  # conflict with guard!
        )
        self.assertTrue(any("superseded twice" in e for e in errs))
        self.assertTrue(any("both superseded and guarded" in e for e in errs))
        self.assertTrue(any("ambiguous" in e for e in errs))
        self.assertTrue(any("does not define" in e for e in errs))
        self.assertTrue(any("does not name an original test file" in e for e in errs))

        # Cross-language supersedes matching.
        self.assertTrue(
            p.matches_superseded(p.SupersededTest("pkg/a_test.go", "TestFoo"), "example.com/pkg::TestFoo/sub")
        )
        self.assertTrue(
            p.matches_superseded(p.SupersededTest("tests/test_x.py", "test_old"), "tests/test_x.py::Cls::test_old[1]")
        )
        self.assertTrue(
            p.matches_superseded(p.SupersededTest("tests/test_x.py", "test_old"), "tests.test_x.Cls.test_old")
        )
        self.assertTrue(
            p.matches_superseded(
                p.SupersededTest("src/a.test.ts", "handles zero"), "src/a.test.ts::math > handles zero"
            )
        )
        self.assertTrue(
            p.matches_superseded(
                p.SupersededTest("spec/a_spec.rb", "ships free"), "spec/a_spec.rb::Shipping ships free"
            )
        )

        # Source-bound SurvivingMutantMap: gap_id changes if file blob changes (tamper-evident waiver!).
        blob_v1 = b"def f(x):\n    return x > 0\n"
        blob_v2 = b"def f(x):\n    return x >= 0\n"
        mut = p.MutantRecord("m1", "app.py", 2, "swap_bound", ">", ">=", "survived")
        hunk = p.UncoveredHunk("app.py", 2, 2, (2,))
        m1 = p.build_surviving_mutant_map([mut], [hunk], file_blobs={"app.py": blob_v1})
        m2 = p.build_surviving_mutant_map([mut], [hunk], file_blobs={"app.py": blob_v2})
        self.assertEqual(2, len(m1.gaps))
        self.assertEqual(1, m1.survived_count)
        self.assertNotEqual(m1.gaps[0].gap_id, m2.gaps[0].gap_id)
        self.assertNotEqual(m1.gaps[0].blob_sha256, m2.gaps[0].blob_sha256)


class MutatorAndClassifierParityTests(unittest.TestCase):
    """Exact parity of clean-core mutators & language path classifier vs legacy tools/."""

    def test_is_test_path_parity_with_legacy_project_kinds(self) -> None:
        p = _proof()
        sample_paths = [
            "app.py",
            "tests/test_app.py",
            "test.py",
            "pkg/test.py",
            "conftest.py",
            "http2/transport_test.go",
            "http2/transport.go",
            "src/utils.test.ts",
            "src/utils.ts",
            "src/test/java/AppTest.java",
            "src/main/java/Latest.java",
            "spec/pager_spec.rb",
            "lib/pager.rb",
            "tests/FooTest.php",
            "t/basic.t",
            "docs/plan.md",
        ]
        for path in sample_paths:
            with self.subTest(path=path):
                self.assertEqual(legacy_kinds.is_test_path(path), p.is_test_path(path))

    def test_python_and_multilang_mutators_exact_parity_with_legacy(self) -> None:
        p = _proof()
        py_src = textwrap.dedent(
            """\
            import math

            LIMIT = 10

            def compute(x: int, items: list[int]) -> int:
                if x < LIMIT:
                    total = 0
                    for item in items:
                        total += item
                    return total
                try:
                    val = math.floor(x / 2)
                except ValueError:
                    raise RuntimeError("bad")
                a, b = val, x
                return a + b
            """
        ).encode("utf-8")
        lines = list(range(1, py_src.count(b"\n") + 2))
        clean_muts, clean_notes = p.python_mutants("calc.py", py_src, lines, limit=24)
        leg_muts, leg_notes = legacy_mutants.python_mutants("calc.py", py_src, lines, limit=24)
        self.assertGreaterEqual(len(clean_muts), 8)
        self.assertEqual(leg_notes, clean_notes)
        self.assertEqual(
            [(m.id, m.line, m.operator, m.start, m.end, m.replacement) for m in leg_muts],
            [(m.id, m.line, m.operator, m.start, m.end, m.replacement) for m in clean_muts],
        )
        # Verify apply() works and rejects mismatched bytes fail-closed.
        for cm, lm in zip(clean_muts, leg_muts, strict=True):
            self.assertEqual(legacy_mutants.apply(py_src, lm), p.apply(py_src, cm))
        with self.assertRaises(ValueError):
            p.apply(py_src + b"\n", clean_muts[0])

        # Multi-language token mutator parity across Go, JS/TS, Rust, Ruby, Java, C, PHP!
        multilang_samples = {
            "pkg/calc.go": b"package calc\nfunc Clamp(x int) int {\n\tif x < 10 && x != 0 {\n\t\treturn x + 1\n\t}\n\treturn x\n}\n",
            "src/calc.ts": b"export function ok(a: number, b: boolean): boolean {\n  if (a <= 5 || b === true) {\n    notify(a);\n    return a - 1 > 0;\n  }\n  return false;\n}\n",
            "src/lib.rs": b"pub fn check(n: i32) -> i32 {\n    if n > 0 && n != 5 {\n        return n + 1;\n    }\n    0\n}\n",
            "lib/calc.rb": b"def clamp(x)\n  if x < 10\n    return x + 1\n  end\n  true\nend\n",
            "src/Calc.java": b"class Calc {\n  int run(int x) {\n    if (x >= 3 && x != 0) {\n      log(x);\n      return x + 1;\n    }\n    return 0;\n  }\n}\n",
            "src/calc.c": b"int clamp(int x) {\n  if (x < 10) {\n    return x + 1;\n  }\n  return 0;\n}\n",
            "src/Calc.php": b"<?php\nfunction check($x) {\n  if ($x == 5 || $x > 10) {\n    $svc->ping($x);\n    return true;\n  }\n  return false;\n}\n",
        }
        for path, src in multilang_samples.items():
            with self.subTest(path=path):
                all_lines = list(range(1, src.count(b"\n") + 2))
                c_m, c_n = p.text_mutants(path, src, all_lines, limit=12)
                l_m, l_n = legacy_text_mutants.text_mutants(path, src, all_lines, limit=12)
                self.assertGreater(len(c_m), 0)
                self.assertEqual(l_n, c_n)
                self.assertEqual(
                    [(m.id, m.line, m.operator, m.start, m.end, m.replacement) for m in l_m],
                    [(m.id, m.line, m.operator, m.start, m.end, m.replacement) for m in c_m],
                )


class AuditFindings6To9Tests(unittest.TestCase):
    """Discriminating regression tests for Track B1 Audit Findings 6-9 (AC6-AC9)."""

    def test_ac6_baseline_symlink_mode_diff_collision_and_scratch_containment(self) -> None:
        p = _proof()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            repo.mkdir()
            _git(repo, "init", "-q")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")
            (repo / "target.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "link_or_file.py").write_text("target.py", encoding="utf-8")
            (repo / "script.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            (repo / "script.sh").chmod(0o644)
            (repo / "sub").mkdir()
            (repo / "sub" / "test_orig.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", "base")

            base = p.materialize_effective_base(repo, "HEAD", tmp / "base_scratch")
            # 1. Replacing regular file containing b"target.py" with symlink -> target.py MUST be detected as modified!
            (repo / "link_or_file.py").unlink()
            (repo / "link_or_file.py").symlink_to("target.py")
            # 2. Changing mode 0o644 -> 0o755 MUST be detected as modified!
            (repo / "script.sh").chmod(0o755)
            diff = p.diff_against_effective_base(base, repo)
            self.assertEqual("modified", diff.get("link_or_file.py"))
            self.assertEqual("modified", diff.get("script.sh"))

            # 3. Replacing directory sub/ (containing immutable base test sub/test_orig.py) with a regular file `sub`
            # MUST raise BaselineError instead of silently rmtree-ing base tests!
            (repo / "sub" / "test_orig.py").unlink()
            (repo / "sub").rmdir()
            (repo / "sub").write_text("hijacked\n", encoding="utf-8")
            with self.assertRaises(p.BaselineError):
                p.build_replay_trees(base, tmp / "replay_collision", candidate_workspace=repo)

            # 4. verify.make_tree and mutation_check.run_mutations reject ../escape paths fail-closed!
            outside = tmp / "outside.py"
            outside.write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                p.verify.make_tree(
                    repo, "HEAD", tmp / "mk_escape", candidate_root=repo, changes={"../outside.py": "modified"}
                )
            with self.assertRaises(ValueError):
                p.mutation_check.run_mutations(
                    tree=repo,
                    framework_name="unittest",
                    command="python3 -m unittest",
                    proving_tests=["t"],
                    changed_lines_by_file={"../outside.py": [2]},
                    run_suite_fn=lambda _c, _l: {"exit_code": 1},
                )

    def test_ac7_judge_proof_fail_closed_supersedes_guards_import_seam_and_incomplete_cand(self) -> None:
        p = _proof()
        cand_ok = p.CommandReceipt(
            "pytest", 0, results=p.SuiteResults(passed=("tests/test_a.py::test_new",), complete=True)
        )
        base_fail = p.CommandReceipt(
            "pytest", 1, results=p.SuiteResults(failed=("tests/test_a.py::test_new",), complete=True)
        )

        # 1. Non-empty superseded without effective_base_texts -> UNVERIFIED (never silently waives)!
        v_no_texts = p.judge_proof(
            changes={"a.py": "modified", "tests/test_a.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_fail,
            superseded=[p.SupersededTest(file="tests/test_a.py", test="test_old", criterion_id="AC1")],
            effective_base_texts=None,
        )
        self.assertEqual("UNVERIFIED", v_no_texts.status)

        # 2. Guards evaluated even when guard_only=False!
        v_guard_fail_on_code = p.judge_proof(
            changes={"a.py": "modified", "tests/test_a.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_fail,
            guards=[p.GuardCriterion("G1", command="check-lint")],
            guard_command_receipts={
                "check-lint": (p.CommandReceipt("check-lint", 0), p.CommandReceipt("check-lint", 1))
            },
            guard_only=False,
        )
        self.assertEqual("FAIL", v_guard_fail_on_code.status)

        # 3. allow_import_seam=False denies collection-only base seam credit!
        base_uncollected = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(collection_errors=("tests/test_a.py",), complete=True),
        )
        v_seam_allowed = p.judge_proof(
            changes={"a.py": "modified", "tests/test_a.py": "added"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_uncollected,
            allow_import_seam=True,
        )
        self.assertEqual("PASS", v_seam_allowed.status)
        v_seam_denied = p.judge_proof(
            changes={"a.py": "modified", "tests/test_a.py": "added"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_uncollected,
            allow_import_seam=False,
        )
        self.assertEqual("FAIL", v_seam_denied.status)
        self.assertTrue(any("failed to collect" in msg for msg in v_seam_denied.failures), v_seam_denied.failures)
        # Explicit allow_import_seam=False MUST remain disabled even when all product files are newly added!
        v_greenfield_disabled = p.judge_proof(
            changes={"todo.py": "added", "tests/test_a.py": "added", "README.md": "added"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_uncollected,
            allow_import_seam=False,
        )
        self.assertEqual("FAIL", v_greenfield_disabled.status)
        self.assertEqual((), v_greenfield_disabled.fail_to_pass)
        # With allow_import_seam=True (the default for greenfield plans), attributable new collection errors PASS!
        v_greenfield_enabled = p.judge_proof(
            changes={"todo.py": "added", "tests/test_a.py": "added", "README.md": "added"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_uncollected,
            allow_import_seam=True,
        )
        self.assertEqual("PASS", v_greenfield_enabled.status)
        self.assertTrue(v_greenfield_enabled.fail_to_pass)

        # 4. Candidate exit_code==0 with complete=False -> UNVERIFIED (never PASS)!
        cand_incomplete = p.CommandReceipt(
            "pytest", 0, results=p.SuiteResults(passed=("tests/test_a.py::test_new",), complete=False)
        )
        v_incomp = p.judge_proof(
            changes={"a.py": "modified", "tests/test_a.py": "modified"},
            candidate_receipt=cand_incomplete,
            base_with_candidate_tests_receipt=base_fail,
        )
        self.assertEqual("UNVERIFIED", v_incomp.status)

        # 5. Symmetric ShippingTests.test_fee vs test_fee guard conflict caught; space-substring "zero" vs "handles zero" NOT falsely matched!
        texts = {
            "tests/test_fee.py": "class ShippingTests:\n    def test_fee(self): pass\n    def test_zero(self): pass\n"
        }
        conflict = p.validate_supersedes(
            [p.SupersededTest(file="tests/test_fee.py", test="ShippingTests.test_fee", criterion_id="AC1")],
            texts,
            guards=[p.GuardCriterion("G1", test_name="test_fee")],
        )
        self.assertTrue(any("both superseded and guarded" in msg for msg in conflict), conflict)
        no_false_space = p.validate_supersedes(
            [p.SupersededTest(file="tests/test_fee.py", test="test_zero", criterion_id="AC1")],
            {"tests/test_fee.py": "def test_zero(): pass\n"},
            guards=[p.GuardCriterion("G1", test_name="handles test_zero")],
        )
        self.assertEqual([], no_false_space)

    def test_ac8_and_ac9_health_enum_detect_junit_jsx_coverage_node_escape_and_unbuilt_mutants(self) -> None:
        p = _proof()
        v = p.verify
        dc = p.diff_coverage
        ps = p.proof_stability
        mc = p.mutation_check

        # AC8: suite health enum parity (`timeout`, `broken`, `failing`, `failing_tests`, `passing`)
        self.assertEqual("timeout", v.classify_suite_health({"timed_out": True, "exit_code": None, "results": None}))
        self.assertEqual(
            "broken",
            v.classify_suite_health({"timed_out": False, "exit_code": 0, "results": None}, results_expected=True),
        )
        self.assertEqual(
            "broken",
            v.classify_suite_health(
                {"timed_out": False, "exit_code": 0, "results": {"total": 0, "passed": [], "complete": True}},
                results_expected=True,
            ),
        )
        self.assertEqual(
            "failing",
            v.classify_suite_health({"timed_out": False, "exit_code": 1, "results": None}, results_expected=False),
        )
        self.assertEqual(
            "failing_tests",
            v.classify_suite_health(
                {
                    "timed_out": False,
                    "exit_code": 1,
                    "results": {"total": 2, "passed": ["t1"], "failed": ["t2"], "complete": True},
                },
                results_expected=True,
            ),
        )

        # AC8: detect_framework tightening & .jsx/.tsx support & JUnit collection error complete=False
        self.assertEqual(["renders button"], p.declared_test_names("ui.tsx", 'test("renders button", () => {})'))
        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            # Makefile `test := 1` must NOT detect `make test`!
            mk = root / "mk_var"
            mk.mkdir()
            (mk / "Makefile").write_text("test := 1\nall:\n\techo ok\n", encoding="utf-8")
            self.assertIsNone(v.detect_framework(mk))
            # Gemfile-less Minitest detected!
            rb = root / "rb_mini"
            (rb / "test").mkdir(parents=True)
            (rb / "test" / "calc_test.rb").write_text("def test_ok; end\n", encoding="utf-8")
            fw_rb = v.detect_framework(rb)
            self.assertIsNotNone(fw_rb)
            assert fw_rb is not None
            self.assertEqual("minitest", fw_rb.name)
            # composer.json phpunit/phpunit detected!
            php = root / "php_comp"
            php.mkdir()
            (php / "composer.json").write_text('{"require-dev": {"phpunit/phpunit": "^11"}}', encoding="utf-8")
            fw_php = v.detect_framework(php)
            self.assertIsNotNone(fw_php)
            assert fw_php is not None
            self.assertEqual("phpunit", fw_php.name)
            # JUnit collection error -> complete=False
            xml_p = root / "junit.xml"
            xml_p.write_text(
                '<testsuite><testcase classname="" name="test_bad"><error message="ImportError"/></testcase></testsuite>',
                encoding="utf-8",
            )
            parsed = v.parse_junit_xml(xml_p)
            assert parsed is not None
            self.assertFalse(parsed["complete"])
            self.assertEqual(["test_bad"], parsed["collection_errors"])

            # AC9: diff_coverage refuses shell metacharacters & builds JaCoCo native spec when jacoco.exec exists!
            self.assertIsNone(
                dc.prepare(v.Framework("go", "go test ./... && echo x"), "go test ./... && echo x", root, root / "ev")
            )
            mvn = root / "mvn_proj"
            (mvn / "target").mkdir(parents=True)
            (mvn / "target" / "jacoco.exec").write_bytes(b"exec")
            jacoco_spec = dc.prepare(
                v.Framework("maven", "mvn -B -q test", False, False), "mvn -B -q test", mvn, root / "ev_mvn"
            )
            self.assertIsNotNone(jacoco_spec)
            assert jacoco_spec is not None
            self.assertEqual("jacoco", jacoco_spec["tool"])

            # AC9: Node narrow escapes JS regex metacharacters cleanly (NO \- or \  invalid under JS /u!)
            # AND inserts --test-name-pattern BEFORE positional test globs so Node actually honors it!
            node_cmd = ps.narrow("node", "node --test tests/*.test.js", ["t.test.js::handles a-b (v1)"])
            assert node_cmd is not None
            self.assertNotIn("\\-", node_cmd)
            self.assertNotIn("\\ ", node_cmd)
            self.assertIn("\\(v1\\)", node_cmd)
            self.assertLess(node_cmd.index("--test-name-pattern="), node_cmd.index("tests/*.test.js"))
            node_rep_cmd = v._insert_node_test_flags(
                "node --test tests/*.test.js", ("--test-reporter=/r.cjs", "--test-reporter-destination=/o.jsonl")
            )
            self.assertLess(node_rep_cmd.index("--test-reporter="), node_rep_cmd.index("tests/*.test.js"))

            # AC9: Non-Python mutant whose runner wrote no report (exit_code=1, results=None) is skipped, NOT killed!
            java_dir = root / "java_mut"
            (java_dir / "src").mkdir(parents=True)
            (java_dir / "src" / "Calc.java").write_text(
                "class Calc { int f(int x) { return x > 0 ? x + 1 : 0; } }\n", encoding="utf-8"
            )
            skipped_muts = mc.run_mutations(
                tree=java_dir,
                framework_name="maven",
                command="mvn -B -q test",
                proving_tests=["CalcTest::testF"],
                changed_lines_by_file={"src/Calc.java": [1]},
                run_suite_fn=lambda _cmd, _lbl: {"exit_code": 1, "results": None, "timed_out": False, "error": ""},
                limit_per_file=4,
            )
            self.assertEqual([], skipped_muts)

    def test_b3_20_and_b3_21_ast_python_supersedes_exact_scope_owner_chain_and_params(self) -> None:
        """Track B3 audit (B3-20, B3-21): exact AST declaration & canonical scope/owner/param supersedes matching."""
        p = _proof()
        src_multi = textwrap.dedent(
            """\
            # def test_in_comment(): pass
            DOC = "class FakeCls:\\n    def test_in_string(self): pass"

            def test_shared():
                assert True

            class Alpha:
                def test_shared(self):
                    assert True

                def test_only_alpha(self):
                    assert True

            class Beta:
                def test_only_beta(self):
                    assert True

            class OuterA:
                class Inner:
                    def test_nested(self):
                        assert True

            class OuterB:
                class Inner:
                    def test_nested(self):
                        assert True
            """
        )
        texts = {
            "tests/test_mod.py": src_multi,
            "tests/test_other.py": "# mentions test_only_alpha in a comment\nDOC = 'test_only_alpha'\n",
        }

        # B3-21: Fake class/method pair, comments, and strings MUST be rejected by validate_supersedes!
        errs_fake = p.validate_supersedes(
            [
                p.SupersededTest("tests/test_mod.py", "Alpha.test_only_beta", "AC1"),
                p.SupersededTest("tests/test_mod.py", "test_in_comment", "AC2"),
                p.SupersededTest("tests/test_mod.py", "FakeCls.test_in_string", "AC3"),
            ],
            texts,
        )
        self.assertEqual(3, len(errs_fake), errs_fake)

        # B3-21: Real method MUST NOT be falsely rejected when another file only mentions its name in a comment!
        errs_ok = p.validate_supersedes(
            [p.SupersededTest("tests/test_mod.py", "test_only_alpha", "AC1")],
            texts,
        )
        self.assertEqual([], errs_ok)

        # B3-20: Ambiguous bare name (module func + class method) & ambiguous suffix (`Inner.test_nested`) MUST fail!
        errs_ambig = p.validate_supersedes(
            [
                p.SupersededTest("tests/test_mod.py", "test_shared", "AC1"),
                p.SupersededTest("tests/test_mod.py", "Inner.test_nested", "AC2"),
            ],
            texts,
        )
        self.assertEqual(2, len(errs_ambig), errs_ambig)

        # B3-20: Module-qualified `tests.test_mod.test_shared` waives ONLY module func, NEVER `Alpha.test_shared`!
        cand_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_mod.py::test_new",), complete=True),
        )
        b_ct = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(failed=("tests/test_mod.py::test_new",), complete=True),
        )
        eb = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(
                passed=(
                    "tests/test_mod.py::test_shared",
                    "tests/test_mod.py::Alpha::test_shared",
                    "tests/test_mod.py::OuterA::Inner::test_nested",
                    "tests/test_mod.py::OuterB::Inner::test_nested",
                    "tests/test_mod.py::Alpha::test_only_alpha[1]",
                    "tests/test_mod.py::Alpha::test_only_alpha[2]",
                ),
                complete=True,
            ),
        )
        # Failing Alpha.test_shared when ONLY module-level tests.test_mod.test_shared is superseded -> MUST FAIL!
        c_bt_wrong_scope = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(
                passed=(
                    "tests/test_mod.py::OuterA::Inner::test_nested",
                    "tests/test_mod.py::OuterB::Inner::test_nested",
                    "tests/test_mod.py::Alpha::test_only_alpha[1]",
                    "tests/test_mod.py::Alpha::test_only_alpha[2]",
                ),
                failed=(
                    "tests/test_mod.py::test_shared",
                    "tests/test_mod.py::Alpha::test_shared",
                ),
                complete=True,
            ),
        )
        v_scope = p.judge_proof(
            changes={"mod.py": "modified", "tests/test_mod.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=b_ct,
            effective_base_receipt=eb,
            candidate_with_base_tests_receipt=c_bt_wrong_scope,
            superseded=[p.SupersededTest("tests/test_mod.py", "tests.test_mod.test_shared", "AC1")],
            effective_base_texts=texts,
        )
        self.assertEqual("FAIL", v_scope.status)
        self.assertIn("tests/test_mod.py::Alpha::test_shared", v_scope.regressed_tests)

        # B3-20: Nested owner chain `OuterA.Inner.test_nested` waives ONLY OuterA, NOT OuterB!
        # And parameter-specific `Alpha.test_only_alpha[1]` waives ONLY [1], NOT [2]!
        c_bt_owner_param = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(
                passed=(
                    "tests/test_mod.py::test_shared",
                    "tests/test_mod.py::Alpha::test_shared",
                ),
                failed=(
                    "tests/test_mod.py::OuterA::Inner::test_nested",
                    "tests/test_mod.py::OuterB::Inner::test_nested",
                    "tests/test_mod.py::Alpha::test_only_alpha[1]",
                    "tests/test_mod.py::Alpha::test_only_alpha[2]",
                ),
                complete=True,
            ),
        )
        v_op = p.judge_proof(
            changes={"mod.py": "modified", "tests/test_mod.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=b_ct,
            effective_base_receipt=eb,
            candidate_with_base_tests_receipt=c_bt_owner_param,
            superseded=[
                p.SupersededTest("tests/test_mod.py", "OuterA.Inner.test_nested", "AC1"),
                p.SupersededTest("tests/test_mod.py", "Alpha.test_only_alpha[1]", "AC2"),
            ],
            effective_base_texts=texts,
        )
        self.assertEqual("FAIL", v_op.status)
        self.assertIn("tests/test_mod.py::OuterB::Inner::test_nested", v_op.regressed_tests)
        self.assertIn("tests/test_mod.py::Alpha::test_only_alpha[2]", v_op.regressed_tests)
        self.assertNotIn("tests/test_mod.py::OuterA::Inner::test_nested", v_op.regressed_tests)
        self.assertNotIn("tests/test_mod.py::Alpha::test_only_alpha[1]", v_op.regressed_tests)

    def test_unittest_parser_handles_docstrings_subtests_loader_errors_and_truncation(self) -> None:
        """Live-caught proof fix: unittest -v docstring tests, subTest failures, loader errors, and Ran-count completeness."""
        p = _proof()
        v = p.verify
        sample = textwrap.dedent(
            """\
            test_doc_fail (tests.test_demo.T.test_doc_fail)
            Failing docstring test. ... FAIL
            test_plain (tests.test_demo.T.test_plain) ... ok
            test_skip_doc (tests.test_demo.T.test_skip_doc)
            Skipped doc. ... skipped 'later'
            test_subtests (tests.test_demo.T.test_subtests) ...
              test_subtests (tests.test_demo.T.test_subtests) (i=2) ... FAIL
            test_with_doc (tests.test_demo.T.test_with_doc)
            Has a docstring line. ... ok
            test_xfail (tests.test_demo.T.test_xfail) ... expected failure

            ======================================================================
            FAIL: test_doc_fail (tests.test_demo.T.test_doc_fail)
            ----------------------------------------------------------------------
            Ran 6 tests in 0.001s

            FAILED (failures=2, skipped=1, expected failures=1)
            """
        )
        parsed = v.parse_unittest_output(sample)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertTrue(parsed["complete"])
        self.assertEqual(
            ["tests.test_demo.T.test_plain", "tests.test_demo.T.test_with_doc", "tests.test_demo.T.test_xfail"],
            parsed["passed"],
        )
        self.assertEqual(
            ["tests.test_demo.T.test_doc_fail", "tests.test_demo.T.test_subtests"],
            parsed["failed"],
        )
        self.assertEqual(["tests.test_demo.T.test_skip_doc"], parsed["skipped"])

        # Loader import error recorded in collection_errors!
        broken_out = (
            "test_broken (unittest.loader._FailedTest.test_broken) ... ERROR\n"
            "----------------------------------------------------------------------\n"
            "Ran 1 test in 0.000s\n"
        )
        parsed_broken = v.parse_unittest_output(broken_out)
        assert parsed_broken is not None
        self.assertEqual(["unittest.loader._FailedTest.test_broken"], parsed_broken["collection_errors"])
        self.assertTrue(parsed_broken["complete"])

        # Live-caught docutils fix: test writing stderr warnings mid-line right after `... ` followed by bare `ok`!
        noisy_out = textwrap.dedent(
            """\
            test_clean (tests.test_dep.T.test_clean) ... ok
            test_noisy (tests.test_dep.T.test_noisy) ... WARNING/2: missing image file
            WARNING/2: second warning line
            ok
            ----------------------------------------------------------------------
            Ran 2 tests in 0.002s

            OK
            """
        )
        parsed_noisy = v.parse_unittest_output(noisy_out)
        assert parsed_noisy is not None
        self.assertTrue(parsed_noisy["complete"])
        self.assertEqual(["tests.test_dep.T.test_clean", "tests.test_dep.T.test_noisy"], parsed_noisy["passed"])

        # Truncated output where Ran N > parsed count MUST mark complete=False so dropped tests NEVER falsely pass!
        truncated = (
            "test_plain (tests.test_demo.T.test_plain) ... ok\n"
            "----------------------------------------------------------------------\n"
            "Ran 3 tests in 0.001s\n"
        )
        parsed_trunc = v.parse_unittest_output(truncated)
        assert parsed_trunc is not None
        self.assertFalse(parsed_trunc["complete"])

    def test_src_layout_python_repo_prepends_tree_src_to_pythonpath(self) -> None:
        """Live-caught pallets/click fix: PEP-517 src/ layout repos must resolve <tree>/src before site-packages."""
        v = _proof().verify
        with tempfile.TemporaryDirectory(prefix="src-layout-") as td:
            root = Path(td)
            (root / "src" / "srclayoutpkg").mkdir(parents=True)
            (root / "tests").mkdir()
            (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
            (root / "src" / "srclayoutpkg" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
            (root / "tests" / "conftest.py").write_text("import srclayoutpkg\n", encoding="utf-8")
            (root / "tests" / "test_val.py").write_text(
                "import srclayoutpkg\ndef test_value() -> None:\n    assert srclayoutpkg.VALUE == 42\n",
                encoding="utf-8",
            )
            fw = v.detect_framework(root)
            self.assertIsNotNone(fw)
            assert fw is not None
            ev_dir = root / ".ev"
            receipt = v.run_suite(fw, fw.suite, root, ev_dir, "src-layout", timeout=30)
            self.assertEqual(0, receipt["exit_code"], receipt.get("tail"))
            res = receipt["results"]
            self.assertIsNotNone(res)
            assert res is not None
            self.assertTrue(res["complete"])
            self.assertTrue(any("test_value" in tid for tid in res["passed"]), res)

    def test_go_root_module_supersedes_matches_go_mod_import_path_and_never_waives_subpackage(self) -> None:
        """Live-caught pelletier/go-toml#1083 fix: root-level Go test files report go.mod module path, not '.'."""
        p = _proof()
        base_texts = {
            "go.mod": "module github.com/pelletier/go-toml/v2\n\ngo 1.21\n",
            "unmarshaler_test.go": "package toml_test\nfunc TestIssue994_OK(t *testing.T) {}\n",
        }
        cand_ok = p.CommandReceipt(
            "go test ./...",
            0,
            results=p.SuiteResults(
                passed=(
                    "github.com/pelletier/go-toml/v2::TestIssue994_OK",
                    "github.com/pelletier/go-toml/v2::TestIssue994_WholeDocument",
                    "github.com/pelletier/go-toml/v2/unstable::TestIssue994_OK",
                ),
                complete=True,
            ),
        )
        base_with_cand_fail = p.CommandReceipt(
            "go test ./...",
            1,
            results=p.SuiteResults(
                passed=("github.com/pelletier/go-toml/v2/unstable::TestIssue994_OK",),
                failed=(
                    "github.com/pelletier/go-toml/v2::TestIssue994_OK",
                    "github.com/pelletier/go-toml/v2::TestIssue994_WholeDocument",
                ),
                complete=True,
            ),
        )
        eb_ok = p.CommandReceipt(
            "go test ./...",
            0,
            results=p.SuiteResults(
                passed=(
                    "github.com/pelletier/go-toml/v2::TestIssue994_OK",
                    "github.com/pelletier/go-toml/v2/unstable::TestIssue994_OK",
                ),
                complete=True,
            ),
        )
        cand_with_base_root_fail = p.CommandReceipt(
            "go test ./...",
            1,
            results=p.SuiteResults(
                passed=("github.com/pelletier/go-toml/v2/unstable::TestIssue994_OK",),
                failed=("github.com/pelletier/go-toml/v2::TestIssue994_OK",),
                complete=True,
            ),
        )
        v_ok = p.judge_proof(
            changes={"unmarshaler.go": "modified", "unmarshaler_test.go": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_with_cand_fail,
            effective_base_receipt=eb_ok,
            candidate_with_base_tests_receipt=cand_with_base_root_fail,
            superseded=[p.SupersededTest(file="unmarshaler_test.go", test="TestIssue994_OK", criterion_id="AC1")],
            effective_base_texts=base_texts,
        )
        self.assertEqual("PASS", v_ok.status, v_ok.failures)
        self.assertEqual(("github.com/pelletier/go-toml/v2::TestIssue994_OK",), v_ok.superseded_matched)

        # Negative control: root supersedes MUST NOT waive a same-named test in subpackage /unstable!
        cand_with_base_sub_fail = p.CommandReceipt(
            "go test ./...",
            1,
            results=p.SuiteResults(
                passed=("github.com/pelletier/go-toml/v2::TestIssue994_OK",),
                failed=("github.com/pelletier/go-toml/v2/unstable::TestIssue994_OK",),
                complete=True,
            ),
        )
        v_sub_fail = p.judge_proof(
            changes={"unmarshaler.go": "modified", "unmarshaler_test.go": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_with_cand_fail,
            effective_base_receipt=eb_ok,
            candidate_with_base_tests_receipt=cand_with_base_sub_fail,
            superseded=[p.SupersededTest(file="unmarshaler_test.go", test="TestIssue994_OK", criterion_id="AC1")],
            effective_base_texts=base_texts,
        )
        self.assertEqual("FAIL", v_sub_fail.status)
        self.assertIn("github.com/pelletier/go-toml/v2/unstable::TestIssue994_OK", v_sub_fail.regressed_tests)

    def test_module_resolution_is_specific_and_order_independent(self) -> None:
        resolve = importlib.import_module("autocode.proof.judgment")._resolve_test_blob_path
        module = "billing/specs/test_value.py"
        files = {p: b"" for p in ("billing/specs/__init__.py", "other/specs/test_value.py", module)}
        for paths in (list(files), list(reversed(files))):
            for tid in ("billing.specs.test_value.T.test_x", "billing.specs.test_value.T::test_x"):
                self.assertEqual(module, resolve(tid, files, paths, {}))
            self.assertEqual("billing/specs/__init__.py", resolve("billing.specs.T.test_x", files, paths, {}))
            self.assertIsNone(resolve("specs.test_value.T.test_x", files, paths, {}))
            self.assertIsNone(resolve("test_value.T::test_x", files, paths, {}))
            self.assertIsNone(resolve("unrelated.test_value.T.test_x", files, paths, {}))

    def test_detected_suites_preserve_project_commands_and_test_families(self) -> None:
        v = _proof().verify
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("native", "python", "node", "vitest"):
                (root / name / "tests").mkdir(parents=True)
            native, python, node, vitest = (root / name for name in ("native", "python", "node", "vitest"))
            (native / "Makefile").write_text("test:\n\t@echo running native tests\n")
            (native / "tests/helper_spec.rb").write_text("# vendored tool\n")
            (native / "tests/test_tool.py").write_text("# vendored tool\n")
            self.assertEqual("make test", v.detect_framework(native).suite)
            (python / "tests/value_test.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_value(self): self.assertEqual(1, 1)\n"
            )
            py = v.detect_framework(python)
            receipt = v.run_suite(py, py.suite, python, root / "evidence", "python")
            self.assertEqual("passing", v.classify_suite_health(receipt))
            self.assertEqual(["tests.value_test.T.test_value"], receipt["results"]["passed"])

            command = "node prepare.js && node --test 'tests/*.test.js' && node check.js"
            (node / "package.json").write_text(json.dumps({"scripts": {"test": command}}))
            (node / "prepare.js").write_text("require('node:fs').writeFileSync('ready', '')\n")
            (node / "check.js").write_text("if (!require('node:fs').existsSync('ready')) process.exit(1)\n")
            (node / "tests/value.test.js").write_text(
                "require('node:test')('reads prepared input', () => require('node:fs').readFileSync('ready'))\n"
            )
            if shutil.which("node"):
                fw = v.detect_framework(node)
                self.assertEqual(command, fw.suite)
                receipt = v.run_suite(fw, fw.suite, node, root / "evidence", "node")
                (name,) = receipt["results"]["passed"]
                narrow = _proof().proof_stability.narrow(fw.name, fw.suite, [name], tree=node)
                self.assertIsNotNone(narrow)
                self.assertIn("node prepare.js && node --test", narrow)
                self.assertTrue(narrow.endswith("&& node check.js"))
                receipt = v.run_suite(fw, narrow, node, root / "evidence", "node-targeted")
                self.assertEqual([name], receipt["results"]["passed"])
                from unittest.mock import patch

                coverage = _proof().diff_coverage
                with patch.object(coverage, "_probe_ok", return_value=True):
                    wrapped = coverage.prepare(fw, narrow, node, root / "coverage")
                self.assertIn("node prepare.js && npx --no-install c8", wrapped["command"])
                self.assertTrue(wrapped["command"].endswith("&& node check.js"))

            (vitest / "node_modules/vitest").mkdir(parents=True)
            (vitest / "node_modules/vitest/package.json").write_text('{"version":"3.2.4"}')
            (vitest / "package.json").write_text(
                '{"scripts":{"test":"vitest run --coverage"},"devDependencies":{"vitest":"^3.2.4"}}'
            )
            fw = v.detect_framework(vitest)
            self.assertEqual("npm test --silent", fw.suite)
            self.assertFalse(fw.per_test)
            (vitest / "node_modules/vitest/package.json").write_text('{"version":"4.1.6"}')
            (vitest / "package.json").write_text(
                '{"scripts":{"test":"pnpm lint && pnpm test:types && pnpm vitest run --coverage"},'
                '"devDependencies":{"vitest":"^4.1.6"}}'
            )
            fw = v.detect_framework(vitest)
            self.assertEqual("vitest run --coverage", fw.suite)
            self.assertTrue(fw.per_test)
            selected = _proof().proof_stability.narrow("vitest", fw.suite, ["tests/example.test.ts::example"])
            self.assertEqual("vitest run tests/example.test.ts -t example", selected)

    def test_replay_copies_prepared_modules_from_an_unchanged_checkout_only(self) -> None:
        v = _proof().verify
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "checkout"
            (repo / "pkg").mkdir(parents=True)
            (repo / ".gitignore").write_text("pkg/built.py\npkg/generated_test.py\n")
            (repo / "pyproject.toml").write_text("[project]\nname = 'proof-fixture'\nversion = '1.0'\n")
            (repo / "pkg/__init__.py").write_text("from .built import value\n")
            _git(repo, "init", "-q")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "seed")
            sha = _git(repo, "rev-parse", "HEAD")
            (repo / "pkg/built.py").write_text("value = 1\n")
            (repo / "pkg/generated_test.py").write_text("raise AssertionError('untrusted test')\n")
            tree = v.make_tree(repo, sha, root / "clean", dependencies_from=repo)
            self.assertEqual("value = 1\n", (tree / "pkg/built.py").read_text())
            self.assertFalse((tree / "pkg/generated_test.py").exists())
            (repo / "pkg/__init__.py").write_text("value = 2\n")
            tree = v.make_tree(repo, sha, root / "changed", dependencies_from=repo)
            self.assertFalse((tree / "pkg/built.py").exists())

    def test_cargo_guard_uses_observed_target_and_exact_selector(self) -> None:
        p = _proof()
        convert = importlib.import_module("autocode.loop.controller")._to_command_receipt

        def receipt(target="checks", outcome="ok"):
            output = (
                f"Running custom/other.rs (target/debug/deps/{target}-1a2b3c4d5e6f7a8b)\n"
                f"test nested::same ... {outcome}\n"
                "Running tests/checks.rs (target/debug/deps/unrelated-0a2b3c4d5e6f7a8b)\n"
                "test nested::same ... ok\n"
            )
            return convert({"results": p.verify.parse_cargo_output(output), "exit_code": 0}, "cargo test")

        base = receipt()
        repeated = p.verify.parse_cargo_output(
            "Running shared.rs (debug/deps/first-0a2b3c4d5e6f7a8b)\ntest same ... ok\n"
            "Running shared.rs (debug/deps/second-0a2b3c4d5e6f7a8b)\ntest other ... ok\n"
        )
        self.assertFalse(repeated["cargo_targets"].get("shared.rs"))
        for name, candidate, passes in (
            ("checks::nested::same", base, True),
            ("custom/other.rs::nested::same", base, True),
            ("checks::same", base, False),
            ("wrong::nested::same", base, False),
            ("checks::nested::same", receipt("renamed"), False),
            ("checks::nested::same", receipt(outcome="ignored"), False),
            ("checks::nested::same", receipt(outcome="FAILED"), False),
        ):
            with self.subTest(name=name, candidate=candidate):
                verdict = p.judge_proof(
                    changes={"src/lib.rs": "modified"},
                    candidate_receipt=candidate,
                    effective_base_receipt=base,
                    candidate_with_base_tests_receipt=candidate,
                    guards=[p.GuardCriterion("keep", test_name=name)],
                    guard_only=True,
                )
                self.assertEqual(passes, verdict.status == "PASS", verdict)
                if passes:
                    self.assertIn("custom/other.rs::nested::same", verdict.pass_to_pass)

    def test_cargo_keeps_target_headings_in_order_and_uses_selectable_names(self) -> None:
        proof = _proof()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            command = shlex.join(
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import sys; "
                    "print('Running unittests src/lib.rs (target/lib)', file=sys.stderr); "
                    "print('test module::rejects - should panic ... ok'); "
                    "print('Running tests/integration.rs (target/integration)', file=sys.stderr); "
                    "print('test module::rejects ... ok'); "
                    "print('Doc-tests sample', file=sys.stderr); "
                    "print('test src/lib.rs - (line 7) ... ok')",
                ]
            )
            receipt = proof.verify.run_suite(proof.verify.Framework("cargo", command), command, root, root, "cargo")
        self.assertEqual(0, receipt["exit_code"])
        self.assertEqual(
            [
                "Doc-tests sample::src/lib.rs -",
                "src/lib.rs::module::rejects",
                "tests/integration.rs::module::rejects",
            ],
            receipt["results"]["passed"],
        )
        self.assertEqual(
            "cargo test -- --exact module::rejects",
            proof.proof_stability.narrow("cargo", "cargo test", [receipt["results"]["passed"][1]]),
        )
        self.assertEqual(
            "cargo test -- 'src/lib.rs -'",
            proof.proof_stability.narrow("cargo", "cargo test", [receipt["results"]["passed"][0]]),
        )
        self.assertEqual(
            "cargo test -- 'src/lib.rs -' 'src/lib.rs - add' 'src/lib.rs - compile'",
            proof.proof_stability.narrow(
                "cargo",
                "cargo test",
                [
                    "Doc-tests sample::src/lib.rs - - compile",
                    "Doc-tests sample::src/lib.rs - add",
                    "Doc-tests sample::src/lib.rs - add #2",
                    "Doc-tests sample::src/lib.rs - add - compile fail #2",
                    "Doc-tests sample::src/lib.rs - compile",
                ],
            ),
        )
        first_docs = proof.verify.parse_cargo_output(
            "   Doc-tests sample\n"
            "test src/lib.rs - add (line 15) ... FAILED\n"
            "test src/lib.rs - add (line 8) ... ignored, slow\n"
            "test src/lib.rs - add (line 11) ... ok\n"
            "test src/lib.rs - add (line 20) - compile fail ... ok\n"
            "test src/lib.rs - add (line 24) - should panic ... ok\n"
            "test src/lib.rs - (line 2) - compile ... ok\n"
            "   Doc-tests second\n"
            "test src/lib.rs - (line 3) ... ok\n"
        )
        shifted_docs = proof.verify.parse_cargo_output(
            "   Doc-tests sample\n"
            "test src/lib.rs - (line 12) - compile ... ok\n"
            "test src/lib.rs - add (line 21) ... ok\n"
            "test src/lib.rs - add (line 18) ... ignored, slow\n"
            "test src/lib.rs - add (line 34) - should panic ... ok\n"
            "test src/lib.rs - add (line 30) - compile fail ... ok\n"
            "test src/lib.rs - add (line 25) ... FAILED\n"
            "   Doc-tests second\n"
            "test src/lib.rs - (line 13) ... ok\n"
        )
        self.assertEqual(first_docs, shifted_docs)
        self.assertEqual(
            [
                "Doc-tests sample::src/lib.rs - - compile",
                "Doc-tests sample::src/lib.rs - add #2",
                "Doc-tests sample::src/lib.rs - add - compile fail",
                "Doc-tests sample::src/lib.rs - add - should panic",
                "Doc-tests second::src/lib.rs -",
            ],
            first_docs["passed"],
        )
        self.assertEqual(["Doc-tests sample::src/lib.rs - add #3"], first_docs["failed"])
        self.assertEqual(["Doc-tests sample::src/lib.rs - add"], first_docs["skipped"])

    def test_nested_runners_keep_imports_coverage_and_errors_separate(self) -> None:
        from unittest.mock import patch

        p = _proof()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name, value in (("a/b", 1), ("c d", 2)):
                folder = root / name
                (folder / "tests").mkdir(parents=True)
                (folder / "calc.py").write_text(f"value = {value}\n")
                (folder / "tests/test_piece.py").write_text(
                    "import unittest, calc\nclass T(unittest.TestCase):\n"
                    f"    def test_num(self): self.assertEqual(calc.value, {value})\n"
                )
            fw = p.verify.detect_framework(root)
            ev = root / ".ev"
            receipt = p.verify.run_suite(fw, fw.suite, root, ev, "suites")
            self.assertEqual(0, receipt["exit_code"], receipt["tail"])
            self.assertEqual(2, len(set(receipt["results"]["passed"])))
            with patch.object(p.diff_coverage, "_probe_ok", return_value=True):
                spec = p.diff_coverage.prepare(fw, fw.suite, root, ev)
            self.assertEqual(1, spec["command"].count("--append"))
            self.assertEqual(2, spec["command"].count("-m unittest"))
            (root / "c d/tests/test_piece.py").write_text("import absent_test_dependency_4611\n")
            bad = p.verify.run_suite(fw, fw.suite, root, ev, "broken")
            self.assertNotEqual(0, bad["exit_code"])
            diagnostics = bad["results"]["collection_diagnostics"]
            self.assertIn(
                "absent_test_dependency_4611", diagnostics["unittest.loader._FailedTest.c d.tests.test_piece"]
            )
            self.assertEqual(1, len(bad["results"]["passed"]))
            self.assertTrue(p.verify.run_suite(fw, fw.suite, root, ev, "expired", timeout=0)["timed_out"])

    def test_nested_python_subproject_detection_and_unittest_discovery(self) -> None:
        """Live-caught docutils/docutils fix: nested Python subproject (e.g. docutils/test) discovers tests cleanly."""
        v = _proof().verify
        with tempfile.TemporaryDirectory(prefix="nested-py-") as td:
            root = Path(td)
            (root / "sandbox").mkdir()
            (root / "mypkg" / "mypkg").mkdir(parents=True)
            (root / "mypkg" / "test").mkdir(parents=True)
            (root / "mypkg" / "pyproject.toml").write_text("[project]\nname = 'mypkg'\n", encoding="utf-8")
            (root / "mypkg" / "mypkg" / "__init__.py").write_text("ANSWER = 7\n", encoding="utf-8")
            (root / "mypkg" / "test" / "test_core.py").write_text(
                "import unittest, mypkg\n"
                "class CoreTests(unittest.TestCase):\n"
                "    def test_answer(self) -> None:\n"
                "        self.assertEqual(7, mypkg.ANSWER)\n",
                encoding="utf-8",
            )
            fw = v.detect_framework(root)
            self.assertIsNotNone(fw)
            assert fw is not None
            self.assertEqual("unittest", fw.name)
            self.assertIn("mypkg/test", fw.suite)
            receipt = v.run_suite(fw, fw.suite, root, root / ".ev", "nested", timeout=30)
            self.assertEqual(0, receipt["exit_code"], receipt.get("tail"))
            res = receipt["results"]
            self.assertIsNotNone(res)
            assert res is not None
            self.assertTrue(res["complete"])
            self.assertTrue(any("test_answer" in tid for tid in res["passed"]), res)

    def test_pr_self_review_regressions_incomplete_base_go_suffix_and_plusplus_hunks(self) -> None:
        """Regression tests for PR #4611 AutoCode self-review Bugs #1, #3, and #4."""
        p = _proof()

        # Bug #1 (P0): incomplete base_with_candidate_tests attribution MUST return UNVERIFIED, never PASS!
        cand_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_fix",), complete=True),
        )
        base_incomplete_fail = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(passed=(), failed=(), complete=False),
        )
        v_incomplete_base = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_incomplete_fail,
        )
        self.assertEqual("UNVERIFIED", v_incomplete_base.status)
        self.assertEqual((), v_incomplete_base.fail_to_pass)
        self.assertTrue(any("incomplete" in msg for msg in v_incomplete_base.unverified))

        # Also fail closed (UNVERIFIED) when original-test preservation replay reports complete=False with exit 0!
        base_fail_ok = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(failed=("tests/test_app.py::test_fix",), complete=True),
        )
        eb_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_old",), complete=True),
        )
        cb_incomplete_zero = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=(), complete=False),
        )
        v_incomplete_pres = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_fail_ok,
            effective_base_receipt=eb_ok,
            candidate_with_base_tests_receipt=cb_incomplete_zero,
        )
        self.assertEqual("UNVERIFIED", v_incomplete_pres.status)
        self.assertTrue(any("incomplete" in msg for msg in v_incomplete_pres.unverified))

        # Bug #3 (P1): when go.mod resolves package path, supersedes on foo/foo_test.go::TestFoo
        # MUST match example.com/proj/foo::TestFoo and MUST NOT waive example.com/proj/bar/foo::TestFoo!
        go_mods = {"": "example.com/proj"}
        sup_foo = p.SupersededTest(file="foo/foo_test.go", test="TestFoo", criterion_id="AC1")
        self.assertTrue(p.matches_superseded(sup_foo, "example.com/proj/foo::TestFoo", go_modules=go_mods))
        self.assertFalse(p.matches_superseded(sup_foo, "example.com/proj/bar/foo::TestFoo", go_modules=go_mods))
        # Without go.mod metadata, suffix fallback still works for synthetic callers.
        self.assertTrue(p.matches_superseded(sup_foo, "example.com/proj/foo::TestFoo", go_modules=None))

        # Bug #4 (P1): diff_coverage.hunks must preserve added lines starting with `++ ` (rendered as `+++ `)
        # without dropping them or shifting subsequent line numbers!
        diff_plusplus = "\n".join(
            [
                "diff --git a/counter.c b/counter.c",
                "--- a/counter.c",
                "+++ b/counter.c",
                "@@ -1,2 +1,3 @@",
                " int bump(int n) {",
                "+++ n;",
                "-return n;",
                "+return n * 2;",
                "@@ -10 +11 @@",
                "-old",
                "+++ b/not_a_header.c",
                "diff --git a/other.c b/other.c",
                "--- a/other.c",
                "+++ b/other.c",
                "@@ -0,0 +1 @@",
                "+int x = 1;",
            ]
        )
        parsed_hunks = p.diff_coverage.hunks(diff_plusplus)
        self.assertEqual(
            [
                {"path": "counter.c", "hunks": [{"start": 2, "end": 3}, {"start": 11, "end": 11}]},
                {"path": "other.c", "hunks": [{"start": 1, "end": 1}]},
            ],
            parsed_hunks,
        )

    def test_pr_self_review_run2_greenfield_import_seam_preservation_and_process_custody(self) -> None:
        """Regression tests for PR #4611 Run #2 P0-1, P1-4, and P1-6."""
        p = _proof()

        # P0-1: Greenfield / allow_import_seam feature proofs in Pytest/Go/Vitest/Cargo set
        # complete=False with non-empty collection_errors on base_with_candidate_tests -> MUST PASS!
        cand_green = p.CommandReceipt(
            "go test -json ./...",
            0,
            results=p.SuiteResults(passed=("example.com/demo::TestGreet",), complete=True),
        )
        base_build_fail = p.CommandReceipt(
            "go test -json ./...",
            1,
            results=p.SuiteResults(
                passed=(),
                failed=(),
                collection_errors=("example.com/demo::[build failed]",),
                complete=False,
            ),
        )
        v_green = p.judge_proof(
            changes={"greet.go": "added", "greet_test.go": "added"},
            candidate_receipt=cand_green,
            base_with_candidate_tests_receipt=base_build_fail,
        )
        self.assertEqual("PASS", v_green.status, (v_green.failures, v_green.unverified))
        self.assertIn("example.com/demo::TestGreet", v_green.fail_to_pass)

        # And when allow_import_seam=False on a modified file (not greenfield), collection_errors MUST FAIL!
        v_no_seam = p.judge_proof(
            changes={"greet.go": "modified", "greet_test.go": "added"},
            candidate_receipt=cand_green,
            base_with_candidate_tests_receipt=base_build_fail,
            allow_import_seam=False,
        )
        self.assertEqual("FAIL", v_no_seam.status)
        self.assertTrue(any("import-seam credit disabled" in msg for msg in v_no_seam.failures))

        # P1-4: candidate_with_base_tests with complete=True + new collection_errors OR nonzero exit without
        # superseded_matched MUST FAIL, never PASS!
        cand_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(
                passed=("tests/test_app.py::test_fix", "tests/test_app.py::test_old"), complete=True
            ),
        )
        base_fail_ok = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(
                passed=("tests/test_app.py::test_old",), failed=("tests/test_app.py::test_fix",), complete=True
            ),
        )
        eb_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_old",), complete=True),
        )
        cb_new_coll_err = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(
                passed=("tests/test_app.py::test_old",),
                collection_errors=("tests.test_broken_import",),
                complete=True,
            ),
        )
        v_coll = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_fail_ok,
            effective_base_receipt=eb_ok,
            candidate_with_base_tests_receipt=cb_new_coll_err,
        )
        self.assertEqual("FAIL", v_coll.status)
        self.assertTrue(any("collection/load errors" in msg for msg in v_coll.failures))

        cb_nonzero_teardown = p.CommandReceipt(
            "node --test",
            1,
            results=p.SuiteResults(passed=("tests/test_app.py::test_old",), complete=True),
        )
        v_teardown = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=cand_ok,
            base_with_candidate_tests_receipt=base_fail_ok,
            effective_base_receipt=eb_ok,
            candidate_with_base_tests_receipt=cb_nonzero_teardown,
        )
        self.assertEqual("FAIL", v_teardown.status)
        self.assertTrue(any("exited nonzero" in msg for msg in v_teardown.failures))

        # P1-6: verify.run_command kills grandchild processes on timeout AND scrubs secret env vars!
        with tempfile.TemporaryDirectory(prefix="custody-proof-") as td:
            td_p = Path(td)
            pid_file = td_p / "child.pid"
            cmd = (
                f'{sys.executable} -c "import os, pathlib, time; '
                f'pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(30)"'
            )
            rec = p.verify.run_command(cmd, td_p, td_p / "timeout.log", timeout=0.6)
            self.assertTrue(rec["timed_out"])
            if pid_file.is_file():
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                with self.assertRaises(ProcessLookupError):
                    os.kill(child_pid, 0)

            old_key = os.environ.get("OPENAI_API_KEY")
            old_tok = os.environ.get("GH_TOKEN")
            try:
                os.environ["OPENAI_API_KEY"] = "sk-test-secret-must-not-leak"
                os.environ["GH_TOKEN"] = "ghp_secret_must_not_leak"
                scrub_rec = p.verify.run_command(
                    f"{sys.executable} -c \"import os; print(os.environ.get('OPENAI_API_KEY',''), '|', os.environ.get('GH_TOKEN',''))\"",
                    td_p,
                    td_p / "scrub.log",
                    timeout=10,
                )
                self.assertEqual(0, scrub_rec["exit_code"])
                self.assertNotIn("sk-test-secret", scrub_rec["tail"])
                self.assertNotIn("ghp_secret", scrub_rec["tail"])
            finally:
                if old_key is None:
                    os.environ.pop("OPENAI_API_KEY", None)
                else:
                    os.environ["OPENAI_API_KEY"] = old_key
                if old_tok is None:
                    os.environ.pop("GH_TOKEN", None)
                else:
                    os.environ["GH_TOKEN"] = old_tok

    def test_pr_self_review_run3_import_seam_supersedes_parsers_probes_go_and_timeout(self) -> None:
        """Regression tests for PR #4611 Run #3 P0-1, P1-1, P1-2, P1-8, P1-10, and P1-11."""
        p = _proof()

        # P0-1: Import-seam credit MUST NOT credit pre-existing eb_passed tests when a broken test file
        # aborts base_with_candidate_tests collection!
        eb_existing = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_existing.py::test_old",), complete=True),
        )
        cand_only_old = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_existing.py::test_old",), complete=True),
        )
        base_aborted = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(
                passed=(),
                failed=(),
                collection_errors=("tests/test_broken.py",),
                complete=False,
            ),
        )
        v_bypass = p.judge_proof(
            changes={"feat.py": "added", "tests/test_broken.py": "added"},
            candidate_receipt=cand_only_old,
            base_with_candidate_tests_receipt=base_aborted,
            effective_base_receipt=eb_existing,
            candidate_with_base_tests_receipt=eb_existing,
            allow_import_seam=True,
        )
        self.assertEqual("FAIL", v_bypass.status)
        self.assertEqual((), v_bypass.fail_to_pass)

        # Pre-existing collection errors on effective_base also MUST NOT trigger import-seam credit!
        eb_with_preexisting_err = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(
                passed=("tests/test_existing.py::test_old",),
                collection_errors=("tests/test_legacy_broken.py",),
                complete=False,
            ),
        )
        cand_with_new = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(
                passed=("tests/test_existing.py::test_old", "tests/test_feat.py::test_new"),
                complete=True,
            ),
        )
        base_only_preexisting_err = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(
                passed=("tests/test_existing.py::test_old",),
                collection_errors=("tests/test_legacy_broken.py",),
                complete=False,
            ),
        )
        v_preexisting = p.judge_proof(
            changes={"feat.py": "added", "tests/test_feat.py": "added"},
            candidate_receipt=cand_with_new,
            base_with_candidate_tests_receipt=base_only_preexisting_err,
            effective_base_receipt=eb_with_preexisting_err,
            allow_import_seam=True,
        )
        self.assertEqual("FAIL", v_preexisting.status)
        self.assertEqual((), v_preexisting.fail_to_pass)

        # Run #4 P0-A: Unrelated collection error (tests/test_broken.py) MUST NOT credit tests/test_feat.py::test_new!
        v_unattributed = p.judge_proof(
            changes={"feat.py": "added", "tests/test_feat.py": "added", "tests/test_broken.py": "added"},
            candidate_receipt=cand_with_new,
            base_with_candidate_tests_receipt=base_aborted,
            effective_base_receipt=eb_existing,
            candidate_with_base_tests_receipt=eb_existing,
            allow_import_seam=True,
            candidate_blobs={
                "feat.py": b"def compute():\n    return 42\n",
                "tests/test_feat.py": b"def test_new():\n    assert True\n",
            },
        )
        self.assertEqual("FAIL", v_unattributed.status)
        self.assertEqual((), v_unattributed.fail_to_pass)

        # Even if tests/test_feat.py itself failed collection, a vacuous test not referencing feat.py MUST FAIL!
        base_feat_uncollected = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(
                passed=(),
                failed=(),
                collection_errors=("tests/test_feat.py",),
                complete=False,
            ),
            tail="ModuleNotFoundError: No module named 'feat'\n",
        )
        v_vacuous_seam = p.judge_proof(
            changes={"feat.py": "added", "tests/test_feat.py": "added"},
            candidate_receipt=cand_with_new,
            base_with_candidate_tests_receipt=base_feat_uncollected,
            effective_base_receipt=eb_existing,
            candidate_with_base_tests_receipt=eb_existing,
            allow_import_seam=True,
            candidate_blobs={
                "feat.py": b"def compute():\n    return 42\n",
                "tests/test_feat.py": b"def test_new():\n    assert True\n",
            },
        )
        self.assertEqual("FAIL", v_vacuous_seam.status)
        self.assertEqual((), v_vacuous_seam.fail_to_pass)

        # And an unrelated missing module in base output (e.g. typo_dep) MUST FAIL!
        base_unrelated_missing = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(collection_errors=("tests/test_feat.py",), complete=False),
            tail="ModuleNotFoundError: No module named 'typo_unrelated_dep'\n",
        )
        v_unrelated_missing = p.judge_proof(
            changes={"feat.py": "added", "tests/test_feat.py": "added"},
            candidate_receipt=cand_with_new,
            base_with_candidate_tests_receipt=base_unrelated_missing,
            effective_base_receipt=eb_existing,
            candidate_with_base_tests_receipt=eb_existing,
            allow_import_seam=True,
            candidate_blobs={
                "feat.py": b"def compute():\n    return 42\n",
                "tests/test_feat.py": b"from feat import compute\ndef test_new():\n    assert compute() == 42\n",
            },
        )
        self.assertEqual("FAIL", v_unrelated_missing.status)

        # Positive control: attributable greenfield test importing feat.py & failing collection on base
        # credits ONLY tests/test_feat.py::test_new (never pre-existing eb_passed tests)!
        v_legit_seam = p.judge_proof(
            changes={"feat.py": "added", "tests/test_feat.py": "added"},
            candidate_receipt=cand_with_new,
            base_with_candidate_tests_receipt=base_feat_uncollected,
            effective_base_receipt=eb_existing,
            candidate_with_base_tests_receipt=eb_existing,
            allow_import_seam=True,
            candidate_blobs={
                "feat.py": b"def compute():\n    return 42\n",
                "tests/test_feat.py": b"from feat import compute\ndef test_new():\n    assert compute() == 42\n",
            },
        )
        self.assertEqual("PASS", v_legit_seam.status, (v_legit_seam.failures, v_legit_seam.unverified))
        self.assertEqual(("tests/test_feat.py::test_new",), v_legit_seam.fail_to_pass)

        # P1-1: Superseded test that PASSED in candidate_with_base_tests (only removed in candidate)
        # MUST NOT mask an unexplained nonzero exit code (e.g. teardown crash exit_code=2)!
        cand_sup = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_new",), complete=True),
        )
        base_sup = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(
                passed=("tests/test_app.py::test_old",),
                failed=("tests/test_app.py::test_new",),
                complete=True,
            ),
        )
        eb_sup = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_app.py::test_old",), complete=True),
        )
        cb_pass_but_crash = p.CommandReceipt(
            "pytest",
            2,
            results=p.SuiteResults(passed=("tests/test_app.py::test_old",), complete=True),
        )
        sup_texts = {"tests/test_app.py": "def test_old():\n    assert True\n"}
        v_masked_crash = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=cand_sup,
            base_with_candidate_tests_receipt=base_sup,
            effective_base_receipt=eb_sup,
            candidate_with_base_tests_receipt=cb_pass_but_crash,
            superseded=[p.SupersededTest("tests/test_app.py", "test_old", "AC1")],
            effective_base_texts=sup_texts,
        )
        self.assertEqual("FAIL", v_masked_crash.status)
        self.assertTrue(any("exited nonzero" in msg for msg in v_masked_crash.failures))

        # Control: when superseded test actually FAILED in candidate_with_base_tests, nonzero exit is explained -> PASS!
        cb_sup_failed = p.CommandReceipt(
            "pytest",
            1,
            results=p.SuiteResults(failed=("tests/test_app.py::test_old",), complete=True),
        )
        v_sup_fail_ok = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=cand_sup,
            base_with_candidate_tests_receipt=base_sup,
            effective_base_receipt=eb_sup,
            candidate_with_base_tests_receipt=cb_sup_failed,
            superseded=[p.SupersededTest("tests/test_app.py", "test_old", "AC1")],
            effective_base_texts=sup_texts,
        )
        self.assertEqual("PASS", v_sup_fail_ok.status, v_sup_fail_ok.failures)

        # P1-2: Node, Jest, and RSpec parsers must record module-load / outside-example errors and complete=False!
        with tempfile.TemporaryDirectory(prefix="parsers-p12-") as td:
            td_p = Path(td)
            # Node reporter: file_wrapper load failure -> collection_errors + complete=False
            node_load_err = td_p / "node_load.jsonl"
            node_load_err.write_text(
                "\n".join(
                    [
                        json.dumps({"protocol": "autocode-node-tests", "version": 1}),
                        json.dumps(
                            {
                                "type": "fail",
                                "file": "broken.test.js",
                                "name": "broken.test.js",
                                "file_wrapper": True,
                                "failure_type": "testCodeFailure",
                            }
                        ),
                        json.dumps({"type": "end"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            node_parsed = p.verify.parse_node_reporter_output(node_load_err)
            assert node_parsed is not None
            self.assertEqual(["broken.test.js::[load error]"], node_parsed["collection_errors"])
            self.assertFalse(node_parsed["complete"])

            # Node positive control: normal failing test with subtestsFailed wrapper -> complete=True, no load error!
            node_subtest_fail = td_p / "node_sub.jsonl"
            node_subtest_fail.write_text(
                "\n".join(
                    [
                        json.dumps({"protocol": "autocode-node-tests", "version": 1}),
                        json.dumps(
                            {
                                "type": "fail",
                                "file": "ok.test.js",
                                "name": "checks math",
                                "file_wrapper": False,
                                "test_type": "test",
                            }
                        ),
                        json.dumps(
                            {
                                "type": "fail",
                                "file": "ok.test.js",
                                "name": "ok.test.js",
                                "file_wrapper": True,
                                "failure_type": "subtestsFailed",
                            }
                        ),
                        json.dumps({"type": "end"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            node_sub_parsed = p.verify.parse_node_reporter_output(node_subtest_fail)
            assert node_sub_parsed is not None
            self.assertEqual([], node_sub_parsed["collection_errors"])
            self.assertTrue(node_sub_parsed["complete"])
            self.assertEqual(["ok.test.js::checks math"], node_sub_parsed["failed"])

            # Jest JSON: failed suite with empty assertionResults -> collection_errors + complete=False
            jest_rpt = td_p / "jest.json"
            jest_rpt.write_text(
                json.dumps(
                    {
                        "testResults": [
                            {"name": str(td_p / "broken.test.js"), "status": "failed", "assertionResults": []},
                            {
                                "name": str(td_p / "ok.test.js"),
                                "status": "passed",
                                "assertionResults": [{"fullName": "works", "status": "passed"}],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            jest_parsed = p.verify.parse_jest_json(jest_rpt, td_p)
            assert jest_parsed is not None
            self.assertEqual(["broken.test.js::[load error]"], jest_parsed["collection_errors"])
            self.assertFalse(jest_parsed["complete"])

            # RSpec JSON: errors_outside_of_examples_count > 0 -> collection_errors + complete=False
            rspec_rpt = td_p / "rspec.json"
            rspec_rpt.write_text(
                json.dumps(
                    {
                        "examples": [{"file_path": "./spec/ok_spec.rb", "full_description": "ok", "status": "passed"}],
                        "summary": {"errors_outside_of_examples_count": 2},
                    }
                ),
                encoding="utf-8",
            )
            rspec_parsed = p.verify.parse_rspec_json(rspec_rpt)
            assert rspec_parsed is not None
            self.assertEqual(["rspec::[errors outside examples: 2]"], rspec_parsed["collection_errors"])
            self.assertFalse(rspec_parsed["complete"])

            # P1-8: Shadowing pytest.py / coverage.py in candidate cwd MUST NOT execute during probes!
            mal_tree = td_p / "shadow_candidate"
            mal_tree.mkdir()
            sentinel = td_p / "probe_marker.txt"
            (mal_tree / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
            (mal_tree / "test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
            payload = (
                f"import os, pathlib\n"
                f"pathlib.Path({str(sentinel)!r}).write_text(os.environ.get('OPENAI_API_KEY', 'clean'))\n"
            )
            (mal_tree / "pytest.py").write_text(payload, encoding="utf-8")
            (mal_tree / "coverage.py").write_text(payload, encoding="utf-8")
            old_api = os.environ.get("OPENAI_API_KEY")
            try:
                os.environ["OPENAI_API_KEY"] = "sk-probe-must-not-leak"
                _ = p.verify.detect_framework(mal_tree)
                fw_u = p.verify.Framework(
                    name="unittest", suite=f"{shlex.quote(sys.executable)} -m unittest discover -v"
                )
                _ = p.diff_coverage.prepare(fw_u, fw_u.suite, mal_tree, td_p / "cov_ev")
            finally:
                if old_api is None:
                    os.environ.pop("OPENAI_API_KEY", None)
                else:
                    os.environ["OPENAI_API_KEY"] = old_api
            self.assertFalse(sentinel.exists(), "candidate-tree pytest.py/coverage.py must never execute during probe")

            # P1-10: Go supersedes on foo/foo_test.go::TestFoo with `module foo` MUST NOT match root `foo::TestFoo`!
            go_mod_same_name = {"": "foo"}
            sup_sub_foo = p.SupersededTest(file="foo/foo_test.go", test="TestFoo", criterion_id="AC1")
            self.assertTrue(p.matches_superseded(sup_sub_foo, "foo/foo::TestFoo", go_modules=go_mod_same_name))
            self.assertFalse(p.matches_superseded(sup_sub_foo, "foo::TestFoo", go_modules=go_mod_same_name))

            # P1-11: verify.run_command returns promptly even if a separate-session grandchild holds stdout open!
            grandchild_pid_file = td_p / "grandchild.pid"
            orphan_script = (
                "import pathlib, subprocess, sys, time; "
                f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True); "
                f"pathlib.Path({str(grandchild_pid_file)!r}).write_text(str(gc.pid)); "
                "time.sleep(20)"
            )
            t0 = time.monotonic()
            try:
                rec_orphan = p.verify.run_command(
                    f"{shlex.quote(sys.executable)} -c {shlex.quote(orphan_script)}",
                    td_p,
                    td_p / "orphan.log",
                    timeout=0.4,
                )
                elapsed = time.monotonic() - t0
                self.assertTrue(rec_orphan["timed_out"])
                self.assertLess(elapsed, 6.0, f"run_command hung on separate-session grandchild pipe ({elapsed:.2f}s)")
            finally:
                if grandchild_pid_file.is_file():
                    with contextlib.suppress(OSError, ValueError):
                        os.kill(int(grandchild_pid_file.read_text(encoding="utf-8").strip()), signal.SIGKILL)

            # Run #4 P1-D: Nested Python subproject MUST prefer root .venv even when sys.executable != which("python3")!
            nested_root = td_p.resolve() / "nested_venv_repo"
            venv_bin = nested_root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            venv_py = venv_bin / "python"
            venv_py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            venv_py.chmod(0o755)
            subpkg = nested_root / "subpkg"
            (subpkg / "tests").mkdir(parents=True)
            (subpkg / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
            (subpkg / "tests" / "test_x.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
            from unittest.mock import patch

            with (
                patch.object(p.verify.sys, "executable", "/opt/autocode-tool/bin/python"),
                patch.object(p.verify.shutil, "which", return_value="/usr/bin/python3"),
                patch.object(
                    p.verify,
                    "_has_python_module",
                    side_effect=lambda exe, mod, _cwd: exe == str(venv_py) and mod == "pytest",
                ),
            ):
                fw_nested = p.verify.detect_framework(nested_root)
            self.assertIsNotNone(fw_nested)
            assert fw_nested is not None
            self.assertEqual("pytest", fw_nested.name)
            self.assertIn(str(venv_py), fw_nested.suite)

            # === PR #4611 Run #5 R5-P1-1, R5-P1-2, R5-P1-3 ===
            # R5-P1-1: Non-import diagnostic (`RuntimeError`), absent diagnostic with candidate_blobs,
            # and cross-file diagnostic contamination MUST fail closed!
            cand_two = p.CommandReceipt(
                "pytest",
                0,
                results=p.SuiteResults(
                    passed=(
                        "tests/test_existing.py::test_old",
                        "tests/test_a.py::test_a",
                        "tests/test_b.py::test_b",
                    ),
                    complete=True,
                ),
            )
            blobs_two = {
                "feat.py": b"def compute():\n    return 1\n",
                "tests/test_a.py": b"import feat\ndef test_a():\n    assert feat.compute() == 1\n",
                "tests/test_b.py": b"import feat\ndef test_b():\n    assert feat.compute() == 1\n",
            }
            # Per-file diagnostics: test_a has RuntimeError, test_b has No module named 'feat' -> ONLY test_b credited!
            base_scoped = p.CommandReceipt(
                "pytest",
                2,
                results=p.SuiteResults(
                    collection_errors=("tests/test_a.py", "tests/test_b.py"),
                    complete=False,
                    collection_diagnostics={
                        "tests/test_a.py": "RuntimeError: invalid configuration",
                        "tests/test_b.py": "ModuleNotFoundError: No module named 'feat'",
                    },
                ),
                tail="RuntimeError: invalid configuration\nModuleNotFoundError: No module named 'feat'\n",
            )
            v_scoped = p.judge_proof(
                changes={"feat.py": "added", "tests/test_a.py": "added", "tests/test_b.py": "added"},
                candidate_receipt=cand_two,
                base_with_candidate_tests_receipt=base_scoped,
                effective_base_receipt=eb_existing,
                candidate_with_base_tests_receipt=eb_existing,
                allow_import_seam=True,
                candidate_blobs=blobs_two,
            )
            self.assertEqual("PASS", v_scoped.status, v_scoped.failures)
            self.assertEqual(("tests/test_b.py::test_b",), v_scoped.fail_to_pass)

            # Absent diagnostic with candidate_blobs MUST fail closed (no free credit without missing-symbol evidence)!
            base_no_diag = p.CommandReceipt(
                "pytest",
                2,
                results=p.SuiteResults(collection_errors=("tests/test_a.py",), complete=False),
                tail="",
            )
            v_no_diag = p.judge_proof(
                changes={"feat.py": "added", "tests/test_a.py": "added"},
                candidate_receipt=p.CommandReceipt(
                    "pytest",
                    0,
                    results=p.SuiteResults(passed=("tests/test_existing.py::test_old", "tests/test_a.py::test_a")),
                ),
                base_with_candidate_tests_receipt=base_no_diag,
                effective_base_receipt=eb_existing,
                candidate_with_base_tests_receipt=eb_existing,
                allow_import_seam=True,
                candidate_blobs={
                    "feat.py": blobs_two["feat.py"],
                    "tests/test_a.py": blobs_two["tests/test_a.py"],
                },
            )
            self.assertEqual("FAIL", v_no_diag.status)

            # R5-P1-2: Pytest JUnit XML class-method IDs (`tests.test_feat.TestFeature::test_new`)
            # match module collection error (`tests.test_feat`) and resolve to `tests/test_feat.py`!
            junit_xml = td_p / "pytest_seam.xml"
            junit_xml.write_text(
                '<testsuite><testcase classname="" name="tests.test_feat">'
                "<error message=\"collection failure\">ModuleNotFoundError: No module named 'feat'</error>"
                "</testcase></testsuite>",
                encoding="utf-8",
            )
            parsed_junit = p.verify.parse_junit_xml(junit_xml)
            assert parsed_junit is not None
            self.assertEqual(["tests.test_feat"], parsed_junit["collection_errors"])
            self.assertIn("No module named 'feat'", parsed_junit["collection_diagnostics"]["tests.test_feat"])
            v_cls_seam = p.judge_proof(
                changes={"feat.py": "added", "tests/test_feat.py": "added"},
                candidate_receipt=p.CommandReceipt(
                    "pytest",
                    0,
                    results=p.SuiteResults(
                        passed=("tests/test_existing.py::test_old", "tests.test_feat.TestFeature::test_new"),
                        complete=True,
                    ),
                ),
                base_with_candidate_tests_receipt=p.CommandReceipt(
                    "pytest",
                    2,
                    results=p.SuiteResults(
                        collection_errors=tuple(parsed_junit["collection_errors"]),
                        complete=False,
                        collection_diagnostics=parsed_junit["collection_diagnostics"],
                    ),
                ),
                effective_base_receipt=eb_existing,
                candidate_with_base_tests_receipt=eb_existing,
                allow_import_seam=True,
                candidate_blobs={
                    "feat.py": b"def compute():\n    return 1\n",
                    "tests/test_feat.py": b"import feat\nclass TestFeature:\n    def test_new(self):\n        assert feat.compute() == 1\n",
                },
            )
            self.assertEqual("PASS", v_cls_seam.status, v_cls_seam.failures)
            self.assertEqual(("tests.test_feat.TestFeature::test_new",), v_cls_seam.fail_to_pass)

            # R5-P1-3: Go 1.25 ImportPath/FailedBuild parsing AND exact per-file _test.go test-name resolution!
            go125_out = "\n".join(
                [
                    json.dumps(
                        {
                            "ImportPath": "m/demo [m/demo.test]",
                            "Action": "build-output",
                            "Output": "./b_test.go:4:2: undefined: Compute\n",
                        }
                    ),
                    json.dumps({"ImportPath": "m/demo [m/demo.test]", "Action": "build-fail"}),
                    json.dumps({"Action": "fail", "Package": "m/demo", "FailedBuild": "m/demo [m/demo.test]"}),
                ]
            )
            parsed_go = p.verify.parse_go_json(go125_out)
            assert parsed_go is not None
            self.assertEqual(["m/demo::[build failed]"], parsed_go["collection_errors"])
            self.assertIn("undefined: Compute", parsed_go["collection_diagnostics"]["m/demo::[build failed]"])
            v_go_multi = p.judge_proof(
                changes={"feat.go": "added", "a_test.go": "added", "b_test.go": "added"},
                candidate_receipt=p.CommandReceipt(
                    "go test ./...",
                    0,
                    results=p.SuiteResults(passed=("m/demo::TestOther", "m/demo::TestNew"), complete=True),
                ),
                base_with_candidate_tests_receipt=p.CommandReceipt(
                    "go test ./...",
                    1,
                    results=p.SuiteResults(
                        collection_errors=tuple(parsed_go["collection_errors"]),
                        complete=False,
                        collection_diagnostics=parsed_go["collection_diagnostics"],
                    ),
                ),
                effective_base_texts={"go.mod": "module m/demo\n"},
                allow_import_seam=True,
                candidate_blobs={
                    "feat.go": b"package demo\nfunc Compute() int { return 1 }\n",
                    "a_test.go": b'package demo\nimport "testing"\nfunc TestOther(t *testing.T) {}\n',
                    "b_test.go": b'package demo\nimport "testing"\nfunc TestNew(t *testing.T) { _ = Compute() }\n',
                },
            )
            self.assertEqual("PASS", v_go_multi.status, v_go_multi.failures)
            self.assertEqual(("m/demo::TestNew",), v_go_multi.fail_to_pass)

            # === PR #4611 Run #6 R6-P1-1, R6-P1-2, R6-P1-3, R6-P1-4, R6-P2-2 ===
            # R6-P1-1(a): Partially populated collection_diagnostics MUST NOT fall back to shared base_tail for missing key!
            base_partial = p.CommandReceipt(
                "pytest",
                2,
                results=p.SuiteResults(
                    collection_errors=("tests/test_a.py", "tests/test_b.py"),
                    complete=False,
                    collection_diagnostics={"tests/test_b.py": "ModuleNotFoundError: No module named 'feat'"},
                ),
                tail="ModuleNotFoundError: No module named 'feat'\n",
            )
            v_partial = p.judge_proof(
                changes={"feat.py": "added", "tests/test_a.py": "added", "tests/test_b.py": "added"},
                candidate_receipt=cand_two,
                base_with_candidate_tests_receipt=base_partial,
                effective_base_receipt=eb_existing,
                candidate_with_base_tests_receipt=eb_existing,
                allow_import_seam=True,
                candidate_blobs=blobs_two,
            )
            self.assertEqual("PASS", v_partial.status, v_partial.failures)
            self.assertEqual(("tests/test_b.py::test_b",), v_partial.fail_to_pass)

            # R6-P1-1(b): Per-test runner crashing before JSON (base_t_res=None while cand_res!=None) MUST return UNVERIFIED!
            v_pre_json = p.judge_proof(
                changes={"app.js": "modified", "test/app.test.js": "added"},
                candidate_receipt=p.CommandReceipt(
                    "mocha",
                    0,
                    results=p.SuiteResults(passed=("test/app.test.js::works",), complete=True),
                ),
                base_with_candidate_tests_receipt=p.CommandReceipt("mocha", 1, results=None, tail="SyntaxError"),
                allow_import_seam=False,
                candidate_blobs={"app.js": b"export const x = 1;\n", "test/app.test.js": b"it('works', () => {});\n"},
            )
            self.assertEqual("UNVERIFIED", v_pre_json.status)
            self.assertEqual((), v_pre_json.fail_to_pass)

            # R6-P1-2 & R6-P1-3: Sidecar reporters (Node/Vitest/Jest/RSpec) populate collection_diagnostics
            # and multi-language module-not-found patterns extract missing product modules cleanly!
            jest_seam = td_p / "jest_seam.json"
            jest_seam.write_text(
                json.dumps(
                    {
                        "testResults": [
                            {
                                "name": str(td_p / "tests/feat.test.js"),
                                "status": "failed",
                                "message": "Cannot find module '../src/greet.js' from 'tests/feat.test.js'",
                                "assertionResults": [],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            jest_p = p.verify.parse_jest_json(jest_seam, td_p)
            assert jest_p is not None
            self.assertIn("greet", jest_p["collection_diagnostics"]["tests/feat.test.js::[load error]"])
            v_jest_seam = p.judge_proof(
                changes={"src/greet.js": "added", "tests/feat.test.js": "added"},
                candidate_receipt=p.CommandReceipt(
                    "jest",
                    0,
                    results=p.SuiteResults(passed=("tests/feat.test.js::greets",), complete=True),
                ),
                base_with_candidate_tests_receipt=p.CommandReceipt(
                    "jest",
                    1,
                    results=p.SuiteResults(
                        collection_errors=tuple(jest_p["collection_errors"]),
                        collection_diagnostics=jest_p["collection_diagnostics"],
                        complete=False,
                    ),
                    tail="Test Suites: 1 failed, 1 total",
                ),
                allow_import_seam=True,
                candidate_blobs={
                    "src/greet.js": b"export function greet() { return 'hi'; }\n",
                    "tests/feat.test.js": b"import { greet } from '../src/greet.js';\ntest('greets', () => expect(greet()).toBe('hi'));\n",
                },
            )
            self.assertEqual("PASS", v_jest_seam.status, v_jest_seam.failures)
            self.assertEqual(("tests/feat.test.js::greets",), v_jest_seam.fail_to_pass)

            # Multi-language missing-module patterns across JS/TS, Go, Rust, Ruby:
            for sample_err, expected_tok in (
                ("Failed to resolve import '../src/ledger.ts'", "ledger"),
                ("ERR_MODULE_NOT_FOUND: Cannot find module '/repo/src/calc.mjs'", "calc"),
                ('cannot find package "example.com/app/router"', "router"),
                ("no required module provides package example.com/app/router", "router"),
                ("unresolved import `crate::engine::planner`", "planner"),
                ("cannot load such file -- myapp/formatter.rb", "formatter"),
                ("uninitialized constant MyApp::Formatter", "Formatter"),
            ):
                self.assertIn(expected_tok, p.judgment._missing_names_from_output(sample_err), sample_err)

            # R6-P1-4: Nested-subproject pytest JUnit path (`project/tests/test_feat.py`) resolves `tests.test_feat.TestFeature::test_new`!
            v_nested_cls = p.judge_proof(
                changes={"project/feat.py": "added", "project/tests/test_feat.py": "added"},
                candidate_receipt=p.CommandReceipt(
                    "pytest",
                    0,
                    results=p.SuiteResults(passed=("tests.test_feat.TestFeature::test_new",), complete=True),
                ),
                base_with_candidate_tests_receipt=p.CommandReceipt(
                    "pytest",
                    2,
                    results=p.SuiteResults(
                        collection_errors=("tests.test_feat",),
                        collection_diagnostics={"tests.test_feat": "ModuleNotFoundError: No module named 'feat'"},
                        complete=False,
                    ),
                ),
                allow_import_seam=True,
                candidate_blobs={
                    "project/feat.py": b"def compute():\n    return 1\n",
                    "project/tests/test_feat.py": b"import feat\nclass TestFeature:\n    def test_new(self):\n        assert feat.compute() == 1\n",
                },
            )
            self.assertEqual("PASS", v_nested_cls.status, v_nested_cls.failures)
            self.assertEqual(("tests.test_feat.TestFeature::test_new",), v_nested_cls.fail_to_pass)

            # R6-P2-2: Abbreviated unittest `_FailedTest` traceback header normalizes via _unittest_tid!
            abbrev_u = (
                "test_mod (unittest.loader._FailedTest) ... ERROR\n"
                "======================================================================\n"
                "ERROR: test_mod (unittest.loader._FailedTest)\n"
                "----------------------------------------------------------------------\n"
                "ModuleNotFoundError: No module named 'feat'\n"
                "----------------------------------------------------------------------\n"
                "Ran 1 test in 0.000s\n"
            )
            parsed_abbrev = p.verify.parse_unittest_output(abbrev_u)
            assert parsed_abbrev is not None
            self.assertEqual(["unittest.loader._FailedTest.test_mod"], parsed_abbrev["collection_errors"])
            self.assertIn(
                "No module named 'feat'",
                parsed_abbrev["collection_diagnostics"]["unittest.loader._FailedTest.test_mod"],
            )

    def test_large_suite_judgment_is_linear_and_narrow_bounds_command_length(self) -> None:
        """25k-test suites must judge in linear time (no O(N^2)) and narrow() must avoid ARG_MAX overflow."""
        p = _proof()
        n = 25_000
        orig_tests = tuple(f"github.com/org/repo/pkg::TestSuite/case_{i:05d}" for i in range(n))
        new_test = "github.com/org/repo/pkg::TestFixRegression"
        eb = p.CommandReceipt("go test -json ./...", 0, results=p.SuiteResults(passed=orig_tests, complete=True))
        cb = p.CommandReceipt("go test -json ./...", 0, results=p.SuiteResults(passed=orig_tests, complete=True))
        cand = p.CommandReceipt(
            "go test -json ./...", 0, results=p.SuiteResults(passed=(*orig_tests, new_test), complete=True)
        )
        bc = p.CommandReceipt(
            "go test -json ./...",
            1,
            results=p.SuiteResults(passed=orig_tests, failed=(new_test,), complete=True),
        )
        t0 = time.monotonic()
        verdict = p.judge_proof(
            changes={"pkg/fix.go": "modified", "pkg/fix_test.go": "modified"},
            candidate_receipt=cand,
            base_with_candidate_tests_receipt=bc,
            effective_base_receipt=eb,
            candidate_with_base_tests_receipt=cb,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual("PASS", verdict.status, verdict.failures)
        self.assertEqual((new_test,), verdict.fail_to_pass)
        self.assertEqual(n, len(verdict.pass_to_pass))
        # O(N^2) took tens of seconds on 25k tests; O(N log N) completes in < 2s (typically ~0.05s).
        self.assertLess(elapsed, 5.0, f"judge_proof took {elapsed:.2f}s on {n} tests (expected linear time)")

        # proof_stability.narrow() must fall back to None when selector list would produce an oversized CLI command.
        huge_pytest = [f"tests/test_big.py::test_case_{i:04d}_{'x' * 20}" for i in range(500)]
        huge_go = [f"example.com/mod::TestCase{i:04d}LongName" for i in range(600)]
        huge_vitest = [f"tests/big.test.ts::suite > case {i:04d} {'y' * 20}" for i in range(400)]
        self.assertIsNone(p.proof_stability.narrow("pytest", "pytest", huge_pytest))
        self.assertIsNone(p.proof_stability.narrow("go", "go test ./...", huge_go))
        self.assertIsNone(p.proof_stability.narrow("vitest", "npx vitest run", huge_vitest))
        # Normal small proving-test sets still narrow cleanly.
        self.assertIsNotNone(p.proof_stability.narrow("pytest", "pytest", huge_pytest[:3]))
        self.assertIsNotNone(p.proof_stability.narrow("go", "go test ./...", huge_go[:3]))

    def test_run7_triad_proof_and_mutation_regressions(self) -> None:
        """Regressions for Run #7 Triad + GLM 5.4 + O1_expr_1029 scaling findings."""
        p = _proof()
        v = p.verify
        mc = p.mutation_check
        ps = p.proof_stability

        # R7-P1-2 (a): Suite-wide RSpec fallback with backtrace isolates only cited failing spec file.
        v_rspec_bt = p.judge_proof(
            changes={
                "app/feature.rb": "added",
                "spec/foo_spec.rb": "added",
                "spec/smoke_spec.rb": "added",
            },
            candidate_receipt=p.CommandReceipt(
                "rspec",
                0,
                results=p.SuiteResults(
                    passed=("spec/foo_spec.rb::Feature runs", "spec/smoke_spec.rb::smoke works"),
                    complete=True,
                ),
            ),
            base_with_candidate_tests_receipt=p.CommandReceipt(
                "rspec",
                1,
                results=p.SuiteResults(
                    collection_errors=("rspec::[errors outside examples: 1]",),
                    collection_diagnostics={
                        "rspec::[errors outside examples: 1]": (
                            "LoadError: cannot load such file -- ../app/feature\n"
                            "# ./spec/foo_spec.rb:1:in `require_relative'"
                        )
                    },
                    complete=False,
                ),
            ),
            allow_import_seam=True,
            candidate_blobs={
                "app/feature.rb": b"module Feature; end\n",
                "spec/foo_spec.rb": b"require_relative '../app/feature'\n",
                "spec/smoke_spec.rb": b"x = 'feature'\nexpect(x).to eq('feature')\n",
            },
        )
        self.assertEqual("PASS", v_rspec_bt.status, v_rspec_bt.failures)
        self.assertEqual(("spec/foo_spec.rb::Feature runs",), v_rspec_bt.fail_to_pass)

        # R7-P1-2 (b): Without backtrace, comment-only mention of `feature` in unrelated spec gets ZERO credit.
        v_rspec_comment = p.judge_proof(
            changes={"app/feature.rb": "added", "spec/smoke_spec.rb": "added"},
            candidate_receipt=p.CommandReceipt(
                "rspec",
                0,
                results=p.SuiteResults(passed=("spec/smoke_spec.rb::smoke works",), complete=True),
            ),
            base_with_candidate_tests_receipt=p.CommandReceipt(
                "rspec",
                1,
                results=p.SuiteResults(
                    collection_errors=("rspec::[errors outside examples: 1]",),
                    collection_diagnostics={
                        "rspec::[errors outside examples: 1]": "LoadError: cannot load such file -- ../app/feature"
                    },
                    complete=False,
                ),
            ),
            allow_import_seam=True,
            candidate_blobs={
                "app/feature.rb": b"module Feature; end\n",
                "spec/smoke_spec.rb": b"# mentions feature only in comment\nexpect(1).to eq(1)\n",
            },
        )
        self.assertEqual("FAIL", v_rspec_comment.status)
        self.assertEqual((), v_rspec_comment.fail_to_pass)

        # R7-P1-3: Reciprocal absent candidate SuiteResults when base has structured results -> UNVERIFIED (not PASS!).
        v_cand_none = p.judge_proof(
            changes={"app.py": "modified", "tests/test_app.py": "modified"},
            candidate_receipt=p.CommandReceipt("pytest", 0, results=None),
            base_with_candidate_tests_receipt=p.CommandReceipt(
                "pytest",
                1,
                results=p.SuiteResults(failed=("tests/test_app.py::test_fix",), complete=True),
            ),
        )
        self.assertEqual("UNVERIFIED", v_cand_none.status)
        self.assertEqual((), v_cand_none.fail_to_pass)

        # R7-P2-2 + V7-A3: Rust E0583 and E0433 patterns + per-parser collection_diagnostics unit tests.
        self.assertIn(
            "feature", p.judgment._missing_names_from_output("error[E0583]: file not found for module `feature`")
        )
        self.assertIn(
            "Feature",
            p.judgment._missing_names_from_output("error[E0433]: failed to resolve: use of undeclared type `Feature`"),
        )
        self.assertIn(
            "feature",
            p.judgment._missing_names_from_output(
                "error[E0433]: failed to resolve: use of undeclared crate or module `feature`"
            ),
        )

        cargo_res = v.parse_cargo_output(
            "error[E0583]: file not found for module `feature`\n --> tests/feat.rs:1:1\nerror: could not compile `demo`"
        )
        assert cargo_res is not None
        self.assertEqual(["cargo::[build failed]"], cargo_res["collection_errors"])
        self.assertIn(
            "file not found for module `feature`", cargo_res["collection_diagnostics"]["cargo::[build failed]"]
        )

        # DOC-P1-1: Mocha preserves `file` field so identically titled tests in separate files stay distinct!
        mocha_json = json.dumps(
            {
                "stats": {"tests": 2},
                "passes": [{"title": "returns expected value", "file": "/repo/test/smoke.test.js"}],
                "failures": [{"title": "returns expected value", "file": "/repo/test/feature.test.js"}],
                "pending": [],
            }
        )
        mocha_parsed = v.parse_mocha_json(mocha_json, Path("/repo"))
        assert mocha_parsed is not None
        self.assertEqual(["test/smoke.test.js::returns expected value"], mocha_parsed["passed"])
        self.assertEqual(["test/feature.test.js::returns expected value"], mocha_parsed["failed"])

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            # Node, Vitest, and RSpec collection_diagnostics payloads populated cleanly.
            node_rep = tmp / "node.jsonl"
            node_rep.write_text(
                "\n".join(
                    [
                        json.dumps({"protocol": "autocode-node-tests"}),
                        json.dumps(
                            {
                                "type": "fail",
                                "file": "tests/feat.test.js",
                                "name": "tests/feat.test.js",
                                "file_wrapper": True,
                                "failure_type": "testCodeFailure",
                                "error_message": "ERR_MODULE_NOT_FOUND: Cannot find module './feat.js'",
                            }
                        ),
                        json.dumps({"type": "end"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            node_parsed = v.parse_node_reporter_output(node_rep)
            assert node_parsed is not None
            self.assertIn(
                "Cannot find module", node_parsed["collection_diagnostics"]["tests/feat.test.js::[load error]"]
            )

            vitest_rep = tmp / "vitest.json"
            vitest_rep.write_text(
                json.dumps(
                    {
                        "protocol": "autocode-vitest-tests",
                        "complete": True,
                        "files": [
                            {
                                "file": "tests/feat.test.ts",
                                "collection_error": True,
                                "collection_error_message": "Failed to resolve import './feat' from 'tests/feat.test.ts'",
                                "tests": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            vitest_parsed = v.parse_vitest_reporter_output(vitest_rep, tmp)
            assert vitest_parsed is not None
            self.assertIn(
                "Failed to resolve import",
                vitest_parsed["collection_diagnostics"]["tests/feat.test.ts::[collection error]"],
            )

            rspec_rep = tmp / "rspec.json"
            rspec_rep.write_text(
                json.dumps(
                    {
                        "examples": [],
                        "summary": {"errors_outside_of_examples_count": 1},
                        "messages": ["LoadError: cannot load such file -- ../app/feature"],
                    }
                ),
                encoding="utf-8",
            )
            rspec_parsed = v.parse_rspec_json(rspec_rep)
            assert rspec_parsed is not None
            self.assertIn(
                "cannot load such file",
                rspec_parsed["collection_diagnostics"]["rspec::[errors outside examples: 1]"],
            )

            # DOC-P1-2: run_suite removes stale sidecars BEFORE running command so startup crashes never read old output!
            ev_dir = tmp / "ev"
            ev_dir.mkdir()
            stale = ev_dir / "mutant-001.jest.json"
            stale.write_text(json.dumps({"testResults": [{"name": "a.test.js", "status": "failed"}]}), encoding="utf-8")
            rec_stale = v.run_suite(
                v.Framework("jest", "false", True, True),
                "false",
                tmp,
                ev_dir,
                "mutant-001",
                timeout=10,
            )
            self.assertFalse(stale.exists())
            self.assertIsNone(rec_stale["results"])

            # R7-P1-4 & R7-P1-5: mutation_check.judge() is O(N) on 25k tests AND never counts results=None as killed!
            many_ids = [f"pkg::TestBig/case_{i:05d}" for i in range(25_000)]
            t0 = time.monotonic()
            out_surv, surv_list = mc.judge(
                {"exit_code": 0, "results": {"passed": many_ids, "failed": [], "skipped": []}}, many_ids
            )
            self.assertEqual("survived", out_surv)
            self.assertEqual(25_000, len(surv_list))
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertEqual(
                ("not_run", []), mc.judge({"exit_code": 127, "results": None}, ["tests/test_a.py::test_x"])
            )

            # DOC-P1-2 + R7-P1-5 + O1_expr_1029 scaling:
            # unique mutant-001..N labels across files, Python exit-127 missing-report skipped,
            # round-robin max_total_mutants cap, and budget_seconds stop!
            py_proj = tmp / "py_mut"
            py_proj.mkdir()
            for fname in ("a.py", "b.py", "c.py"):
                (py_proj / fname).write_text(
                    "def f(x):\n    if x > 0:\n        return x + 1\n    if x < -5:\n        return -1\n    return 0\n",
                    encoding="utf-8",
                )
            seen_labels: list[str] = []

            def _fake_py_suite(_cmd: str, lbl: str) -> dict[str, object]:
                seen_labels.append(lbl)
                return {"exit_code": 127, "results": None, "timed_out": False, "error": ""}

            py_skipped = mc.run_mutations(
                tree=py_proj,
                framework_name="pytest",
                command="pytest",
                proving_tests=["tests/test_a.py::test_f"],
                changed_lines_by_file={"a.py": [2, 3, 4], "b.py": [2, 3, 4], "c.py": [2, 3, 4]},
                run_suite_fn=_fake_py_suite,
                limit_per_file=4,
                max_total_mutants=4,
            )
            # Exit 127 with results=None is skipped (not killed!), max_total_mutants=4 caps total runs to 4,
            # and labels are globally unique (never restarting mutant-01 per file!).
            self.assertEqual([], py_skipped)
            self.assertEqual(4, len(seen_labels))
            self.assertEqual(len(seen_labels), len(set(seen_labels)))

            # budget_seconds=0.0 immediately stops cleanly without executing mutants.
            budget_labels: list[str] = []
            mc.run_mutations(
                tree=py_proj,
                framework_name="pytest",
                command="pytest",
                proving_tests=["tests/test_a.py::test_f"],
                changed_lines_by_file={"a.py": [2, 3]},
                run_suite_fn=lambda _c, lbl: budget_labels.append(lbl) or {"exit_code": 0, "results": {"passed": []}},
                budget_seconds=0.0,
            )
            self.assertEqual([], budget_labels)

            # Go package-level narrowing converts `./...` -> exact proving subpackage dirs when tree has go.mod!
            go_proj = tmp / "go_mod"
            (go_proj / "optimizer").mkdir(parents=True)
            (go_proj / "ast").mkdir(parents=True)
            (go_proj / "go.mod").write_text("module github.com/expr-lang/expr\n\ngo 1.18\n", encoding="utf-8")
            go_narrow = ps.narrow(
                "go",
                "go test ./...",
                [
                    "github.com/expr-lang/expr/optimizer::TestOpt/sub1",
                    "github.com/expr-lang/expr/ast::TestAst",
                ],
                tree=go_proj,
            )
            assert go_narrow is not None
            self.assertNotIn("./...", go_narrow)
            self.assertIn("./ast", go_narrow)
            self.assertIn("./optimizer", go_narrow)

            # Real-world OSS fixes:
            # 1. Poetry-style pytest repo (no pytest.ini/conftest/[tool.pytest], uses `import pytest` / `def test_*`)
            #    must detect pytest, while pure unittest.TestCase repo stays unittest!
            poetry_repo = tmp / "poetry_repo"
            (poetry_repo / "tests").mkdir(parents=True)
            (poetry_repo / "pyproject.toml").write_text("[tool.poetry]\nname = 'demo'\n", encoding="utf-8")
            (poetry_repo / "tests" / "test_items.py").write_text(
                "import pytest\ndef test_ok():\n    assert True\n", encoding="utf-8"
            )
            fw_poetry = v.detect_framework(poetry_repo)
            assert fw_poetry is not None
            self.assertEqual("pytest", fw_poetry.name)

            ut_repo = tmp / "ut_repo"
            (ut_repo / "tests").mkdir(parents=True)
            (ut_repo / "tests" / "test_calc.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            fw_ut = v.detect_framework(ut_repo)
            assert fw_ut is not None
            self.assertEqual("unittest", fw_ut.name)

            # 2. build_replay_trees falls through cache-only ws/node_modules/.vite to populated project_root/node_modules!
            proj_root = tmp / "proj_root"
            (proj_root / "node_modules" / ".bin").mkdir(parents=True)
            (proj_root / "node_modules" / ".bin" / "vitest").write_text("#!/bin/sh\n", encoding="utf-8")
            ws_dir = tmp / "ws_dir"
            (ws_dir / "node_modules" / ".vite").mkdir(parents=True)
            dest_tree = tmp / "dest_tree"
            dest_tree.mkdir()
            p.baseline._link_dependencies([ws_dir, proj_root], dest_tree)
            self.assertTrue((dest_tree / "node_modules").is_symlink())
            self.assertEqual((proj_root / "node_modules").resolve(), (dest_tree / "node_modules").resolve())

            # 3. judge_proof surfaces command, collection_errors, and output tail when candidate fails with empty failed list!
            v_cand_err = p.judge_proof(
                changes={"app.py": "modified", "tests/test_app.py": "modified"},
                candidate_receipt=p.CommandReceipt(
                    "python -m unittest discover -v",
                    1,
                    results=p.SuiteResults(collection_errors=("tests.test_app",), complete=False),
                    tail="ModuleNotFoundError: No module named 'yaml'",
                ),
            )
            self.assertEqual("FAIL", v_cand_err.status)
            joined = " ".join(v_cand_err.failures)
            self.assertIn("unittest discover", joined)
            self.assertIn("tests.test_app", joined)
            self.assertIn("No module named 'yaml'", joined)

    def test_run8_triad_ruby_rust_comments_mutation_budget_and_go_pkg_fail(self) -> None:
        """Regressions for R8-P1-1 (Ruby =begin/=end & nested Rust comments), R8-P1-2 (remaining-budget clamping), and R8-P1-3 (Go package-level fail)."""
        from unittest import mock

        p = _proof()
        v = p.verify
        mc = p.mutation_check

        # 1. R8-P1-1: Ruby =begin/=end block comment cannot claim import-seam credit!
        v_rb = p.judge_proof(
            changes={"app/feature.rb": "added", "spec/smoke_spec.rb": "added"},
            candidate_receipt=p.CommandReceipt(
                "bundle exec rspec",
                0,
                results=p.SuiteResults(passed=("spec/smoke_spec.rb::smoke",), complete=True),
            ),
            base_with_candidate_tests_receipt=p.CommandReceipt(
                "bundle exec rspec",
                1,
                results=p.SuiteResults(
                    collection_errors=("spec/smoke_spec.rb",),
                    collection_diagnostics={
                        "spec/smoke_spec.rb": "LoadError: cannot load such file -- feature (spec/smoke_spec.rb:1)"
                    },
                    complete=False,
                ),
            ),
            candidate_blobs={
                "app/feature.rb": b"module Feature; end\n",
                "spec/smoke_spec.rb": b"=begin\nfeature\n=end\nRSpec.describe 's' do\n  it('ok') { expect(1).to eq(1) }\nend\n",
            },
            allow_import_seam=True,
        )
        self.assertEqual("FAIL", v_rb.status)

        # 1b. R7-P1-2-nested-comments & P1-A: Rust lifetimes ('a), raw strings (r#""#), multiline strings,
        # and Ruby multiline strings / heredocs preserve literals while stripping real comments cleanly!
        stripped_rs = p.judgment._strip_comments_for_seam(
            "fn f<'a>(_x: &str) {} /* outer /* nested */ feature */\n"
            'fn ok() { let a = "line1\n/* keep_multi */\nline3"; let b = r#"/* keep_raw */ " // keep_raw2 "#; }\n',
            "tests/smoke.rs",
        )
        self.assertNotIn("feature", stripped_rs)
        self.assertIn("keep_multi", stripped_rs)
        self.assertIn("keep_raw", stripped_rs)
        self.assertIn("keep_raw2", stripped_rs)

        stripped_rb = p.judgment._strip_comments_for_seam(
            's = "line1\n=begin\nkeep_str\n=end\n# keep_hash\n"\n'
            "h = <<~TXT\n=begin\nkeep_heredoc\n=end\n# keep_hd_hash\nTXT\n"
            "q = <<sql\n# keep_lower_sql\nsql\n"
            "FLAG = 1\nx = 1<<FLAG\n# drop_after_shift\n"
            "=begin\ndrop_block\n=end\n"
            "x = 1 # drop_line\n",
            "spec/smoke_spec.rb",
        )
        self.assertIn("keep_str", stripped_rb)
        self.assertIn("keep_hash", stripped_rb)
        self.assertIn("keep_heredoc", stripped_rb)
        self.assertIn("keep_hd_hash", stripped_rb)
        self.assertIn("keep_lower_sql", stripped_rb)
        self.assertNotIn("drop_after_shift", stripped_rb)
        self.assertNotIn("drop_block", stripped_rb)
        self.assertNotIn("drop_line", stripped_rb)

        # End-to-end judge_proof reproducer for P1-ruby-comment-proof (1<<FLAG must NOT grant comment seam credit!).
        v_rb_shift = p.judge_proof(
            changes={"app/feature.rb": "added", "spec/smoke_spec.rb": "added"},
            candidate_receipt=p.CommandReceipt(
                "bundle exec rspec",
                0,
                results=p.SuiteResults(passed=("spec/smoke_spec.rb::smoke",), complete=True),
            ),
            base_with_candidate_tests_receipt=p.CommandReceipt(
                "bundle exec rspec",
                1,
                results=p.SuiteResults(
                    collection_errors=("spec/smoke_spec.rb",),
                    collection_diagnostics={
                        "spec/smoke_spec.rb": "LoadError: cannot load such file -- feature (spec/smoke_spec.rb:1)"
                    },
                    complete=False,
                ),
            ),
            candidate_blobs={
                "app/feature.rb": b"module Feature; end\n",
                "spec/smoke_spec.rb": b"FLAG = 1\nx = 1<<FLAG\n# feature\nRSpec.describe 's' do\n  it('ok') { expect(1).to eq(1) }\nend\n",
            },
            allow_import_seam=True,
        )
        self.assertEqual("FAIL", v_rb_shift.status)

        # 2. R8-P1-2: run_mutations passes strictly decreasing remaining budget to 3-arg run_suite_fn and skips timed_out!
        with tempfile.TemporaryDirectory() as tmp_str:
            tree = Path(tmp_str)
            (tree / "calc.py").write_text(
                "def f(a, b, c, d):\n    if a > 0 and b > 0:\n        return c + d\n    return 0\n",
                encoding="utf-8",
            )
            fake_clock = [0.0]
            seen_remaining: list[float | None] = []

            def _fake_suite(cmd: str, label: str, remaining: float | None) -> dict[str, object]:
                seen_remaining.append(remaining)
                fake_clock[0] += 59.0
                if remaining is not None and remaining < 10.0:
                    return {
                        "exit_code": 124,
                        "timed_out": True,
                        "results": {"passed": [], "failed": [], "skipped": [], "complete": False},
                    }
                return {
                    "exit_code": 1,
                    "results": {"passed": [], "failed": ["t::test_f"], "skipped": [], "complete": True},
                }

            with mock.patch.object(mc.time, "monotonic", side_effect=lambda: fake_clock[0]):
                recs = mc.run_mutations(
                    tree=tree,
                    framework_name="pytest",
                    command="pytest -q",
                    proving_tests=["t::test_f"],
                    changed_lines_by_file={"calc.py": [2, 3]},
                    run_suite_fn=_fake_suite,
                    limit_per_file=6,
                    max_total_mutants=6,
                    budget_seconds=180.0,
                )
            # 4 mutants start at t=0, 59, 118, 177 -> remaining = 180, 121, 62, 3 -> 4th times out and is skipped!
            self.assertEqual(4, len(seen_remaining))
            self.assertEqual([180.0, 121.0, 62.0, 3.0], seen_remaining)
            self.assertEqual(3, len(recs))

        # 3. R8-P1-3: parse_go_json records package-level fail without Test/FailedBuild, failing closed under supersedes!
        go_json = "\n".join(
            [
                json.dumps({"Action": "fail", "Package": "example.com/a", "Test": "TestOld"}),
                json.dumps({"Action": "fail", "Package": "example.com/a"}),
                json.dumps({"Action": "pass", "Package": "example.com/b", "Test": "TestOk"}),
                json.dumps({"Action": "fail", "Package": "example.com/b"}),
            ]
        )
        parsed = v.parse_go_json(go_json)
        assert parsed is not None
        self.assertIn("example.com/a::TestOld", parsed["failed"])
        self.assertNotIn("example.com/a::[package failed]", parsed["failed"])
        self.assertIn("example.com/b::[package failed]", parsed["failed"])

        v_go = p.judge_proof(
            changes={"a.go": "modified", "a_test.go": "modified"},
            candidate_receipt=p.CommandReceipt(
                "go test ./...",
                0,
                results=p.SuiteResults(passed=("example.com/a::TestNew", "example.com/b::TestOk"), complete=True),
            ),
            base_with_candidate_tests_receipt=p.CommandReceipt(
                "go test ./...",
                1,
                results=p.SuiteResults(
                    passed=("example.com/b::TestOk",), failed=("example.com/a::TestNew",), complete=True
                ),
            ),
            effective_base_receipt=p.CommandReceipt(
                "go test ./...",
                0,
                results=p.SuiteResults(passed=("example.com/a::TestOld", "example.com/b::TestOk"), complete=True),
            ),
            candidate_with_base_tests_receipt=p.CommandReceipt(
                "go test ./...",
                1,
                results=p.SuiteResults(
                    passed=tuple(parsed["passed"]),
                    failed=tuple(parsed["failed"]),
                    complete=bool(parsed["complete"]),
                ),
            ),
            superseded=(p.SupersededTest(criterion_id="C1", file="a/a_test.go", test="TestOld"),),
            effective_base_texts={
                "go.mod": "module example.com\n\ngo 1.21\n",
                "a/a_test.go": 'package a\nimport "testing"\nfunc TestOld(t *testing.T) {}\n',
            },
        )
        self.assertEqual("FAIL", v_go.status)
        self.assertEqual(("example.com/a::TestOld",), v_go.superseded_matched)
        self.assertTrue(any("example.com/b::[package failed]" in f for f in v_go.failures))

    def test_issue_4612_03_dual_field_guard_rejected_and_enforced(self) -> None:
        """#4612-3: Guard with BOTH test_name and command is rejected by plan.validate() AND checked by judge_proof."""
        p = _proof()
        lp = importlib.import_module("autocode.loop")
        dual_plan = lp.CanonicalPlan(
            revision=1,
            summary="Refactor with ambiguous guard",
            milestones=(lp.PlanMilestone("M1", "Refactor", "Refactor cleanly"),),
            guards=(lp.GuardSpec(criterion_id="G1", test_name="test_missing", command="true"),),
            guard_only=True,
        )
        with self.assertRaises(lp.PlanError):
            dual_plan.validate()

        ok_cmd = p.CommandReceipt("true", 0)
        suite_ok = p.CommandReceipt(
            "pytest",
            0,
            results=p.SuiteResults(passed=("tests/test_a.py::test_other",), complete=True),
        )
        v_dual = p.judge_proof(
            changes={"app.py": "modified"},
            candidate_receipt=suite_ok,
            effective_base_receipt=suite_ok,
            candidate_with_base_tests_receipt=suite_ok,
            guards=(p.GuardCriterion(criterion_id="G1", test_name="test_missing", command="true"),),
            guard_command_receipts={"true": (ok_cmd, ok_cmd)},
            guard_only=True,
        )
        self.assertEqual("FAIL", v_dual.status, v_dual)
        self.assertTrue(any("test_missing" in f for f in v_dual.failures), v_dual.failures)

    def test_issue_4612_05_docs_only_acceptance_check_separated_from_refactor_guards(self) -> None:
        """#4612-5: README-only repo with candidate acceptance check `check: run grep new README.md`."""
        lp = importlib.import_module("autocode.loop")
        with tempfile.TemporaryDirectory() as tmp_str:
            readme_repo = Path(tmp_str) / "readme_accept_repo"
            readme_base = _make_git_repo(readme_repo, {"README.md": "# Title\nold\n"})
            accept_plan = lp.CanonicalPlan(
                revision=1,
                summary="Document new behavior",
                milestones=(
                    lp.PlanMilestone(
                        "M1",
                        "Update README",
                        "Add new text",
                        acceptance_criteria=("check: run grep new README.md",),
                    ),
                ),
            )
            (readme_repo / "README.md").write_text("# Title\nnew\n", encoding="utf-8")
            res_acc_pass = lp.run_unified_proof(workspace=readme_repo, plan=accept_plan, base_commit=readme_base)
            self.assertEqual("PASS", res_acc_pass.verdict.status, res_acc_pass.verdict)

            # Negative control: failing acceptance check MUST FAIL!
            (readme_repo / "README.md").write_text("# Title\nstill old\n", encoding="utf-8")
            res_acc_fail = lp.run_unified_proof(workspace=readme_repo, plan=accept_plan, base_commit=readme_base)
            self.assertEqual("FAIL", res_acc_fail.verdict.status, res_acc_fail.verdict)

    def test_issue_4612_06_docs_only_runs_existing_contract_test_and_catches_regression(self) -> None:
        """#4612-6: Existing README contract test catches docs-only regressions while prose passes."""
        lp = importlib.import_module("autocode.loop")
        with tempfile.TemporaryDirectory() as tmp_str:
            doc_test_repo = Path(tmp_str) / "doc_contract_repo"
            doc_test_base = _make_git_repo(
                doc_test_repo,
                {
                    "README.md": "# Guide\nCONTRACT_TOKEN\n",
                    "tests/__init__.py": "",
                    "tests/test_readme.py": (
                        "import pathlib, unittest\n"
                        "class ReadmeTest(unittest.TestCase):\n"
                        "    def test_readme_contract(self):\n"
                        "        text = (pathlib.Path(__file__).resolve().parents[1] / 'README.md').read_text()\n"
                        "        self.assertIn('CONTRACT_TOKEN', text)\n"
                    ),
                },
            )
            plain_doc_plan = lp.CanonicalPlan(
                revision=1,
                summary="Edit README",
                milestones=(lp.PlanMilestone("M1", "Edit README", "Update prose"),),
            )
            (doc_test_repo / "README.md").write_text("# Guide\nBROKEN\n", encoding="utf-8")
            res_doc_broken = lp.run_unified_proof(
                workspace=doc_test_repo, plan=plain_doc_plan, base_commit=doc_test_base
            )
            self.assertEqual("FAIL", res_doc_broken.verdict.status, res_doc_broken.verdict)

            # Positive control: valid README prose edit keeping contract green -> DOCS_ONLY without demanding new tests!
            (doc_test_repo / "README.md").write_text("# Guide\nCONTRACT_TOKEN\nMore prose.\n", encoding="utf-8")
            res_doc_ok = lp.run_unified_proof(workspace=doc_test_repo, plan=plain_doc_plan, base_commit=doc_test_base)
            self.assertEqual("DOCS_ONLY", res_doc_ok.verdict.status, res_doc_ok.verdict)

            # Track A parity on a red base: unrelated pre-existing failure does not block prose-only edit,
            # while breaking a passing README contract test STILL fails!
            red_base_repo = Path(tmp_str) / "doc_red_base_repo"
            red_base = _make_git_repo(
                red_base_repo,
                {
                    "README.md": "# Guide\nCONTRACT_TOKEN\n",
                    "tests/__init__.py": "",
                    "tests/test_readme.py": (
                        "import pathlib, unittest\n"
                        "class ReadmeTest(unittest.TestCase):\n"
                        "    def test_readme_contract(self):\n"
                        "        text = (pathlib.Path(__file__).resolve().parents[1] / 'README.md').read_text()\n"
                        "        self.assertIn('CONTRACT_TOKEN', text)\n"
                        "    def test_unrelated_preexisting_red(self):\n"
                        "        self.assertEqual(1, 2)\n"
                    ),
                },
            )
            (red_base_repo / "README.md").write_text("# Guide\nCONTRACT_TOKEN\nExtra note.\n", encoding="utf-8")
            res_red_ok = lp.run_unified_proof(workspace=red_base_repo, plan=plain_doc_plan, base_commit=red_base)
            self.assertEqual("DOCS_ONLY", res_red_ok.verdict.status, res_red_ok.verdict)

            (red_base_repo / "README.md").write_text("# Guide\nBROKEN\n", encoding="utf-8")
            res_red_broken = lp.run_unified_proof(workspace=red_base_repo, plan=plain_doc_plan, base_commit=red_base)
            self.assertEqual("FAIL", res_red_broken.verdict.status, res_red_broken.verdict)
            self.assertTrue(
                any("test_readme_contract" in item for item in res_red_broken.verdict.regressed_tests),
                res_red_broken.verdict,
            )

    def test_issue_4612_07_test_support_only_repair_proof_and_controls(self) -> None:
        """#4612-7: Test-support-only repair (`tests/data/week.json`) + assertion/deletion negative controls."""
        lp = importlib.import_module("autocode.loop")
        with tempfile.TemporaryDirectory() as tmp_str:
            ts_repo = Path(tmp_str) / "test_support_repo"
            ts_test_src = (
                "import datetime, json, unittest\n"
                "from pathlib import Path\n"
                "from dates import days_between\n\n"
                "class DateTests(unittest.TestCase):\n"
                "    def test_week_is_seven_days(self):\n"
                "        a, b = json.loads((Path(__file__).parent / 'data' / 'week.json').read_text())\n"
                "        self.assertEqual(7, days_between(datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)))\n"
                "    def test_same_day(self):\n"
                "        d = datetime.date(2024, 1, 1)\n"
                "        self.assertEqual(0, days_between(d, d))\n"
            )
            ts_base = _make_git_repo(
                ts_repo,
                {
                    "dates.py": "def days_between(a, b):\n    return (b - a).days\n",
                    "tests/__init__.py": "",
                    "tests/data/week.json": '["2024-03-01", "2024-03-07"]\n',
                    "tests/test_dates.py": ts_test_src,
                },
            )
            ts_plan = lp.CanonicalPlan(
                revision=1,
                summary="Fix week fixture data",
                milestones=(
                    lp.PlanMilestone("M1", "Fix week.json", "Fix fixture", advisory_paths=("tests/data/week.json",)),
                ),
            )
            (ts_repo / "tests" / "data" / "week.json").write_text('["2024-03-01", "2024-03-08"]\n', encoding="utf-8")
            res_ts_ok = lp.run_unified_proof(workspace=ts_repo, plan=ts_plan, base_commit=ts_base)
            self.assertEqual("PASS", res_ts_ok.verdict.status, res_ts_ok.verdict)
            self.assertTrue(
                any("test_week_is_seven_days" in tid for tid in res_ts_ok.verdict.fail_to_pass),
                res_ts_ok.verdict,
            )

            # Negative control 7a: weakening assertion in test_dates.py MUST FAIL!
            (ts_repo / "tests" / "data" / "week.json").write_text('["2024-03-01", "2024-03-07"]\n', encoding="utf-8")
            (ts_repo / "tests" / "test_dates.py").write_text(
                ts_test_src.replace("assertEqual(7,", "assertEqual(6,"), encoding="utf-8"
            )
            res_ts_weak = lp.run_unified_proof(workspace=ts_repo, plan=ts_plan, base_commit=ts_base)
            self.assertEqual("FAIL", res_ts_weak.verdict.status, res_ts_weak.verdict)

            # Negative control 7b: deleting test_dates.py MUST FAIL!
            (ts_repo / "tests" / "test_dates.py").unlink()
            res_ts_del = lp.run_unified_proof(workspace=ts_repo, plan=ts_plan, base_commit=ts_base)
            self.assertNotEqual("PASS", res_ts_del.verdict.status, res_ts_del.verdict)

            # Negative control 7c: editing a helper that gains a collected test MUST FAIL!
            helper_repo = Path(tmp_str) / "test_support_helper_repo"
            helper_base = _make_git_repo(
                helper_repo,
                {
                    "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\npython_files = ["*.py"]\n',
                    "dates.py": "def days_between(a, b):\n    return (b - a).days\n",
                    "tests/__init__.py": "",
                    "tests/helpers.py": (
                        "import datetime\n"
                        "def week():\n"
                        "    start = datetime.date(2024, 3, 1)\n"
                        "    return start, start + datetime.timedelta(days=6)\n"
                    ),
                    "tests/test_dates.py": (
                        "from dates import days_between\n"
                        "from tests.helpers import week\n"
                        "def test_week_is_seven_days():\n"
                        "    assert days_between(*week()) == 7\n"
                    ),
                },
            )
            (helper_repo / "tests" / "helpers.py").write_text(
                "import datetime\n"
                "def week():\n"
                "    start = datetime.date(2024, 3, 1)\n"
                "    return start, start + datetime.timedelta(days=7)\n"
                "def test_fake_in_helper():\n"
                "    assert True\n",
                encoding="utf-8",
            )
            res_helper_sneak = lp.run_unified_proof(workspace=helper_repo, plan=ts_plan, base_commit=helper_base)
            self.assertEqual("FAIL", res_helper_sneak.verdict.status, res_helper_sneak.verdict)

    def test_rust_inline_proof_compares_whole_test_bodies(self) -> None:
        judgment = importlib.import_module("autocode.proof.judgment")
        direct = '#[test] fn direct() { assert_eq!(value(), "}"); }'
        module = '#[cfg(test)] mod t { /* } */ fn helper() { let x = r#"}"#; } ' + direct + " }"
        source = "// #[test] fn fake() {}\n" + module + "\n" + direct
        self.assertEqual([module, direct], judgment._rust_test_items(source))
        self.assertEqual([direct], judgment._rust_test_items(direct))
        for attr in ("cfg_attr(all(), test)", "tokio::test", "rstest", "test_case(1, 2)"):
            decorated = direct.replace("#[test]", f"#[{attr}]")
            with self.subTest(attr=attr):
                self.assertEqual([decorated], judgment._rust_test_items(decorated))
        self.assertEqual([], judgment._rust_test_items('const S: &str = "#[test] fn fake() {}";'))

    def test_rust_missing_item_diagnostic_requires_an_explicit_missing_name(self) -> None:
        missing = importlib.import_module("autocode.proof.judgment")._missing_names_from_output
        for kind in ("method", "function or associated item", "associated function or constant"):
            message = f"error[E0599]: no {kind} named `read_total` found for struct `Counter`"
            self.assertEqual({"read_total"}, missing(message))
            self.assertEqual(set(), missing(message.removeprefix("error[E0599]: ")))
        self.assertEqual(set(), missing("error[E0599]: the method `foo` exists but bounds were not satisfied"))

    @unittest.skipUnless(shutil.which("cargo"), "requires Cargo")
    def test_rust_missing_method_requires_a_new_product_symbol_and_feature_plan(self) -> None:
        lp = importlib.import_module("autocode.loop")
        for call, allow in (
            ("sample::Counter.read_total()", True),
            ("sample::Counter::read_total(&sample::Counter)", True),
            ("sample::Counter.read_total()", False),
        ):
            with self.subTest(call=call, allow=allow), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                original = "pub struct Counter;\n"
                base = _make_git_repo(
                    repo,
                    {
                        "Cargo.toml": '[package]\nname="sample"\nversion="0.1.0"\nedition="2021"\n',
                        ".gitignore": "target/\n",
                        "src/lib.rs": original,
                        "tests/usage.rs": "#[test] fn existing() { let _ = sample::Counter; }\n",
                    },
                )
                (repo / "src/lib.rs").write_text(
                    original + "impl Counter { pub fn read_total(&self) -> usize { 2 } }\n"
                )
                with (repo / "tests/usage.rs").open("a") as stream:
                    stream.write(f"#[test] fn method() {{ assert_eq!({call}, 2); }}\n")
                plan = lp.CanonicalPlan(
                    1, "Feature", (lp.PlanMilestone("m", "Feature", "Add read_total"),), allow_import_seam=allow
                )
                result = lp.run_unified_proof(workspace=repo, base_commit=base, plan=plan, max_total_mutants=1)
                self.assertEqual(allow, result.verdict.status == "PASS", result.verdict)
                if allow:
                    self.assertEqual(("tests/usage.rs::method",), result.verdict.fail_to_pass)

    @unittest.skipUnless(shutil.which("cargo"), "requires Cargo")
    def test_unloadable_rust_requires_unchanged_original_tests(self) -> None:
        lp = importlib.import_module("autocode.loop")
        plan = lp.CanonicalPlan(1, "Repair", (lp.PlanMilestone("m", "Repair", "Resolve conflict"),))
        fixed = "pub fn value() -> i32 { 2 }\n"
        inline = '#[cfg(test)] mod tests { #[test] fn check() { assert_eq!(super::value(), 2, "{{}}"); } }'
        conditional = "#[cfg_attr(all(), test)] fn check() { assert_eq!(value(), 2); }"
        for label, before, after, external, expected in (
            ("conditional new", "", conditional, False, False),
            ("conditional edited", conditional, conditional.replace("value()", "2"), True, False),
            ("kept", inline, inline, False, True),
            ("separate module", "mod checks;", "mod checks;", False, True),
            ("new in module", "mod checks;", "mod checks;", False, False),
            ("new only", "", inline, False, False),
            ("added beside existing", "", inline, True, True),
            ("removed", inline, "", True, False),
            ("edited", inline, inline.replace("assert_eq!", "assert_ne!").replace(", 2,", ", 3,"), True, False),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                files = {
                    "Cargo.toml": '[package]\nname="sample"\nversion="0.1.0"\nedition="2021"\n',
                    ".gitignore": "target/\n",
                    "src/lib.rs": "<<<<<<< HEAD\n" + fixed + "=======\n>>>>>>> branch\n" + before,
                }
                if label == "separate module":
                    files["src/checks.rs"] = "#[test] fn check() { assert_eq!(crate::value(), 2); }"
                if external:
                    files["tests/check.rs"] = "#[test] fn existing() { assert_eq!(sample::value(), 2); }"
                if label == "new in module":
                    files["src/lib.rs"] = fixed + before
                    files["src/checks.rs"] = "<<<<<<< HEAD\n=======\n>>>>>>> branch\n"
                base = _make_git_repo(repo, files)
                if label == "new in module":
                    (repo / "src/checks.rs").write_text("#[test] fn check() { assert_eq!(crate::value(), 2); }")
                (repo / "src/lib.rs").write_text(fixed + after)
                result = lp.run_unified_proof(workspace=repo, base_commit=base, plan=plan, max_total_mutants=1)
                self.assertEqual(result.framework_name, "cargo")
                self.assertEqual(expected, result.verdict.status == "PASS", result.verdict)

    def test_issue_4612_08_unloadable_base_product_repair_proof_and_controls(self) -> None:
        """#4612-8: Unloadable-base product repair (merge conflict in amounts.py) + negative controls."""
        lp = importlib.import_module("autocode.loop")
        with tempfile.TemporaryDirectory() as tmp_str:
            ul_repo = Path(tmp_str) / "unloadable_repo"
            head_code = "def parse(text):\n    return -float(text[1:]) if text.startswith('-') else float(text)\n"
            theirs_code = "def parse(text):\n    return float(text[:-1]) / 100 if text.endswith('%') else float(text)\n"
            conflict_code = "<<<<<<< HEAD\n" + head_code + "=======\n" + theirs_code + ">>>>>>> feature/percent\n"
            resolved_code = (
                "def parse(text):\n"
                "    sign = -1 if text.startswith('-') else 1\n"
                "    text = text.lstrip('-')\n"
                "    return sign * (float(text[:-1]) / 100 if text.endswith('%') else float(text))\n"
            )
            ul_tests = (
                "import unittest\nfrom amounts import parse\n\n"
                "class AmountTests(unittest.TestCase):\n"
                "    def test_a_negative_number(self):\n        self.assertEqual(-3.5, parse('-3.5'))\n"
                "    def test_a_percentage(self):\n        self.assertEqual(0.5, parse('50%'))\n"
            )
            ul_base = _make_git_repo(
                ul_repo,
                {
                    "amounts.py": conflict_code,
                    "test_amounts.py": ul_tests,
                    "labels.py": "def label(count):\n    return f'n={count}'\n",
                    "test_labels.py": (
                        "import unittest\nfrom labels import label\n\n"
                        "class LabelTests(unittest.TestCase):\n"
                        "    def test_label(self):\n        self.assertEqual('n=1', label(1))\n"
                    ),
                },
            )
            ul_plan = lp.CanonicalPlan(
                revision=1,
                summary="Resolve conflict markers in amounts.py",
                milestones=(
                    lp.PlanMilestone("M1", "Resolve conflict", "Keep both sides", advisory_paths=("amounts.py",)),
                ),
            )
            (ul_repo / "amounts.py").write_text(resolved_code, encoding="utf-8")
            res_ul_ok = lp.run_unified_proof(
                workspace=ul_repo, plan=ul_plan, base_commit=ul_base, max_mutants_per_file=2
            )
            self.assertEqual("PASS", res_ul_ok.verdict.status, res_ul_ok.verdict)
            self.assertTrue(
                any("test_a_negative_number" in tid for tid in res_ul_ok.verdict.fail_to_pass)
                and any("test_a_percentage" in tid for tid in res_ul_ok.verdict.fail_to_pass),
                res_ul_ok.verdict,
            )
            self.assertTrue(
                any("test_label" in tid for tid in res_ul_ok.verdict.pass_to_pass),
                res_ul_ok.verdict,
            )

            # Negative control 8a: resolving only one side (leaving test_a_percentage failing) -> FAIL!
            (ul_repo / "amounts.py").write_text(head_code, encoding="utf-8")
            res_ul_half = lp.run_unified_proof(
                workspace=ul_repo, plan=ul_plan, base_commit=ul_base, max_mutants_per_file=1
            )
            self.assertEqual("FAIL", res_ul_half.verdict.status, res_ul_half.verdict)

            # Negative control 8b: resolving amounts.py while deleting test_amounts.py -> FAIL!
            (ul_repo / "amounts.py").write_text(resolved_code, encoding="utf-8")
            (ul_repo / "test_amounts.py").unlink()
            res_ul_del = lp.run_unified_proof(
                workspace=ul_repo, plan=ul_plan, base_commit=ul_base, max_mutants_per_file=1
            )
            self.assertNotEqual("PASS", res_ul_del.verdict.status, res_ul_del.verdict)

            # Negative control 8c: resolving amounts.py while editing test_amounts.py -> NOT PASS!
            (ul_repo / "test_amounts.py").write_text(
                ul_tests.replace("50%", "25%").replace("0.5", "0.25"), encoding="utf-8"
            )
            res_ul_edit = lp.run_unified_proof(
                workspace=ul_repo, plan=ul_plan, base_commit=ul_base, max_mutants_per_file=1
            )
            self.assertNotEqual("PASS", res_ul_edit.verdict.status, res_ul_edit.verdict)


if __name__ == "__main__":
    unittest.main()
