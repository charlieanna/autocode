"""Regression tests for read-only source-only discussions and pre-approval literal paths (#4240)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import autocode_discussion_scope as discussion_scope
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_report_check as report_check
import autocode_requirements_answer as requirements_answer
import autocode_source_scope as source_scope
import goal_fixtures


def _base_state(
    workspace: Path, *, kind: str = "discuss", task: str = "Why does app/cache.py stay in-process?"
) -> dict:
    return {
        "task_id": "t-4240",
        "task": task,
        "workspace": str(workspace),
        "status": "RUNNING",
        "phase": "DISCOVERING",
        "workflow": {"kind": kind, "source": "user"},
        "settings": {
            "joint_planning": True,
            "milestone_checkpoints": {"enabled": True},
        },
        "answers": {},
        "user_events": [{"id": "task", "kind": "task", "text": task}],
        "brief_feedback": [],
        "stages": [],
        "contract_history": [],
    }


def _plan_body(*, affected_paths: list[str], initial_kind: str = "validate") -> dict:
    body = copy.deepcopy(goal_fixtures.body())
    for milestone in body["milestones"]:
        milestone["affected_paths"] = list(affected_paths)
    milestone_id = body["milestones"][0]["id"]
    criterion_ids = [row["id"] for row in body["acceptance_criteria"]]
    body["initial_task"] = {
        "kind": initial_kind,
        "milestone_id": milestone_id,
        "objective": "Verify the discussion scope",
        "requirements": ["Answer from verified source evidence"],
        "acceptance_criteria": criterion_ids,
        "validation_plan": ["Inspect cited files read-only"],
        "affected_paths": list(affected_paths),
    }
    return body


class LiteralPathPreApprovalTests(unittest.TestCase):
    def test_wildcard_and_non_literal_affected_paths_rejected_pre_approval_for_all_workflows(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            for kind in ("build", "bugfix", "discuss"):
                for bad_paths in (["tools/*.py"], ["src/**/*.go"], ["."], ["../outside.py"], [".git/config"]):
                    with self.subTest(kind=kind, bad_paths=bad_paths):
                        state = _base_state(workspace, kind=kind, task="Update app/cache.py")
                        body = _plan_body(affected_paths=[*bad_paths, "tests/test_cache.py"], initial_kind="implement")
                        with self.assertRaisesRegex(ValueError, "literal repository-relative|internal or unbounded"):
                            lifecycle.validate_body(state, body)

    def test_report_check_rejects_wildcard_affected_paths_and_wildcard_code_refs(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "cache.py").write_text("CACHE = {}\n")
            state = _base_state(workspace, kind="build", task="Update app/cache.py")
            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            body = _plan_body(affected_paths=["app/*.py"], initial_kind="implement")
            report = {"contract": body, "code_refs": ["app/*.py"]}
            errors = report_check.check_report(json.dumps(report), spec=spec)
            self.assertTrue(errors)
            self.assertTrue(any("literal repository-relative" in err for err in errors), errors)
            self.assertTrue(any("code_refs" in err for err in errors), errors)

    def test_assign_task_rejects_wildcard_decision_affected_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _base_state(workspace, kind="build", task="Update app/cache.py")
            body = _plan_body(affected_paths=["app/cache.py"], initial_kind="implement")
            state["goal_contract"] = {"task_id": "t-4240", "revision": 1, "hash": "h", "body": body}
            decision = {
                "status": "CONTINUE",
                "next_objective": "Check cache",
                "affected_paths": ["app/*.py"],
                "next_task": {
                    "kind": "implement",
                    "milestone_id": body["milestones"][0]["id"],
                    "objective": "Check cache",
                    "requirements": ["Update cache"],
                    "acceptance_criteria": [body["acceptance_criteria"][0]["id"]],
                    "validation_plan": ["Run tests"],
                },
            }
            with self.assertRaisesRegex(ValueError, "literal repository-relative"):
                lifecycle.assign_task(state, decision, "rev-1")


class ReadOnlyDiscussionScopeTests(unittest.TestCase):
    def test_requests_workspace_write_distinguishes_file_writing_from_source_only_discussions(self):
        self.assertTrue(
            discussion_scope.requests_workspace_write(
                ["Look at how the service runs and write docs/decisions/metadata-cache.json as JSON."]
            )
        )
        self.assertTrue(
            discussion_scope.requests_workspace_write(
                ["Don't change code; write what you find to docs/notes/caches.json."]
            )
        )
        self.assertTrue(discussion_scope.requests_workspace_write(["Write notes/dk.md"]))
        # Regression: an earlier relative-clause negation ("cannot find") must not mask a later write directive.
        self.assertTrue(
            discussion_scope.requests_workspace_write(
                [
                    "Should the metadata cache in app/metadata.py stay in-process, or move to a shared file-backed "
                    "cache on the host? I want the analysis, not code: look at how the service actually runs and what "
                    "the upstream allows, ask me only for facts you cannot find in the repository and that would "
                    "change the answer, and write docs/decisions/metadata-cache.json as JSON."
                ]
            )
        )
        self.assertTrue(
            discussion_scope.requests_workspace_write(
                ["Ask me for facts you cannot find in the repository and write docs/decisions/metadata-cache.json."]
            )
        )
        self.assertTrue(
            discussion_scope.requests_workspace_write(
                ["Do not write code; the only file you write is review/design-review.json."]
            )
        )
        self.assertTrue(
            discussion_scope.requests_workspace_write(["Can you analyze app/metadata.py and write docs/notes.json?"])
        )
        self.assertFalse(
            discussion_scope.requests_workspace_write(
                ["Why does app/metadata.py keep its cache in-process rather than in a shared file?"]
            )
        )
        self.assertFalse(
            discussion_scope.requests_workspace_write(["Should we update app/metadata.py or keep it in-process?"])
        )
        self.assertFalse(
            discussion_scope.requests_workspace_write(
                ["Explain whether to update app/metadata.py or keep it in-process."]
            )
        )
        self.assertFalse(
            discussion_scope.requests_workspace_write(
                ["Inspect tools/auth.py and explain how refresh works. Don't change app/metadata.py or write notes.md."]
            )
        )
        self.assertFalse(
            discussion_scope.requests_workspace_write(["Don't change a.py, edit b.py, or write notes.md."])
        )
        self.assertFalse(
            discussion_scope.requests_workspace_write(
                ["Explain how app/cache.py writes entries to disk without modifying files."]
            )
        )

    def test_source_files_marked_editable_rejected_for_readonly_discussion_pre_approval_and_in_report_check(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "cache.py").write_text("CACHE = {}\n")
            state = _base_state(workspace, kind="discuss", task="Why does app/cache.py stay in-process?")
            self.assertTrue(discussion_scope.is_read_only_discussion(state))

            editable_body = _plan_body(affected_paths=["app/cache.py"], initial_kind="validate")
            with self.assertRaisesRegex(ValueError, "empty change set"):
                lifecycle.validate_body(state, editable_body)

            implement_body = _plan_body(affected_paths=[], initial_kind="implement")
            with self.assertRaisesRegex(ValueError, "cannot assign an implement task"):
                lifecycle.validate_body(state, implement_body)

            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            self.assertTrue(spec["read_only_discussion"])
            errors = report_check.check_report(json.dumps({"contract": editable_body}), spec=spec)
            self.assertTrue(errors)
            self.assertTrue(any("empty change set" in err for err in errors), errors)

            # Valid read-only discussion contract with empty change set and validate task passes.
            clean_body = _plan_body(affected_paths=[], initial_kind="validate")
            lifecycle.validate_body(state, clean_body)
            self.assertEqual([], source_scope.declared_paths(clean_body))

    def test_file_writing_discussion_still_allows_deliverable_path_and_requires_goal_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "metadata.py").write_text("CACHE = {}\n")
            state = _base_state(
                workspace,
                kind="discuss",
                task="Analyze app/metadata.py and write docs/decisions/metadata-cache.json.",
            )
            state["settings"]["joint_planning"] = False
            self.assertFalse(discussion_scope.is_read_only_discussion(state))
            body = _plan_body(affected_paths=["docs/decisions/metadata-cache.json"], initial_kind="implement")
            report_path = workspace / "draft.json"
            report_path.write_text(
                json.dumps({"contract": body, "code_refs": ["app/metadata.py"], "summary": "Write decision file."})
            )
            lifecycle.install_draft(
                state,
                body,
                origin="planner_draft",
                record={"stage": "draft_plan", "output": str(report_path)},
            )
            self.assertEqual("goal_approval", (state.get(goals.RESOLVER_PROPOSAL_KEY) or {}).get("scope"))
            self.assertEqual("AWAITING_GOAL_APPROVAL", (state.get(goals.RESOLVER_PROPOSAL_KEY) or {}).get("status"))
            self.assertNotEqual("TASK_COMPLETE", state["status"])
            self.assertNotIn("answer", state)

    def test_fully_evidenced_readonly_discussion_finishes_without_change_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "cache.py").write_text("CACHE = {}\n")
            state = _base_state(workspace, kind="discuss", task="Why does app/cache.py keep its cache in-process?")
            body = _plan_body(affected_paths=[], initial_kind="validate")
            report_path = workspace / "draft.json"
            report_path.write_text(
                json.dumps(
                    {
                        "contract": body,
                        "code_refs": ["app/cache.py:1"],
                        "summary": "app/cache.py keeps a module-level dict CACHE so reads avoid disk I/O.",
                    }
                )
            )
            lifecycle.install_draft(
                state,
                body,
                origin="planner_draft",
                record={"stage": "draft_plan", "output": str(report_path)},
            )
            self.assertEqual("TASK_COMPLETE", state["status"])
            self.assertIn("answer", state)
            self.assertIn("module-level dict CACHE", state["answer"]["answer"])
            self.assertEqual(["app/cache.py:1"], [row["source"] for row in state["answer"]["evidence"]])
            self.assertEqual("draft_plan", state["answer"]["answered_by"])

    def test_readonly_discussion_without_verified_workspace_evidence_does_not_skip_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            state = _base_state(workspace, kind="discuss", task="Why does app/cache.py keep its cache in-process?")
            state["settings"]["joint_planning"] = False
            body = _plan_body(affected_paths=[], initial_kind="validate")
            report_path = workspace / "draft.json"
            report_path.write_text(
                json.dumps({"contract": body, "code_refs": ["app/missing.py"], "summary": "Unverified claim."})
            )
            lifecycle.install_draft(
                state,
                body,
                origin="planner_draft",
                record={"stage": "draft_plan", "output": str(report_path)},
            )
            self.assertEqual("goal_approval", (state.get(goals.RESOLVER_PROPOSAL_KEY) or {}).get("scope"))
            self.assertEqual("AWAITING_GOAL_APPROVAL", (state.get(goals.RESOLVER_PROPOSAL_KEY) or {}).get("status"))
            self.assertNotEqual("TASK_COMPLETE", state["status"])
            self.assertNotIn("answer", state)

    def test_file_changing_workflows_always_keep_plan_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "cache.py").write_text("CACHE = {}\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "test_cache.py").write_text("import unittest\n")
            for kind in ("build", "bugfix", "design", "review"):
                with self.subTest(kind=kind):
                    state = _base_state(workspace, kind=kind, task="Fix app/cache.py")
                    state["settings"]["joint_planning"] = False
                    body = _plan_body(affected_paths=["app/cache.py", "tests/test_cache.py"], initial_kind="implement")
                    report_path = workspace / f"{kind}-draft.json"
                    report_path.write_text(
                        json.dumps({"contract": body, "code_refs": ["app/cache.py"], "summary": "Plan ready."})
                    )
                    lifecycle.install_draft(
                        state,
                        body,
                        origin="planner_draft",
                        record={"stage": "draft_plan", "output": str(report_path)},
                    )
                    self.assertEqual("goal_approval", (state.get(goals.RESOLVER_PROPOSAL_KEY) or {}).get("scope"))
                    self.assertEqual(
                        "AWAITING_GOAL_APPROVAL", (state.get(goals.RESOLVER_PROPOSAL_KEY) or {}).get("status")
                    )
                    self.assertNotEqual("TASK_COMPLETE", state["status"])
                    self.assertNotIn("answer", state)

    def test_requirements_answers_itself_for_evidenced_readonly_discussion_with_readonly_behaviors(self):
        readonly_report = {
            "job": "discuss",
            "required_behaviors": ["Explain whether app/cache.py keeps state in-process with file:line citations"],
            "acceptance_tests": ["Cite verified lines in app/cache.py without editing files"],
            "findings": [
                {
                    "requirement_ids": ["R1"],
                    "kind": "finding",
                    "statement": "app/cache.py stores CACHE in-process on line 1.",
                    "evidence": ["app/cache.py:1"],
                    "would_settle": "",
                }
            ],
            "open_questions": [],
        }
        self.assertTrue(requirements_answer.answers_itself(readonly_report, known_kind="discuss", answered={}))

        file_writing_report = {
            **readonly_report,
            "required_behaviors": ["Write docs/decisions/metadata-cache.json with the recommendation"],
        }
        self.assertFalse(requirements_answer.answers_itself(file_writing_report, known_kind="discuss", answered={}))


if __name__ == "__main__":
    unittest.main()
