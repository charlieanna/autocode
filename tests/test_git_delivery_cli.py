"""Real CLI delivery through the public task-run interface; scripted provider only."""

import subprocess
import unittest
from pathlib import Path

import autocode_taskrun as taskrun
import autocode_util as util

from . import test_chat_cli as chat_cli
from .test_taskrun import BRIEF, FIXTURE_OPTIONS, HERE


class GitDeliveryCLI(unittest.TestCase):
    setUp = chat_cli.ChatCliTests.setUp

    def test_approved_atomic_delivery_finishes_only_after_verifying_the_commit(self):
        self.check_delivery(builder_commits=False)

    def test_builder_commit_finishes_without_an_operator_git_reset_or_resume_loop(self):
        self.check_delivery(builder_commits=True)

    def test_approved_superseded_staged_deletion_delivers_and_runs_final_review(self):
        self.check_delivery(builder_commits=False, superseded_staged_deletion=True)

    def check_delivery(self, *, builder_commits, superseded_staged_deletion=False):
        for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.test")):
            subprocess.run(["git", "-C", str(self.workspace), "config", key, value], check=True)
        (self.workspace / ".gitignore").write_text(".autocode/\n")
        if superseded_staged_deletion:
            (self.workspace / "greet.py").write_text('def greet(name: str) -> str:\n    return f"Hi, {name}"\n')
            (self.workspace / "test_legacy_greet.py").write_text(
                "import unittest\nfrom greet import greet\n\n"
                "class LegacyGreet(unittest.TestCase):\n"
                "    def test_legacy_greeting(self):\n"
                '        self.assertEqual(greet("Ada"), "Hi, Ada")\n'
            )
            (self.workspace / "test_keep.py").write_text(
                "import unittest\n\nclass Keep(unittest.TestCase):\n    def test_keep(self):\n        self.assertTrue(True)\n"
            )
            (self.workspace / "README.md").write_text("# Old Greeting CLI\n")
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.workspace),
                    "add",
                    ".gitignore",
                    "greet.py",
                    "test_legacy_greet.py",
                    "test_keep.py",
                    "README.md",
                ],
                check=True,
            )
        else:
            subprocess.run(["git", "-C", str(self.workspace), "add", ".gitignore"], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "commit", "-qm", "Ignore runner metadata"], check=True)
        base = subprocess.check_output(["git", "-C", str(self.workspace), "rev-parse", "HEAD"], text=True).strip()
        provider = Path(self.env["PATH"].split(":")[0]) / "codex"
        script = (
            (HERE / "live_fixture_provider.py")
            .read_text()
            .replace("def _contract() -> dict:", "def _original_contract() -> dict:")
        )
        superseded_patch = (
            '    plan["acceptance_criteria"][0]["supersedes"] = [{"file": "test_legacy_greet.py", "test": "test_legacy_greeting"}]\n'
            '    plan["milestones"][0]["affected_paths"] = ["greet.py", "test_greet.py", "test_legacy_greet.py", "README.md"]\n'
            if superseded_staged_deletion
            else ""
        )
        script = script.replace(
            "def _criteria(",
            f"""def _contract():
    plan = _original_contract()
    plan["git_delivery"] = {{"kind": "atomic_commit", "message": "Deliver greeting CLI"}}
    plan["acceptance_criteria"][0]["verification_method"] = "test: test_greet"
{superseded_patch}    return plan


def _criteria(""",
        )
        if superseded_staged_deletion:
            script = script.replace(
                '"affected_paths": ["greet.py", "test_greet.py", "README.md"]',
                '"affected_paths": ["greet.py", "test_greet.py", "test_legacy_greet.py", "README.md"]',
            )
        script = script.replace(
            '    elif stage in ("tester", "review_checkpoint"):',
            '    elif stage in ("tester", "review_checkpoint"):\n        if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == '
            + repr(base)
            + ':\n            raise RuntimeError("Delivery criterion cannot pass before the controller commit")',
        )
        self.assertIn("Delivery criterion cannot pass", script)
        if builder_commits:
            script = script.replace(
                "        changed = _write_files()",
                "        changed = _write_files()\n"
                '        subprocess.run(["git", "add", "greet.py", "test_greet.py", "README.md"], check=True)\n'
                '        subprocess.run(["git", "commit", "-qm", "Builder committed its own change"], check=True)',
            )
        elif superseded_staged_deletion:
            script = script.replace(
                "        changed = _write_files()",
                "        changed = _write_files()\n"
                '        if Path("test_legacy_greet.py").exists():\n'
                '            subprocess.run(["git", "rm", "test_legacy_greet.py"], check=True)\n'
                '        subprocess.run(["git", "add", "-N", "test_greet.py"], check=True)\n'
                '        changed = [*changed, "test_legacy_greet.py"]',
            )
        provider.write_text(script)
        run = taskrun.TaskRun.start(
            self.workspace, BRIEF, options=(*FIXTURE_OPTIONS, "--no-adaptive-planning"), env=self.env, timeout=300
        )
        plan = run.status()
        self.assertTrue("displayed_plan" in plan, {k: plan.get(k) for k in ("status", "stop_reason", "needs")})
        self.assertEqual("atomic_commit", plan["displayed_plan"]["git_delivery"]["kind"])
        run.approve_plan(plan["needs"]["token"])
        finished = run.advance_until_input()
        self.assertEqual("TASK_COMPLETE", finished["status"], finished.get("stop_reason"))
        head = subprocess.check_output(["git", "-C", str(self.workspace), "rev-parse", "HEAD"], text=True).strip()
        self.assertNotEqual(base, head)
        self.assertEqual(
            "Deliver greeting CLI",
            subprocess.check_output(["git", "-C", str(self.workspace), "log", "-1", "--format=%s"], text=True).strip(),
        )
        self.assertEqual(
            "1",
            subprocess.check_output(
                ["git", "-C", str(self.workspace), "rev-list", "--count", base + "..HEAD"], text=True
            ).strip(),
        )
        self.assertEqual(
            "", subprocess.check_output(["git", "-C", str(self.workspace), "status", "--porcelain"], text=True).strip()
        )
        if superseded_staged_deletion:
            self.assertEqual(
                {"D\ttest_legacy_greet.py", "A\ttest_greet.py", "M\tgreet.py", "M\tREADME.md"},
                set(
                    subprocess.check_output(
                        [
                            "git",
                            "-C",
                            str(self.workspace),
                            "diff-tree",
                            "--no-commit-id",
                            "--name-status",
                            "--no-renames",
                            "-r",
                            "HEAD",
                        ],
                        text=True,
                    ).splitlines()
                ),
            )
            state = util.read(Path(finished["run_dir"]) / "state.json")
            reviewed_stages = [
                row["stage"]
                for row in state.get("stages", [])
                if row.get("stage") in ("tester", "review_completion") and not row.get("rejected")
            ]
            self.assertIn("tester", reviewed_stages)
            self.assertIn("review_completion", reviewed_stages)
        self.assertTrue(finished["done"])
        self.assertEqual("follow_up", finished["chat"]["input"]["kind"])
        # Evidence must be current on the actual committed HEAD, rather than the
        # earlier pre-commit source revision that originally passed review.
        report = run.evidence_report()
        self.assertEqual("current", report["availability"], report)
        self.assertEqual(util.snapshot(self.workspace)["revision"], report["document"]["revision"]["source_revision"])
