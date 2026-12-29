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

    def commit(self):
        subprocess.run(["git", "-C", str(self.consumer), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.consumer), "commit", "-qm", "rules"], check=True)
        return subprocess.check_output(["git", "-C", str(self.consumer), "rev-parse", "HEAD"], text=True).strip()

    def test_first_review_uses_design_without_persisting_then_plans_one_pointer(self):
        (self.consumer / "design.md").write_text("Retry count excludes the initial attempt.")
        (self.consumer / "AGENTS.md").write_text("Keep the existing safeguards.\n")
        (self.consumer / "CLAUDE.md").write_text("@AGENTS.md\n")
        base = self.commit()
        state = {"workspace": str(self.consumer), "base_commit": base, "settings": {"review_only": True}}
        review = living_context.for_stage(state)
        self.assertEqual("Retry count excludes the initial attempt.", review["base"]["sources"]["design.md"])
        self.assertNotIn("documentation", review)
        self.assertFalse((self.consumer / "CONTEXT.md").exists())
        self.assertIn("excludes the initial attempt", living_context.prompt_block(self.consumer))
        state["settings"].clear()
        docs = living_context.for_stage(state)["documentation"]
        self.assertEqual("CONTEXT.md", docs["context"])
        self.assertEqual("AGENTS.md", docs["instructions"])
        instructions = self.consumer / docs["instructions"]
        instructions.write_text(instructions.read_text() + docs["pointer"])
        (self.consumer / docs["context"]).write_text("Exclude the initial attempt. See design.md.")
        state["base_commit"] = self.commit()
        self.assertNotIn("instructions", living_context.for_stage(state)["documentation"])
        self.assertEqual(1, instructions.read_text().count("CONTEXT.md"))
        fresh = self.base / "fresh-checkout"
        subprocess.run(["git", "clone", "-q", str(self.consumer), str(fresh)], check=True)
        self.assertIn("CONTEXT.md", (fresh / "AGENTS.md").read_text())
        self.assertIn("Exclude the initial attempt", living_context.prompt_block(fresh, mode="simplify"))

    def test_instructions_choose_existing_entry_point_and_only_skip_a_real_pointer(self):
        state = {"workspace": str(self.consumer), "task": "fix retry"}
        (self.consumer / "CLAUDE.md").write_text("@AGENTS.md\n")
        self.assertEqual("AGENTS.md", living_context.for_stage(state)["documentation"]["instructions"])
        (self.consumer / "AGENTS.md").write_text("The list of files contains CONTEXT.md.\n")
        self.assertEqual("AGENTS.md", living_context.for_stage(state)["documentation"]["instructions"])
        (self.consumer / "AGENTS.md").write_text("Read CONTEXT.md before modifying the project.\n")
        self.assertNotIn("instructions", living_context.for_stage(state)["documentation"])

    def test_execution_carries_requirements_and_sources_from_intake(self):
        from tests.saved_diagnosis import state_for

        state = state_for(str(self.consumer))
        report = {
            "intended_outcome": "Correct the retry count",
            "requirements": [{"id": "R1", "text": "Exclude the initial attempt", "source_quote": "No first attempt"}],
            "constraints": ["Do not charge twice"],
            "source_refs": ["docs/design.md:2"],
        }
        state["requirements_handoff"] = {"report": report}
        with patch.object(stage_context.support, "snapshot", return_value={"revision": "r1", "head": "h1"}):
            prompt, _ = stage_context.context_packet(state, "tester", self.consumer / "state.json")
        handoff = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])["requirements_context"]
        self.assertEqual(report, handoff)

    def test_first_project_document_paths_reach_the_planner(self):
        from tests.saved_diagnosis import state_for

        (self.consumer / "design.md").write_text("Partial pages count as a page.\n")
        base = self.commit()
        state = state_for(str(self.consumer))
        state.update(task="Fix pagination", base_commit=base)
        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            prompt, _ = autoplanner.context(state, "draft_plan", self.consumer / "state.json")
        project = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])["living_context"]
        self.assertEqual("CONTEXT.md", project["documentation"]["context"])
        self.assertEqual("AGENTS.md", project["documentation"]["instructions"])
        self.assertIn("Partial pages count", project["base"]["sources"]["design.md"])
        self.assertIn("before approval", project["rule"])

    def test_root_guidance_survives_competing_nested_matches(self):
        for name in ("AGENTS.md", "Readme.md"):
            (self.consumer / name).write_text("Root rules.")
        for index in range(6):
            folder = self.consumer / f"design-review-{index}"
            folder.mkdir()
            (folder / "README.md").write_text("Example.")
        base = self.commit()
        (self.consumer / "AGENTS.md").write_text("New rules.")
        (self.consumer / "Readme.md").write_text("A" * (living_context.MAX_SYSTEM_CONTEXT_BYTES + 1))
        head = self.commit()
        state = {"workspace": str(self.consumer), "settings": {"review_only": True}, "task": "Review design"}
        linked = [{"id": "pr:org:api:77", "base_commit": base, "head_commit": head}]
        data = living_context.for_stage(state, linked)
        for side, rules in (("base", "Root rules."), ("proposal", "New rules.")):
            sources = data[side]["sources"]
            self.assertEqual(rules, sources.get("AGENTS.md"))
            if side == "base":
                self.assertEqual("Root rules.", sources.get("Readme.md"))
            else:
                self.assertNotIn("Readme.md", sources)
                self.assertEqual("Readme.md", data[side]["other_sources"][0])
            self.assertEqual(4, len(sources))
            self.assertIn("design-review-0/README.md", sources)

    def test_long_discovered_documents_are_marked_for_full_inspection(self):
        (self.consumer / "design.md").write_text("Background. " * 200 + "The retry limit is three.\n")
        for number in range(6):
            (self.consumer / f"notes-{number}.md").write_text("Other project guidance.\n")
        base = self.commit()
        data = living_context.for_stage({"workspace": str(self.consumer), "base_commit": base, "task": "retry"})
        self.assertIn("design.md", data["base"]["truncated"])
        self.assertNotIn("retry limit", data["base"]["sources"]["design.md"])
        self.assertTrue(data["base"]["other_sources"])

    def test_unsafe_context_at_the_base_revision_is_reported(self):
        (self.consumer / "CONTEXT.md").symlink_to(self.primary / "secret")
        (self.consumer / "SYSTEM.md").write_bytes(b"x" * (living_context.MAX_SYSTEM_CONTEXT_BYTES + 1))
        base = self.commit()
        state = {"workspace": str(self.consumer), "base_commit": base, "task": "fix"}
        self.assertCountEqual(["CONTEXT.md", "SYSTEM.md"], living_context.for_stage(state)["base"]["unavailable"])

    def test_compare_exact_pr_revisions_even_if_working_copy_lacks_the_old_decision(self):
        docs = self.consumer / "docs"
        docs.mkdir()
        (docs / "CONTEXT.md").write_text("Three retries only.")
        (docs / "SYSTEM.md").write_text("Only the worker retries.")
        base = self.commit()
        (docs / "CONTEXT.md").unlink()
        (docs / "SYSTEM.md").unlink()
        (self.consumer / "CONTEXT.md").write_text("PR claims approval for eight.")
        head = self.commit()
        (self.consumer / "CONTEXT.md").write_text("Unrelated local edits")
        state = {"workspace": str(self.consumer), "base_commit": head, "settings": {"review_only": True}}
        linked = [{"id": "pr:org:api:77", "base_commit": base, "head_commit": head}]
        data = living_context.for_stage(state, linked)
        self.assertEqual(base, data["base"]["revision"])
        self.assertEqual("Three retries only.", data["base"]["sources"]["docs/CONTEXT.md"])
        self.assertEqual("Only the worker retries.", data["base"]["sources"]["docs/SYSTEM.md"])
        self.assertEqual(head, data["proposal"]["revision"])
        self.assertIn("eight", data["proposal"]["sources"]["CONTEXT.md"])
        self.assertNotIn("Unrelated local edits", str(data))
        for mode in ("verify", "simplify"):
            text = living_context.prompt_block(self.consumer, mode=mode, base=base)
            self.assertIn("Three retries only.", text)
            self.assertIn("Unrelated local edits", text)

    def test_unsafe_existing_files_are_gaps_never_creation_targets(self):
        (self.consumer / "CONTEXT.md").symlink_to(self.primary / "secret")
        (self.consumer / "AGENTS.md").write_bytes(b"\xff")
        (self.consumer / "SYSTEM.md").write_bytes(b"x" * (living_context.MAX_SYSTEM_CONTEXT_BYTES + 1))
        data = living_context.for_stage({"workspace": str(self.consumer), "task": "fix"})
        self.assertCountEqual(data["unavailable"], ["CONTEXT.md", "SYSTEM.md", "AGENTS.md"])
        self.assertFalse(data.get("documentation"))

    def test_external_context_and_cache_reject_symlink_components(self):
        self._write_catalog(self.primary, self.consumer)
        real = self.primary / "real"
        real.mkdir()
        (real / "SYSTEM.md").write_text("The worker owns retries.\n")
        (self.primary / "alias").symlink_to(real, target_is_directory=True)
        settings = self.consumer / ".autocode"
        settings.mkdir()
        (settings / "config.toml").write_text('system-context = "../primary-repo/alias/SYSTEM.md"\n')
        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            self.assertIsNone(living_context.resolve_system_context(self.consumer))
            (settings / "config.toml").write_text('system-context = "../primary-repo/real/SYSTEM.md"\n')
            outside = self.base / "outside-cache"
            outside.mkdir()
            (outside / "system-context.md").write_text("Do not overwrite.\n")
            (settings / "cache").symlink_to(outside, target_is_directory=True)
            state = {"workspace": str(self.consumer)}
            living_context.install(state, self.consumer)
            self.assertNotIn("private_source_exceptions", state)
            self.assertEqual("Do not overwrite.\n", (outside / "system-context.md").read_text())
            local = self.consumer / "local"
            local.mkdir()
            (local / "SYSTEM.md").write_text("The worker owns retries.\n")
            (self.consumer / "local-alias").symlink_to(local, target_is_directory=True)
            (settings / "config.toml").write_text('system-context = "local-alias/SYSTEM.md"\n')
            self.assertIsNone(living_context.resolve_system_context(self.consumer))

    def test_a_changed_external_system_is_not_substituted_for_the_pinned_one(self):
        self._write_catalog(self.primary, self.consumer)
        original = self.primary / "SYSTEM.md"
        original.write_text("The worker owns retries.\n")
        settings = self.consumer / ".autocode"
        settings.mkdir()
        (settings / "config.toml").write_text('system-context = "../primary-repo/SYSTEM.md"\n')
        state = {"workspace": str(self.consumer), "task": "Review retries"}
        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            living_context.install(state, self.consumer)
            cache = settings / "cache/system-context.md"
            cache.write_text("Replaced cache.\n")
            original.write_text("The API owns retries.\n")
            data = living_context.for_stage(state)
            self.assertNotIn("system_context", data)
            self.assertIn("system-context", data["unavailable"])
            self.assertEqual("Replaced cache.\n", cache.read_text())

    def test_pr_context_reports_unavailable_revisions_and_keeps_a_pinned_system(self):
        self._write_catalog(self.primary, self.consumer)
        (self.primary / "SYSTEM.md").write_text("Only the worker retries.\n")
        settings = self.consumer / ".autocode"
        settings.mkdir()
        (settings / "config.toml").write_text('system-context = "../primary-repo/SYSTEM.md"\n')
        (self.consumer / "design.md").write_text("Retries are bounded.\n")
        base = self.commit()
        state = {"workspace": str(self.consumer), "settings": {"review_only": True}}
        with patch.dict(os.environ, {"AUTOCODE_HOME": str(self.autocode_home)}):
            living_context.install(state, self.consumer)
            linked = [{"id": "pr:acme:api:7", "base_commit": base, "head_commit": "f" * 40}]
            data = living_context.for_stage(state, linked)
            self.assertEqual(["f" * 40], data["proposal"]["unavailable"])
            self.assertIn("Only the worker retries", data["system_context"]["text"])
            missing = living_context.for_stage(state, [{"id": "pr:acme:api:7"}])
            self.assertCountEqual(["base_commit", "head_commit"], missing["unavailable"])
            multiple = living_context.for_stage(state, linked + [{"id": "pr:acme:api:8"}])
            self.assertIn("Identify the intended PR", multiple["unavailable"][0])
            (settings / "cache/system-context.md").write_text("Changed cache.\n")
            (self.primary / "SYSTEM.md").write_text("Changed source.\n")
            self.assertIn("system-context", living_context.for_stage(state, linked)["unavailable"])

    def test_unreadable_agent_instructions_are_preserved(self):
        (self.consumer / "AGENTS.md").write_bytes(b"\xff")
        state = {"workspace": str(self.consumer), "task": "Fix retry"}
        result = living_context.for_stage(state)
        self.assertIn("AGENTS.md", result["unavailable"])
        self.assertNotIn("instructions", result["documentation"])
        self.assertEqual(b"\xff", (self.consumer / "AGENTS.md").read_bytes())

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
