"""Pre-approval plan consistency, install-boundary, and package.json script checks (#4418)."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_goal_lifecycle as lifecycle
import autocode_plan_consistency as plan_consistency
import autocode_report_check as report_check
import goal_fixtures


def _base_state(workspace: Path, *, task: str = "Fix formatting in src/index.ts") -> dict:
    return {
        "version": 3,
        "task_id": "t-4418",
        "task": task,
        "workspace": str(workspace),
        "status": "RUNNING",
        "phase": "DISCOVERING",
        "workflow": {"kind": "bugfix", "source": "user", "clarity": "clear"},
        "settings": {"joint_planning": True, "fast_lane": True, "review_routing": "combined"},
        "answers": {},
        "user_events": [{"id": "task", "kind": "task", "actor": "user_cli", "text": task}],
        "brief_feedback": [],
    }


def _plan_body(workspace: Path) -> dict:
    body = copy.deepcopy(goal_fixtures.body())
    body["open_blocking_questions"] = []
    paths = ["src/index.ts", "tests/index.test.ts"]
    body["milestones"][0]["affected_paths"] = list(paths)
    body["initial_task"] = {
        "kind": "implement",
        "milestone_id": body["milestones"][0]["id"],
        "objective": body["milestones"][0]["objective"],
        "requirements": ["Fix formatting"],
        "acceptance_criteria": [row["id"] for row in body["acceptance_criteria"]],
        "validation_plan": [body["acceptance_criteria"][0]["verification_method"]],
        "affected_paths": list(paths),
    }
    return body


class PlanConsistencyTests(unittest.TestCase):
    def test_self_granted_install_is_refused_while_negated_prohibition_passes_and_user_grant_allows_it(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "src").mkdir()
            (workspace / "src" / "index.ts").write_text("export const x = 1;\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "index.test.ts").write_text("")
            state = _base_state(workspace)

            # Negated clauses pass cleanly.
            prohibited = _plan_body(workspace)
            prohibited["permission_boundaries"] = ["Nothing may be installed: npm install is forbidden"]
            prohibited["constraints"] = ["Do not run pip install or uv sync during build"]
            self.assertEqual([], plan_consistency.faults(prohibited, workspace=workspace))

            # Self-granted install in permission_boundaries is refused in both install_draft and report-check.
            self_granted = _plan_body(workspace)
            self_granted["permission_boundaries"] = ["Builder may run npm install to populate node_modules"]
            with self.assertRaisesRegex(ValueError, "grants `npm install` without user permission"):
                lifecycle.install_draft(state, self_granted, origin="planner_draft", queue_human=False)
            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            errs = report_check.check_report(json.dumps({"contract": self_granted}), spec=spec)
            self.assertTrue(any("grants `npm install` without user permission" in err for err in errs), errs)

            # Explicit user authorization in task or saved answer permits installation.
            authorized_state = _base_state(workspace, task="Run npm install and fix src/index.ts")
            lifecycle.validate_body(authorized_state, self_granted, origin="planner_draft")

    def test_internal_command_viability_contradiction_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "src").mkdir()
            (workspace / "src" / "index.ts").write_text("export const x = 1;\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "index.test.ts").write_text("")
            state = _base_state(workspace)
            contradicted = _plan_body(workspace)
            contradicted["required_behaviors"] = ["`npm test` (tsc -p . --noEmit && vitest run) passes"]
            contradicted["acceptance_criteria"][0]["criterion"] = (
                "When node_modules is absent and `npm test` cannot run, fallback check runs."
            )
            with self.assertRaisesRegex(ValueError, "contradicts itself on `npm test`"):
                lifecycle.install_draft(state, contradicted, origin="planner_draft", queue_human=False)
            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            errs = report_check.check_report(json.dumps({"contract": contradicted}), spec=spec)
            self.assertTrue(any("contradicts itself on `npm test`" in err for err in errs), errs)

    def test_package_json_script_missing_binaries_is_refused_unless_in_node_modules_or_affected_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "src").mkdir()
            (workspace / "src" / "index.ts").write_text("export const x = 1;\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "index.test.ts").write_text("")
            (workspace / "package.json").write_text(
                json.dumps(
                    {
                        "name": "demo",
                        "scripts": {
                            "test": "nonexistent_tsc_4418 -p . --noEmit && nonexistent_vitest_4418 run",
                        },
                    }
                )
            )
            state = _base_state(workspace)
            planned = _plan_body(workspace)
            planned["acceptance_criteria"][0]["verification_method"] = "run `npm test`"
            planned["initial_task"]["validation_plan"] = ["run `npm test`"]

            with mock.patch("autocode_plan_test_suite.check", return_value=None):
                with self.assertRaisesRegex(ValueError, "nonexistent_tsc_4418.*not installed"):
                    lifecycle.validate_body(state, planned, origin="planner_draft")

            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            errs = report_check.check_report(json.dumps({"contract": planned}), spec=spec)
            self.assertTrue(any("nonexistent_tsc_4418" in err for err in errs), errs)

            # Installing executables in node_modules/.bin satisfies the pre-approval check.
            bin_dir = workspace / "node_modules" / ".bin"
            bin_dir.mkdir(parents=True)
            for name in ("nonexistent_tsc_4418", "nonexistent_vitest_4418"):
                exe = bin_dir / name
                exe.write_text("#!/bin/sh\nexit 0\n")
                os.chmod(exe, 0o755)
            self.assertEqual([], plan_consistency.faults(planned, workspace=workspace))


if __name__ == "__main__":
    unittest.main()
