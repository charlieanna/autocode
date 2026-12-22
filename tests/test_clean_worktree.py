"""Track B2 Step 1 tests for clean-core ``src/autocode/worktree/`` (manager, tree_sha, PR receipts)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
TOOLS_DIR = REPO_ROOT / "tools"

_STASHED: dict[str, ModuleType] = {}
_ADDED_SRC = False
_WORKTREE: ModuleType | None = None
_PROOF: ModuleType | None = None


def setUpModule() -> None:
    global _ADDED_SRC, _WORKTREE, _PROOF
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
    _WORKTREE = importlib.import_module("autocode.worktree")
    _PROOF = importlib.import_module("autocode.proof")


def tearDownModule() -> None:
    global _ADDED_SRC, _WORKTREE, _PROOF
    for name in list(sys.modules):
        if name == "autocode" or name.startswith("autocode."):
            sys.modules.pop(name, None)
    sys.modules.update(_STASHED)
    _STASHED.clear()
    src_str = str(SRC_DIR)
    if _ADDED_SRC and src_str in sys.path:
        sys.path.remove(src_str)
        _ADDED_SRC = False
    _WORKTREE = None
    _PROOF = None


def _wt() -> ModuleType:
    assert _WORKTREE is not None
    return _WORKTREE


def _pf() -> ModuleType:
    assert _PROOF is not None
    return _PROOF


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=path, env=env, check=True)
    (path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (path / "drop_me.txt").write_text("old\n", encoding="utf-8")
    (path / "run.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (path / "run.sh").chmod(0o644)
    subprocess.run(["git", "add", "."], cwd=path, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=path, env=env, check=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=path, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class WorktreeIsolationAndTreeShaTests(unittest.TestCase):
    def test_isolated_subprocess_imports_worktree_with_zero_tools_modules(self) -> None:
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
            "import autocode.worktree as wt\n"
            "leaked = [k for k, m in sys.modules.items() if getattr(m, '__file__', None) and Path(m.__file__).resolve().is_relative_to(tools)]\n"
            "assert not leaked, leaked\n"
            "assert hasattr(wt, 'build_pr_receipt') and hasattr(wt, 'create_task_worktree')\n"
        )
        proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(0, proc.returncode, f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def test_source_tree_sha_detects_content_mode_symlink_and_rejects_escapes(self) -> None:
        wt = _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            base_sha = _init_repo(repo)

            s0 = wt.snapshot_source_tree(repo)
            self.assertTrue(wt.verify_tree_pin(repo, s0.sha256))

            # AutoCode metadata & __pycache__ do NOT perturb source_tree_sha256.
            (repo / ".autocode" / "runs" / "r1").mkdir(parents=True)
            (repo / ".autocode" / "runs" / "r1" / "state.json").write_text("{}", encoding="utf-8")
            (repo / "__pycache__").mkdir()
            (repo / "__pycache__" / "app.pyc").write_bytes(b"\x00\x01")
            self.assertTrue(wt.verify_tree_pin(repo, s0.sha256))

            # Mode bit change (0o644 -> 0o755) changes source_tree_sha256!
            (repo / "run.sh").chmod(0o755)
            s1 = wt.snapshot_source_tree(repo)
            self.assertNotEqual(s0.sha256, s1.sha256)
            self.assertEqual({"run.sh": "modified"}, wt.changed_paths_between(s0, s1))

            # Untracked file + deletion + unified diff summary.
            (repo / "new_file.py").write_text("x = 42\n", encoding="utf-8")
            (repo / "drop_me.txt").unlink()
            diff = wt.diff_workspace_against_commit(repo, base_sha)
            self.assertEqual(("new_file.py",), diff.added)
            self.assertEqual(("drop_me.txt",), diff.deleted)
            self.assertIn("+++ b/new_file.py", diff.unified_diff)

            # Negative control: symlink escaping outside workspace fails closed!
            outside = tmp / "secret.txt"
            outside.write_text("top-secret", encoding="utf-8")
            (repo / "escape_link.txt").symlink_to(outside)
            with self.assertRaises(wt.WorktreeError):
                wt.snapshot_source_tree(repo)


class WorktreeManagerLifecycleTests(unittest.TestCase):
    def test_create_deliver_idempotent_archive_and_fail_closed_guards(self) -> None:
        wt = _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "project"
            base_sha = _init_repo(repo)
            # Dirty the primary checkout to prove task worktree never touches or inherits dirty state.
            (repo / "primary_dirty.txt").write_text("untouched\n", encoding="utf-8")

            # Poison GIT_DIR/GIT_WORK_TREE in env to prove clean_git_env strips them!
            old_git_dir = os.environ.get("GIT_DIR")
            os.environ["GIT_DIR"] = str(tmp / "nonexistent.git")
            try:
                task_wt = wt.create_task_worktree(repo, "Fix Clamp Bounds!", suffix_seed="s1")
                self.assertEqual(base_sha, task_wt.base_commit)
                self.assertFalse((task_wt.worktree_path / "primary_dirty.txt").exists())

                # Edit inside isolated worktree: modify, add, delete, chmod, internal symlink, plus .autocode/ logs.
                (task_wt.worktree_path / "app.py").write_text(
                    "def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8"
                )
                (task_wt.worktree_path / "helper.py").write_text("VAL = 1\n", encoding="utf-8")
                (task_wt.worktree_path / "drop_me.txt").unlink()
                (task_wt.worktree_path / "run.sh").chmod(0o755)
                (task_wt.worktree_path / "alias.py").symlink_to("helper.py")
                (task_wt.worktree_path / ".autocode" / "runs" / "run1").mkdir(parents=True)
                (task_wt.worktree_path / ".autocode" / "runs" / "run1" / "state.json").write_text(
                    '{"status":"DONE"}', encoding="utf-8"
                )

                verified_snap = wt.snapshot_source_tree(task_wt.worktree_path)

                # Negative control: delivery fails closed if expected_tree_sha256 mismatches!
                with self.assertRaises(wt.WorktreeError):
                    wt.deliver_to_branch(task_wt, "deliver", expected_tree_sha256="0" * 64)

                # Deliver cleanly onto autocode/<slug> without moving detached HEAD or committing .autocode/!
                res1 = wt.deliver_to_branch(task_wt, "AutoCode verified fix", expected_tree_sha256=verified_snap.sha256)
                self.assertEqual(task_wt.branch_name, res1.branch_name)
                self.assertEqual(verified_snap.sha256, res1.source_tree_sha256)
                # Worktree HEAD stayed pinned at base_commit!
                wt_head = wt.run_git(task_wt.worktree_path, ("rev-parse", "HEAD")).stdout.decode("ascii").strip()
                self.assertEqual(base_sha, wt_head)
                # Committed tree contains helper.py & alias.py, omits drop_me.txt & .autocode/!
                committed_files = set(
                    wt.run_git(repo, ("ls-tree", "-r", "--name-only", res1.commit_sha))
                    .stdout.decode("utf-8")
                    .splitlines()
                )
                self.assertIn("helper.py", committed_files)
                self.assertIn("alias.py", committed_files)
                self.assertNotIn("drop_me.txt", committed_files)
                self.assertFalse(any(f.startswith(".autocode") for f in committed_files))

                # Idempotent re-delivery on unchanged snapshot returns exact same commit_sha!
                res2 = wt.deliver_to_branch(task_wt, "AutoCode verified fix", expected_tree_sha256=verified_snap.sha256)
                self.assertEqual(res1.commit_sha, res2.commit_sha)

                # Listing sees the worktree & branch commit.
                listed = wt.list_task_worktrees(repo)
                self.assertEqual(1, len(listed))
                self.assertEqual(res1.commit_sha, listed[0].branch_commit)

                # Negative controls: bad slug and removing primary checkout fail closed!
                with self.assertRaises(wt.WorktreeError):
                    wt.create_task_worktree(repo, "bad", slug="../escape")
                with self.assertRaises(wt.WorktreeError):
                    wt.remove_task_worktree(repo, repo)

                # Symlinked shared dependency dir survives worktree removal; .autocode/ archived cleanly!
                shared_nm = tmp / "shared_node_modules"
                shared_nm.mkdir()
                (shared_nm / "pkg.txt").write_text("keep-me", encoding="utf-8")
                (task_wt.worktree_path / "node_modules").symlink_to(shared_nm)
                archive_dir = repo / ".autocode" / "archive"
                wt.remove_task_worktree(repo, task_wt.worktree_path, archive_dir=archive_dir)
                self.assertFalse(task_wt.worktree_path.exists())
                self.assertTrue((shared_nm / "pkg.txt").is_file())
                self.assertTrue((archive_dir / task_wt.slug / "runs" / "run1" / "state.json").is_file())
                # Primary checkout dirty file stayed completely untouched!
                self.assertEqual("untouched\n", (repo / "primary_dirty.txt").read_text(encoding="utf-8"))
            finally:
                if old_git_dir is None:
                    os.environ.pop("GIT_DIR", None)
                else:
                    os.environ["GIT_DIR"] = old_git_dir


class PRReceiptVerificationTests(unittest.TestCase):
    def test_pr_receipt_enforces_tree_pin_proof_verifier_and_source_bound_waivers(self) -> None:
        wt = _wt()
        pf = _pf()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            base_sha = _init_repo(repo)
            (repo / "app.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
            snap = wt.snapshot_source_tree(repo)
            app_blob_sha = hashlib.sha256((repo / "app.py").read_bytes()).hexdigest()
            token = f"r1:{'a' * 64}"

            # Build a passing ProofVerdict with 1 surviving mutant pinned to app_blob_sha.
            verdict = pf.judge_proof(
                changes={"app.py": "modified", "tests/test_app.py": "added"},
                candidate_receipt=pf.CommandReceipt(
                    "pytest", 0, results=pf.SuiteResults(passed=("test_add",), complete=True)
                ),
                base_with_candidate_tests_receipt=pf.CommandReceipt(
                    "pytest", 1, results=pf.SuiteResults(failed=("test_add",), complete=True)
                ),
                mutants=[
                    pf.MutantRecord("m1", "app.py", 2, "arith", "+", "-", "killed", app_blob_sha),
                    pf.MutantRecord("m2", "app.py", 2, "const", "0", "1", "survived", app_blob_sha),
                ],
                candidate_blobs={"app.py": (repo / "app.py").read_bytes()},
            )
            self.assertEqual("PASS", verdict.status)
            gap = verdict.gap_map.gaps[0]

            # 1. Missing waiver -> REFUSED fail-closed!
            with self.assertRaisesRegex(wt.ReceiptError, "unresolved proof gap"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="run",
                    run_id="run-123",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit=base_sha,
                    branch_name="autocode/fix",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py", "tests/test_app.py"],
                )

            # 2. Stale waiver blob_sha256 -> REFUSED fail-closed!
            with self.assertRaisesRegex(wt.ReceiptError, "unresolved proof gap"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="run",
                    run_id="run-123",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit=base_sha,
                    branch_name="autocode/fix",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py", "tests/test_app.py"],
                    waivers=[wt.GapWaiver(gap_id=gap.gap_id, blob_sha256="b" * 64, reason="equivalent mutant")],
                )

            # 3. Unapproved Verifier or bad plan token -> REFUSED!
            with self.assertRaisesRegex(wt.ReceiptError, "Verifier has not approved"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="verify_plan",
                    run_id="run-123",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit="",
                    branch_name="feat/x",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=False,
                    changed_files=["app.py"],
                    waivers=[wt.GapWaiver(gap_id=gap.gap_id, blob_sha256=app_blob_sha, reason="equivalent")],
                )
            with self.assertRaisesRegex(wt.ReceiptError, "plan approval token"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="run",
                    run_id="run-123",
                    plan_token="bad-token",
                    base_commit=base_sha,
                    head_commit=base_sha,
                    branch_name="autocode/fix",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py"],
                    waivers=[wt.GapWaiver(gap_id=gap.gap_id, blob_sha256=app_blob_sha, reason="equivalent")],
                )

            # 4. Valid matching waiver -> builds & writes atomic pr-receipt.json + scannable pr-body.md!
            receipt = wt.build_pr_receipt(
                workspace=repo,
                mode="verify_plan",
                run_id="run-123",
                plan_token=token,
                base_commit=base_sha,
                head_commit="",
                branch_name="feat/interactive",
                source_tree_sha256=snap.sha256,
                proof_verdict=verdict,
                verifier_backend="codex",
                verifier_model="gpt-6.2-sol",
                verifier_approved=True,
                changed_files=["app.py", "tests/test_app.py"],
                waivers=[wt.GapWaiver(gap_id=gap.gap_id, blob_sha256=app_blob_sha, reason="algebraic no-op +0")],
                usage_by_role={"builder": {"input_tokens": 1000, "output_tokens": 200, "cached_tokens": 500}},
            )
            json_p, md_p = wt.write_pr_receipt(receipt, tmp / "pr_out", title="Fix addition", summary="Clean fix.")
            saved = json.loads(json_p.read_text(encoding="utf-8"))
            self.assertEqual(snap.sha256, saved["source_tree_sha256"])
            self.assertEqual([gap.gap_id], saved["waived_gap_ids"])
            md = md_p.read_text(encoding="utf-8")
            self.assertIn(snap.sha256, md)
            self.assertIn("codex/gpt-6.2-sol", md)
            self.assertIn("`1` killed, `1` survived (`1` waived)", md)

            # 5. Post-verification drift (1 byte edit!) immediately invalidates PR receipt generation!
            (repo / "app.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
            with self.assertRaisesRegex(wt.ReceiptError, "drifted"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="verify_plan",
                    run_id="run-123",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit="",
                    branch_name="feat/interactive",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py"],
                    waivers=[wt.GapWaiver(gap_id=gap.gap_id, blob_sha256=app_blob_sha, reason="equivalent")],
                )

    def test_create_task_worktree_keeps_primary_repo_git_status_clean_via_local_exclude(self) -> None:
        """Creating a default .autocode/worktrees checkout never dirties git status or tracked .gitignore."""
        wt = _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            repo = Path(tmp_str) / "no_gitignore_repo"
            repo.mkdir()
            _init_repo(repo)
            self.assertFalse((repo / ".gitignore").exists())

            task_wt_1 = wt.create_task_worktree(repo, "First task")
            task_wt_2 = wt.create_task_worktree(repo, "Second task")
            self.assertTrue(task_wt_1.worktree_path.is_dir())
            self.assertTrue(task_wt_2.worktree_path.is_dir())

            # Primary checkout has zero untracked files and tracked .gitignore was never created.
            status = wt.run_git(repo, ("status", "--porcelain")).stdout.decode("utf-8").strip()
            self.assertEqual("", status)
            self.assertFalse((repo / ".gitignore").exists())

            # .git/info/exclude contains exactly one root-anchored '/.autocode/' entry (idempotent across worktrees).
            exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            self.assertEqual(1, [ln.strip() for ln in exclude_text.splitlines()].count("/.autocode/"))

    def test_audit_findings_worktree_waivers_gitlinks_diff_cleanup_and_excludes(self) -> None:
        """Discriminating regression tests for Track B2 Audit Findings B2-17, B2-19, B2-20, B2-21, B2-23, B2-24, B2-25."""
        wt = _wt()
        pr = _pf()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            repo.mkdir()
            _init_repo(repo)
            base_sha = wt.run_git(repo, ("rev-parse", "HEAD")).stdout.decode("ascii").strip()

            # === B2-17: Empty gap.blob_sha256, duplicate waivers, unknown waivers rejected; full waiver audit preserved ===
            snap = wt.snapshot_source_tree(repo)
            app_blob = snap.entries["app.py"].sha256
            token = f"r1:{'b' * 64}"
            empty_hash_gap = pr.GapItem(
                gap_id="g-empty", kind="surviving_mutant", path="app.py", blob_sha256="", line=1, detail="unhashed"
            )
            bad_verdict = pr.ProofVerdict(
                status="PASS",
                diff_kind="code",
                guard_only=False,
                gap_map=pr.SurvivingMutantMap(gaps=(empty_hash_gap,), killed_count=1, survived_count=1),
            )
            with self.assertRaisesRegex(wt.ReceiptError, "missing valid proof blob_sha256"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="verify_plan",
                    run_id="r1",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit="",
                    branch_name="feat/x",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=bad_verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py"],
                    waivers=[wt.GapWaiver(gap_id="g-empty", blob_sha256=app_blob, reason="no hash")],
                )

            real_gap = pr.GapItem(
                gap_id="g-real", kind="surviving_mutant", path="app.py", blob_sha256=app_blob, line=1, detail="noop"
            )
            good_verdict = pr.ProofVerdict(
                status="PASS",
                diff_kind="code",
                guard_only=False,
                gap_map=pr.SurvivingMutantMap(gaps=(real_gap,), killed_count=1, survived_count=1),
            )
            # Duplicate waiver rejected!
            with self.assertRaisesRegex(wt.ReceiptError, "duplicate"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="verify_plan",
                    run_id="r1",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit="",
                    branch_name="feat/x",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=good_verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py"],
                    waivers=[
                        wt.GapWaiver(gap_id="g-real", blob_sha256=app_blob, reason="first"),
                        wt.GapWaiver(gap_id="g-real", blob_sha256=app_blob, reason="second"),
                    ],
                )
            # Unknown waiver rejected!
            with self.assertRaisesRegex(wt.ReceiptError, "unknown"):
                wt.build_pr_receipt(
                    workspace=repo,
                    mode="verify_plan",
                    run_id="r1",
                    plan_token=token,
                    base_commit=base_sha,
                    head_commit="",
                    branch_name="feat/x",
                    source_tree_sha256=snap.sha256,
                    proof_verdict=good_verdict,
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                    verifier_approved=True,
                    changed_files=["app.py"],
                    waivers=[
                        wt.GapWaiver(gap_id="g-real", blob_sha256=app_blob, reason="ok"),
                        wt.GapWaiver(gap_id="g-bogus", blob_sha256=app_blob, reason="extra"),
                    ],
                )
            ok_receipt = wt.build_pr_receipt(
                workspace=repo,
                mode="verify_plan",
                run_id="r1",
                plan_token=token,
                base_commit=base_sha,
                head_commit="",
                branch_name="feat/x",
                source_tree_sha256=snap.sha256,
                proof_verdict=good_verdict,
                verifier_backend="codex",
                verifier_model="gpt-6.2-sol",
                verifier_approved=True,
                changed_files=["app.py"],
                waivers=[wt.GapWaiver(gap_id="g-real", blob_sha256=app_blob, reason="algebraic equivalence")],
            )
            self.assertEqual(1, len(ok_receipt.waived_gaps))
            self.assertEqual("algebraic equivalence", ok_receipt.waived_gaps[0].reason)

            # === B2-23: assume-unchanged cannot hide edits; untracked exec & symlink rendered by native Git diff ===
            (repo / "app.py").write_text("def add(a, b):\n    return a + b + 42\n", encoding="utf-8")
            wt.run_git(repo, ("update-index", "--assume-unchanged", "app.py"))
            exec_file = repo / "new_exec.sh"
            exec_file.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            exec_file.chmod(0o755)
            link_file = repo / "app_link.py"
            link_file.symlink_to("app.py")
            diff = wt.diff_workspace_against_commit(repo, base_sha)
            self.assertIn("app.py", diff.modified)
            self.assertIn("new_exec.sh", diff.added)
            self.assertIn("app_link.py", diff.added)
            self.assertIn("new file mode 100755", diff.unified_diff)
            self.assertIn("new file mode 120000", diff.unified_diff)
            # Clean up repo changes for subsequent checks.
            wt.run_git(repo, ("update-index", "--no-assume-unchanged", "app.py"))
            wt.run_git(repo, ("checkout", "--", "app.py"))
            exec_file.unlink()
            link_file.unlink()

            # === B2-19 & B2-20: --no-filters preserves exact CRLF bytes; 160000 submodule gitlink preserved on deliver ===
            # Inject a synthetic 160000 gitlink entry into a new base commit without needing a real remote submodule.
            fake_sub_sha = base_sha
            wt.run_git(repo, ("update-index", "--add", "--cacheinfo", f"160000,{fake_sub_sha},vendor/sub"))
            (repo / ".gitattributes").write_text("*.txt text eol=lf\n", encoding="utf-8")
            wt.run_git(repo, ("add", ".gitattributes"))
            wt.run_git(repo, ("commit", "-m", "add gitlink and gitattributes"), env=wt.DEFAULT_GIT_IDENTITY)
            sub_wt = wt.create_task_worktree(repo, "Edit with gitlink")
            raw_crlf = b"line1\r\nline2\r\n"
            (sub_wt.worktree_path / "notes.txt").write_bytes(raw_crlf)
            sub_snap = wt.snapshot_source_tree(sub_wt.worktree_path)
            delivery = wt.deliver_to_branch(
                sub_wt, "Preserve gitlink and exact CRLF", expected_tree_sha256=sub_snap.sha256
            )
            delivered_tree = wt.parse_git_ls_tree(wt.run_git(repo, ("ls-tree", "-r", "-z", delivery.commit_sha)).stdout)
            self.assertEqual(("160000", fake_sub_sha), delivered_tree.get("vendor/sub"))
            committed_bytes = wt.run_git(repo, ("cat-file", "-p", f"{delivery.commit_sha}:notes.txt")).stdout
            self.assertEqual(raw_crlf, committed_bytes)

            # === B2-24: remove_task_worktree refuses symlink to sibling, unregistered dir, and repo ancestor ===
            sib_wt = wt.create_task_worktree(repo, "Sibling worktree")
            sym_path = wt.default_worktrees_root(repo) / "evil-link"
            sym_path.symlink_to(sib_wt.worktree_path)
            with self.assertRaisesRegex(wt.WorktreeError, "symlink"):
                wt.remove_task_worktree(repo, sym_path)
            self.assertTrue(sib_wt.worktree_path.is_dir())
            sym_path.unlink()

            unreg_dir = wt.default_worktrees_root(repo) / "not-a-worktree"
            unreg_dir.mkdir()
            (unreg_dir / "keep.txt").write_text("important", encoding="utf-8")
            with self.assertRaisesRegex(wt.WorktreeError, "unregistered"):
                wt.remove_task_worktree(repo, unreg_dir)
            self.assertTrue((unreg_dir / "keep.txt").is_file())

            # Ancestor of repo_root rejected even with custom broad root!
            with self.assertRaisesRegex(wt.WorktreeError, "refusing to remove"):
                wt.remove_task_worktree(repo, repo.parent, worktrees_root=repo.parent.parent)

            # === B2-25: custom nested worktrees_root excludes ONLY its exact path, not unrelated sibling files ===
            custom_root = repo / "tools" / "generated" / "worktrees"
            (repo / "tools").mkdir(exist_ok=True)
            (repo / "tools" / "real_code.py").write_text("x = 1\n", encoding="utf-8")
            wt.create_task_worktree(repo, "Custom root task", worktrees_root=custom_root)
            porcelain = wt.run_git(repo, ("status", "--porcelain", "-uall")).stdout.decode("utf-8")
            self.assertIn("tools/real_code.py", porcelain)
            self.assertNotIn("tools/generated/worktrees", porcelain)

            # === B3-06 & B3-07: positive AutoCode ownership, dirty/active checks, & atomic archive preservation ===
            custom_wt_root = tmp / "custom_wts"
            custom_wt_root.mkdir()
            # Ordinary user linked worktree (not created by AutoCode) under custom root MUST NOT be listed or deleted!
            user_wt = custom_wt_root / "user-branch-wt"
            wt.run_git(repo, ("worktree", "add", "--detach", str(user_wt), base_sha))
            self.assertEqual([], wt.list_task_worktrees(repo, worktrees_root=custom_wt_root))
            with self.assertRaisesRegex(wt.WorktreeError, "non-AutoCode"):
                wt.validate_clean_worktree_target(repo, user_wt, worktrees_root=custom_wt_root)
            with self.assertRaisesRegex(wt.WorktreeError, "non-AutoCode"):
                wt.remove_task_worktree(repo, user_wt, worktrees_root=custom_wt_root)
            self.assertTrue(user_wt.is_dir())

            # Real AutoCode worktree under custom root IS positively owned via git-dir marker!
            auto_wt = wt.create_task_worktree(repo, "Managed custom task", worktrees_root=custom_wt_root)
            self.assertEqual(
                [auto_wt.slug], [i.slug for i in wt.list_task_worktrees(repo, worktrees_root=custom_wt_root)]
            )
            # Active lease workspace MUST be refused even with allow_dirty=True!
            with self.assertRaisesRegex(wt.WorktreeError, "live worker lease"):
                wt.validate_clean_worktree_target(
                    repo,
                    auto_wt.worktree_path,
                    worktrees_root=custom_wt_root,
                    active_run_workspaces=[auto_wt.worktree_path],
                    allow_dirty=True,
                )
            # Dirty worktree MUST be refused unless allow_dirty=True!
            (auto_wt.worktree_path / "dirty.txt").write_text("unsaved\n", encoding="utf-8")
            with self.assertRaisesRegex(wt.WorktreeError, "dirty worktree"):
                wt.validate_clean_worktree_target(
                    repo, auto_wt.worktree_path, worktrees_root=custom_wt_root, allow_dirty=False
                )
            # B3-07: archive_dir inside target MUST be refused!
            with self.assertRaisesRegex(wt.WorktreeError, "archive_dir inside worktree"):
                wt.remove_task_worktree(
                    repo,
                    auto_wt.worktree_path,
                    worktrees_root=custom_wt_root,
                    archive_dir=auto_wt.worktree_path / "arch",
                    allow_dirty=True,
                )
            # B3-07: Existing archive is preserved if copytree fails!
            arch_root = tmp / "safe_arch"
            existing_arch = arch_root / auto_wt.slug
            existing_arch.mkdir(parents=True)
            (existing_arch / "prior.txt").write_text("keep-me\n", encoding="utf-8")
            meta = auto_wt.worktree_path / ".autocode"
            meta.mkdir(exist_ok=True)
            (meta / "new.txt").write_text("fresh\n", encoding="utf-8")
            # Force copytree failure via monkeypatch and verify prior archive stays intact!
            import shutil as _shutil

            orig_copytree = _shutil.copytree

            def _boom(*_a: object, **_kw: object) -> object:
                raise OSError("simulated disk full")

            _shutil.copytree = _boom  # type: ignore[assignment]
            try:
                with self.assertRaises(OSError):
                    wt.remove_task_worktree(
                        repo,
                        auto_wt.worktree_path,
                        worktrees_root=custom_wt_root,
                        archive_dir=arch_root,
                        allow_dirty=True,
                    )
            finally:
                _shutil.copytree = orig_copytree  # type: ignore[assignment]
            self.assertEqual("keep-me\n", (existing_arch / "prior.txt").read_text(encoding="utf-8"))
            self.assertTrue(auto_wt.worktree_path.is_dir())
            # Succeeding archival atomically replaces prior archive and removes the worktree cleanly!
            wt.remove_task_worktree(
                repo, auto_wt.worktree_path, worktrees_root=custom_wt_root, archive_dir=arch_root, allow_dirty=True
            )
            self.assertEqual("fresh\n", (existing_arch / "new.txt").read_text(encoding="utf-8"))
            self.assertFalse(auto_wt.worktree_path.exists())

    def test_pr_receipt_bounds_large_test_lists_while_preserving_exact_counts(self) -> None:
        """PRReceipt JSON and Markdown must stay compact even on 70k-test suites while reporting true counts."""
        wt = _wt()
        pf = _pf()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            base_sha = _init_repo(repo)
            (repo / "app.py").write_text("X = 2\n", encoding="utf-8")
            snap = wt.snapshot_source_tree(repo)
            verdict = pf.ProofVerdict(
                status="PASS",
                diff_kind="code",
                guard_only=False,
                fail_to_pass=tuple(f"pkg::TestNew_{i:04d}" for i in range(350)),
                pass_to_pass=tuple(f"pkg::TestOld_{i:05d}_{'a' * 60}" for i in range(70_000)),
                superseded_matched=tuple(f"pkg::TestSup_{i:04d}" for i in range(150)),
            )
            receipt = wt.build_pr_receipt(
                workspace=repo,
                mode="run",
                run_id="run-large",
                plan_token=f"r1:{'c' * 64}",
                base_commit=base_sha,
                head_commit=base_sha,
                branch_name="autocode/large",
                source_tree_sha256=snap.sha256,
                proof_verdict=verdict,
                verifier_backend="codex",
                verifier_model="gpt-6.2-sol",
                verifier_approved=True,
                changed_files=["app.py"],
            )
            self.assertEqual(70_000, receipt.pass_to_pass_count)
            self.assertEqual(350, receipt.fail_to_pass_count)
            self.assertEqual(150, receipt.superseded_matched_count)
            self.assertEqual(100, len(receipt.pass_to_pass))
            self.assertEqual(100, len(receipt.fail_to_pass))
            self.assertEqual(100, len(receipt.superseded_matched))
            json_p, md_p = wt.write_pr_receipt(receipt, tmp / "out", title="Large suite", summary="Bounded.")
            self.assertLess(json_p.stat().st_size, 64_000)
            md = md_p.read_text(encoding="utf-8")
            self.assertIn("### Guard / Pass-to-Pass Tests (70000)", md)
            self.assertIn("69975 more", md)

    def test_create_task_worktree_links_ignored_project_deps_without_dirtying_git_or_commits(self) -> None:
        """Populated gitignored .venv and node_modules in project_root are symlinked into task worktrees cleanly."""
        wt = _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            repo = Path(tmp_str) / "repo"
            repo.mkdir()
            (repo / ".gitignore").write_text(".venv/\nnode_modules/\n", encoding="utf-8")
            (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
            _init_repo(repo)
            # Populate real-looking .venv and node_modules in project_root.
            (repo / ".venv" / "bin").mkdir(parents=True)
            (repo / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
            (repo / "node_modules" / ".bin").mkdir(parents=True)
            (repo / "node_modules" / ".bin" / "vitest").write_text("#!/bin/sh\n", encoding="utf-8")

            task_wt = wt.create_task_worktree(repo, "Fix app")
            self.assertTrue((task_wt.worktree_path / ".venv").is_symlink())
            self.assertTrue((task_wt.worktree_path / "node_modules").is_symlink())
            self.assertEqual((repo / ".venv").resolve(), (task_wt.worktree_path / ".venv").resolve())
            self.assertEqual((repo / "node_modules").resolve(), (task_wt.worktree_path / "node_modules").resolve())
            # Git status stays clean and snapshot_source_tree ignores .venv/node_modules!
            self.assertFalse(wt.is_worktree_dirty(task_wt.worktree_path))
            snap = wt.snapshot_source_tree(task_wt.worktree_path)
            self.assertNotIn(".venv", snap.entries)
            self.assertNotIn("node_modules", snap.entries)

    def test_verified_snapshot_batches_index_entries_and_preserves_path_bytes(self) -> None:
        tree = importlib.import_module("autocode.worktree.tree_sha")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            for name in ("a,b", "with space", "tab\tand\nnewline", "é"):
                (repo / name).write_text(name, encoding="utf-8")
            _init_repo(repo)
            (repo / "with space").write_bytes(b"changed\0content")
            (repo / "a,b").chmod(0o755)
            snap = tree.snapshot_source_tree(repo)
            with patch.object(tree, "run_git", wraps=tree.run_git) as calls:
                staged = tree.stage_verified_snapshot_tree(
                    repo, repo, snap, env={"GIT_INDEX_FILE": str(Path(tmp) / "index")}, preserve_gitlinks_from="HEAD"
                )
            tree.run_git(repo, ("add", "-A"))
            self.assertEqual(staged, tree.run_git(repo, ("write-tree",)).stdout.decode().strip())
            self.assertEqual(sum(c.args[1][0] == "update-index" for c in calls.call_args_list), 1)

    def test_stage_verified_snapshot_tree_preserves_tracked_files_under_ignored_prefixes(self) -> None:
        """OSS-1-tracked-files: pre-existing git-tracked files under venv/ are preserved in delivered commits."""
        wt = _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            repo = Path(tmp_str) / "repo"
            repo.mkdir()
            (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
            (repo / "venv").mkdir()
            (repo / "venv" / "README.md").write_text("tracked doc\n", encoding="utf-8")
            _init_repo(repo)

            task_wt = wt.create_task_worktree(repo, "Update app keeping tracked venv doc")
            (task_wt.worktree_path / "app.py").write_text("X = 2\n", encoding="utf-8")
            # P2-A: diff_workspace_against_commit stays symmetric and omits untouched tracked venv/README.md.
            diff_sum = wt.diff_workspace_against_commit(task_wt.worktree_path, task_wt.base_commit)
            self.assertEqual(("app.py",), diff_sum.all_changed)
            self.assertNotIn("venv/README.md", diff_sum.unified_diff)
            # Delivery commit preserves tracked venv/README.md intact.
            delivery = wt.deliver_to_branch(task_wt, "update app")
            ls_tree = subprocess.run(
                ["git", "ls-tree", "-r", "--name-only", delivery.commit_sha],
                cwd=repo,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            self.assertIn("app.py", ls_tree)
            self.assertIn("venv/README.md", ls_tree)


if __name__ == "__main__":
    unittest.main()
