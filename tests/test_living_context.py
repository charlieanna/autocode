"""Living per-repository (CONTEXT.md) and shared cross-repository (SYSTEM.md) context tests."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_args
import autocode_change_review as change_review
import autocode_living_context as living_context
import autocode_simplify as simplify_mod
import autocode_stage_context as stage_context
from providers import opencode
from units import autoplanner

from tests import GIT_TEST_CONFIG


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    for key, value in GIT_TEST_CONFIG.items():
        subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test User"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)


class LivingContextTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.autocode_home = self.base / "autocode-home"
        self.autocode_home.mkdir()
        self.primary = self.base / "primary-repo"
        self.consumer = self.base / "consumer-repo"
        self.unregistered = self.base / "unregistered-repo"
        for folder in (self.primary, self.consumer, self.unregistered):
            folder.mkdir()
            _init_git_repo(folder)

    def _write_catalog(self, *repos: Path) -> None:
        catalog = {
            "version": 1,
            "repositories": [{"path": str(repo.resolve())} for repo in repos],
            "roots": [],
            "remotes": [],
        }
        (self.autocode_home / "source-catalog.json").write_text(json.dumps(catalog), encoding="utf-8")

    def test_empty_repo_adds_zero_living_context_to_stage_and_verify_prompts(self) -> None:
        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            self.assertIsNone(living_context.read_repo_context(self.consumer))
            self.assertIsNone(living_context.resolve_system_context(self.consumer))
            self.assertEqual("", living_context.prompt_block(self.consumer, mode="verify"))
            self.assertIsNone(living_context.for_stage({"workspace": str(self.consumer)}))

    def test_external_system_context_requires_registered_catalog_and_stages_private_cache(self) -> None:
        sys_text = "# System Contracts\n- gRPC StepwiseService.SubmitAttempt preserves replay nonces.\n"
        (self.primary / "SYSTEM.md").write_text(sys_text, encoding="utf-8")
        (self.unregistered / "SYSTEM.md").write_text("# Secret\n", encoding="utf-8")
        (self.consumer / "CONTEXT.md").write_text(
            "# Consumer Context\n- Decision 2026-12-01: keep retry backoff guard.\n",
            encoding="utf-8",
        )
        (self.consumer / ".autocode").mkdir()

        # Unregistered external path fails closed (never read or staged).
        (self.consumer / ".autocode" / "config.toml").write_text(
            'system-context = "../unregistered-repo/SYSTEM.md"\n',
            encoding="utf-8",
        )
        self._write_catalog(self.primary, self.consumer)
        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            self.assertIsNone(living_context.resolve_system_context(self.consumer))
            state_blocked: dict = {"workspace": str(self.consumer)}
            living_context.install(state_blocked, self.consumer)
            self.assertNotIn("private_source_exceptions", state_blocked)

            # Registered sibling repository SYSTEM.md is admitted, staged into .autocode/cache/, and rematerialized in worktrees.
            (self.consumer / ".autocode" / "config.toml").write_text(
                'system-context = "../primary-repo/SYSTEM.md"\n',
                encoding="utf-8",
            )
            args, _ = autocode_args.parse(
                None, ["Fix retry", "--workspace", str(self.consumer)], opencode.DEFAULT_MODELS
            )
            self.assertEqual("../primary-repo/SYSTEM.md", args.system_context)

            state: dict = {
                "workspace": str(self.consumer),
                "task": "Fix retry",
                "settings": {
                    "joint_planning": True,
                    "roles": {"planner": {"model": "test", "engine": "codex"}},
                    "limits": {},
                },
                "planning": {"reports": {}, "history": []},
                "answers": {},
                "brief_feedback": [],
                "user_events": [],
                "stages": [],
            }
            living_context.install(state, self.consumer, args.system_context)
            exceptions = state.get("private_source_exceptions") or []
            self.assertEqual(1, len(exceptions))
            self.assertEqual("living-system-context", exceptions[0]["sourceId"])
            self.assertEqual(".autocode/cache/system-context.md", exceptions[0]["workspacePath"])
            self.assertEqual("READ_ONLY_PRIVATE_CACHE", exceptions[0]["access"])
            self.assertEqual(hashlib.sha256(sys_text.encode("utf-8")).hexdigest(), exceptions[0]["sha256"])
            self.assertTrue((self.consumer / ".autocode/cache/system-context.md").is_file())

            # Simulate moving the run into an isolated task worktree that does not yet have .autocode/cache/.
            worktree = self.consumer / ".autocode/worktrees/fix-retry"
            worktree.mkdir(parents=True)
            _init_git_repo(worktree)
            (worktree / "CONTEXT.md").write_text((self.consumer / "CONTEXT.md").read_text(), encoding="utf-8")
            subprocess.run(["git", "-C", str(worktree), "add", "CONTEXT.md"], check=True)
            subprocess.run(["git", "-C", str(worktree), "commit", "-q", "-m", "init"], check=True)
            state["workspace"] = str(worktree)
            run_dir = worktree / ".autocode/runs/r1"
            run_dir.mkdir(parents=True)
            state_path = run_dir / "state.json"
            state_path.write_text(json.dumps(state), encoding="utf-8")

            # Both autoplanner and execution stage_context expose living_context + private_source_exceptions and rematerialize cache.
            plan_req = autoplanner.prepare(state, "requirements_gather", str(state_path), run_dir)
            self.assertIn("living_context", plan_req.prompt)
            self.assertIn("StepwiseService.SubmitAttempt", plan_req.prompt)
            self.assertIn("keep retry backoff guard", plan_req.prompt)
            self.assertIn("living-system-context", plan_req.prompt)
            self.assertTrue((worktree / ".autocode/cache/system-context.md").is_file())

            exec_prompt, _ = stage_context.context_packet(state, "builder", state_path)
            self.assertIn("living_context", exec_prompt)
            self.assertIn("LIVING CONTEXT (CONTEXT.md / SYSTEM.md)", exec_prompt)

    def test_symlink_escape_in_context_md_is_rejected(self) -> None:
        outside = self.base / "outside.md"
        outside.write_text("# Outside\n", encoding="utf-8")
        (self.consumer / "CONTEXT.md").symlink_to(outside)
        self.assertIsNone(living_context.read_repo_context(self.consumer))

    def test_verify_and_simplify_prompts_carry_living_context_rules(self) -> None:
        (self.primary / "SYSTEM.md").write_text("# System\n- Wire field `attempt_id` is required.\n", encoding="utf-8")
        self._write_catalog(self.primary, self.consumer)
        (self.consumer / "CONTEXT.md").write_text(
            "# Repo Context\n- Decision: keep empty-slice guard in `parse_items`.\n",
            encoding="utf-8",
        )
        (self.consumer / ".autocode").mkdir()
        (self.consumer / ".autocode" / "config.toml").write_text(
            'system-context = "../primary-repo/SYSTEM.md"\n',
            encoding="utf-8",
        )
        (self.consumer / "mod.py").write_text(
            "def parse_items(xs):\n    if not xs:\n        return []\n    return [int(x) for x in xs]\n",
            encoding="utf-8",
        )
        (self.consumer / "test_mod.py").write_text(
            "import unittest\nfrom mod import parse_items\nclass T(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertEqual([1], parse_items(['1']))\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(self.consumer), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.consumer), "commit", "-q", "-m", "base"], check=True)
        (self.consumer / "mod.py").write_text(
            "def parse_items(xs):\n    if not xs:\n        return []\n    out = [int(x) for x in xs]\n    return out\n",
            encoding="utf-8",
        )

        captured_prompts: list[str] = []

        def fake_verify_execute(**kwargs):
            captured_prompts.append(kwargs["prompt"])
            return {"report": {"verdict": "approve", "summary": "Clean.", "findings": []}}

        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            evidence = self.consumer / ".autocode/verify-test"
            evidence.mkdir(parents=True)
            res = change_review.review(
                self.consumer,
                "HEAD",
                {"changed_files": ["mod.py"]},
                evidence,
                choose_reviewer=lambda *_a: {
                    "provider": "codex",
                    "label": "Codex",
                    "model": "gpt-6",
                    "independent": True,
                },
                execute=fake_verify_execute,
            )
            self.assertEqual("approve", res["verdict"])
            self.assertEqual(1, len(captured_prompts))
            self.assertIn("Living project and system context", captured_prompts[0])
            self.assertIn("keep empty-slice guard in `parse_items`", captured_prompts[0])
            self.assertIn("Wire field `attempt_id` is required", captured_prompts[0])

            simp_prompts: list[str] = []

            def fake_simplify_execute(**kwargs):
                simp_prompts.append(kwargs["prompt"])
                return {"exit_code": 0, "report": {"summary": "No change"}}

            args = simplify_mod.parser().parse_args(
                ["--workspace", str(self.consumer), "--test-cmd", "python3 -m unittest -q"]
            )
            simp_report = simplify_mod.simplify(
                self.consumer,
                args,
                choose_reviewer=lambda *_a: {
                    "provider": "codex",
                    "label": "Codex",
                    "model": "gpt-6",
                    "independent": True,
                },
                execute=fake_simplify_execute,
            )
            self.assertEqual("no_safe_simplification", simp_report["status"])
            self.assertEqual(1, len(simp_prompts))
            self.assertIn("keep empty-slice guard in `parse_items`", simp_prompts[0])
            self.assertIn("Wire field `attempt_id` is required", simp_prompts[0])


if __name__ == "__main__":
    unittest.main()
