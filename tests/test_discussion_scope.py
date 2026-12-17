"""Regression tests for read-only source-only discussions and pre-approval literal paths (#4240)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocode_completion_result as completion_result
import autocode_conversation as conversation
import autocode_discussion_scope as discussion_scope
import autocode_follow_up as follow_up
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_report_check as report_check
import autocode_requirements_answer as requirements_answer
import autocode_requirements_chat as requirements_chat
import autocode_requirements_faults as requirements_faults
import autocode_requirements_handoff as requirements_handoff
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

    def test_write_targets_do_not_depend_on_how_the_artifact_is_described(self):
        for task in (
            "Write a short report to docs/cache.md.",
            "Save your recommendation to `docs/cache.md`.",
            "Record the most important trade-offs in 'decisions/overview.adoc'.",
            "Explain how to update app/cache.py and save a brief rationale as notes.md.",
            "Explain whether to update app/cache.py and save summary to docs/note.md.",
            "Write a one-page summary of app/cache.py to docs/summary.md.",
            "Save the pros and cons to the file docs/notes.json.",
            "Write report docs/summary.md.",
        ):
            with self.subTest(task=task):
                self.assertTrue(discussion_scope.requests_workspace_write([task]))
        for task in (
            "Explain how to update app/cache.py.",
            "Describe how to write a short report to docs/cache.md.",
            "Do not save your recommendation to docs/cache.md.",
            "Write a reply about app/cache.py in chat.",
            "Explain the update in app/cache.py.",
            "Should we save your recommendation to docs/cache.md?",
        ):
            with self.subTest(task=task):
                self.assertFalse(discussion_scope.requests_workspace_write([task]))

    def test_requested_files_are_current_literal_destinations_without_source_references(self):
        self.assertEqual(
            {"notes.md", "docs/findings.json"},
            discussion_scope.requested_files(
                [
                    "Explain how to edit app/cache.py and save your recommendation to ./notes.md.",
                    "Write a report about app/cache.py to `docs/findings.json`.",
                ]
            ),
        )
        self.assertEqual(set(), discussion_scope.requested_files(["Write notes.md.", "No file changes."]))
        self.assertEqual({"audit.jsonl"}, discussion_scope.requested_files(["Save a short audit to audit.jsonl."]))

    def test_missing_file_refusal_is_turn_and_workflow_scoped(self):
        state = _base_state(Path.cwd(), task="Write notes.md.")
        self.assertIn("notes.md", discussion_scope.output_refusal(state, {"files": {}}))
        state["workflow"]["kind"] = "build"
        self.assertFalse(discussion_scope.output_refusal(state, {"files": {}}))
        state["workflow"]["kind"] = "discuss"
        state["turns"] = [{"say": "Explain how to update notes.md."}]
        self.assertFalse(discussion_scope.output_refusal(state, {"files": {}}))

    def test_named_output_directory_accepts_a_file_below_it_only(self):
        state = _base_state(Path.cwd(), task="Write a short report under docs/.")
        current = {"files": {"docs-other/findings.md": "a" * 64}}
        self.assertIn("docs/", discussion_scope.output_refusal(state, current))
        current["files"]["docs/notes/findings.md"] = "a" * 64
        self.assertFalse(discussion_scope.output_refusal(state, current))

    def test_question_about_a_dotted_symbol_does_not_require_a_file(self):
        for task in (
            "Explain why we update sys.path.",
            "How should I update cache.strategy?",
            "Describe how we update sys.path.",
        ):
            with self.subTest(task=task):
                self.assertFalse(discussion_scope.requests_workspace_write([task]))
                self.assertFalse(discussion_scope.output_refusal(_base_state(Path.cwd(), task=task), {"files": {}}))

    def test_missing_output_goes_back_for_rework_with_the_existing_bound(self):
        for stage in ("review_completion", "review_checkpoint"):
            with self.subTest(stage=stage):
                state = _base_state(Path.cwd(), task="Write a short report to notes.md.")
                state["version"] = 3
                current = {"revision": "verified", "files": {}}
                record = {"stage": stage}
                sent = completion_result._send_back_unproven(state, current, record, mock.Mock())
                self.assertEqual(("RUNNING", stage), (sent["status"], sent["next_stage"]))
                self.assertIn("notes.md", sent["stop_reason"])
                self.assertIn("REWORK", sent["stop_reason"])
                again = completion_result._send_back_unproven(state, current, record, mock.Mock())
                self.assertEqual("PAUSED_COMPLETION_REVIEW", again["status"])
                self.assertIn("notes.md", again["stop_reason"])

    def test_explicit_no_file_edits_beats_an_edit_in_the_requirements_report(self):
        report = {"required_behaviors": ["Update app/cache.py."], "acceptance_tests": ["Write app/test.py."]}
        for constraint in ("Do not change any files.", "Don't edit files.", "No file changes."):
            with self.subTest(constraint=constraint):
                task = f"Explain how to update app/cache.py and edit app/config.py. {constraint}"
                self.assertFalse(discussion_scope.discussion_requests_write(report, user_texts=[task]))
                state = _base_state(Path.cwd(), task=task)
                state["requirements_handoff"] = {"report": report}
                with self.assertRaisesRegex(ValueError, "empty change set"):
                    lifecycle.validate_body(
                        state, _plan_body(affected_paths=["app/cache.py"], initial_kind="implement")
                    )

    def test_an_explicit_output_exception_does_not_become_a_blanket_file_ban(self):
        task = "Do not edit any files except docs/cache.md. Write a short report to docs/cache.md."
        self.assertTrue(discussion_scope.discussion_requests_write({}, user_texts=[task]))

    def test_evidenced_handoff_preserves_user_requested_file_or_explanation_only(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "cache.py").write_text("CACHE = {}\n")
            for task, write in (
                ("Explain cache.py and write a short report to docs/cache.md.", True),
                ("Explain cache.py and save your recommendation to docs/cache.md.", True),
                ("Explain how to update cache.py. Do not change any files.", False),
            ):
                with self.subTest(task=task):
                    state = _base_state(workspace, kind=None, task=task)
                    state["workflow"] = {"kind": None, "then": "draft_plan"}
                    report = {
                        "job": "discuss",
                        "summary": "The cache lives in process.",
                        "intended_outcome": task,
                        "required_behaviors": [],
                        "constraints": [],
                        "acceptance_tests": [],
                        "source_refs": ["cache.py:1", "task"],
                        "proposed_assumptions": [],
                        "open_questions": [],
                        "requirements": [{"id": "R1", "text": task, "source_quote": task}],
                        "ignored_statements": [],
                        "conflicts": [],
                        "proposed_reframes": [],
                        "findings": [
                            {
                                "requirement_ids": ["R1"],
                                "kind": "finding",
                                "statement": "cache.py declares a module-level CACHE dictionary on line 1.",
                                "evidence": ["cache.py:1"],
                                "would_settle": "",
                            }
                        ],
                    }
                    requirements_handoff.accept(
                        state, report, {"output": "req.json"}, check_code_refs=mock.Mock(), queue=mock.Mock()
                    )
                    self.assertEqual("RUNNING" if write else "TASK_COMPLETE", state["status"])
                    self.assertEqual("draft_plan" if write else None, state["next_stage"])
                    self.assertEqual(not write, discussion_scope.is_read_only_discussion(state))
                    if write:
                        self.assertFalse(
                            discussion_scope.complete_evidenced_draft(state, _plan_body(affected_paths=[]))
                        )
                    else:
                        with self.assertRaisesRegex(ValueError, "empty change set"):
                            lifecycle.validate_body(
                                state, _plan_body(affected_paths=["cache.py"], initial_kind="implement")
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

    def test_file_writing_discuss_never_short_circuits_when_behaviors_and_tests_are_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "metadata.py").write_text("CACHE = {}\n")
            task = (
                "Should the metadata cache in app/metadata.py stay in-process, or move to a shared file-backed "
                "cache on the host? I want the analysis, not code: look at how the service actually runs and what "
                "the upstream allows, ask me only for facts you cannot find in the repository and that would "
                "change the answer, and write docs/decisions/metadata-cache.json as JSON."
            )
            q5 = {"id": "Q5", "question": "What staleness tolerance is acceptable?", "why": "Sets refresh interval."}
            q5_answer = {
                "kind": "answer",
                "actor": "user_cli",
                "at": "2026-12-17T08:54:25Z",
                "question_id": "Q5",
                "question": q5,
                "text": "One host serving about 40 TLDs.",
            }
            for findings in (
                [],
                [
                    {
                        "requirement_ids": ["R1"],
                        "kind": "finding",
                        "statement": "app/metadata.py uses an in-process dict.",
                        "evidence": ["app/metadata.py:1"],
                        "would_settle": "",
                    }
                ],
            ):
                for behaviors in ([], ["Analyze app/metadata.py cache behavior with citations"]):
                    with self.subTest(has_findings=bool(findings), has_behaviors=bool(behaviors)):
                        state = _base_state(workspace, kind=None, task=task)
                        state["workflow"] = {"kind": None, "then": "draft_plan"}
                        state["answers"] = {"Q5": q5_answer}
                        state["user_events"].append(q5_answer)
                        report = {
                            "summary": "Write docs/decisions/metadata-cache.json with the cache analysis.",
                            "intended_outcome": "Create docs/decisions/metadata-cache.json recommending a cache option.",
                            "required_behaviors": behaviors,
                            "constraints": ["Analysis only; no application code changes."],
                            "acceptance_tests": [],
                            "source_refs": ["app/metadata.py:1", "task"],
                            "proposed_assumptions": [],
                            "open_questions": [q5],
                            "requirements": [
                                {
                                    "id": "R1",
                                    "text": "Analyze the service without changing code and write docs/decisions/metadata-cache.json as JSON.",
                                    "source_quote": (
                                        "I want the analysis, not code: look at how the service actually runs and what "
                                        "the upstream allows, ask me only for facts you cannot find in the repository "
                                        "and that would change the answer, and write docs/decisions/metadata-cache.json "
                                        "as JSON."
                                    ),
                                }
                            ],
                            "ignored_statements": [],
                            "conflicts": [],
                            "proposed_reframes": [],
                            "job": "discuss",
                            "assistant_reply": "Summary of analysis.",
                            "findings": findings,
                        }
                        # Both report-check and admission must agree: no read-only findings demand.
                        spec = report_check.build_spec(
                            stage="requirements_gather",
                            workspace=workspace,
                            schema={"type": "object"},
                            state=state,
                        )
                        self.assertEqual(
                            [], requirements_faults.discussion_faults(report, spec[requirements_faults.SPEC_KEY])
                        )
                        self.assertEqual([], report_check.check_report(json.dumps(report), spec=spec))

                        requirements_handoff.accept(
                            state,
                            copy.deepcopy(report),
                            {"output": str(workspace / "req.json")},
                            check_code_refs=mock.Mock(),
                            queue=mock.Mock(),
                        )
                        self.assertEqual("RUNNING", state["status"])
                        self.assertEqual("PLANNING", state["phase"])
                        self.assertEqual("draft_plan", state["next_stage"])
                        self.assertEqual("discuss", state["workflow"]["kind"])
                        self.assertNotIn("answer", state)
                        self.assertFalse(discussion_scope.is_read_only_discussion(state))

    def test_file_writing_request_in_answer_or_feedback_prevents_requirements_short_circuit(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "metadata.py").write_text("CACHE = {}\n")
            for channel in ("answer", "brief_feedback"):
                with self.subTest(channel=channel):
                    state = _base_state(workspace, kind="discuss", task="Analyze app/metadata.py cache behavior.")
                    if channel == "answer":
                        ans = {"kind": "answer", "question_id": "Q1", "text": "Save the analysis to docs/notes.json."}
                        state["answers"] = {"Q1": ans}
                        state["user_events"].append(ans)
                    else:
                        fb = {
                            "kind": "brief_feedback",
                            "id": "feedback-1",
                            "actor": "user_cli",
                            "text": "Save the analysis to docs/notes.json.",
                        }
                        state["brief_feedback"] = [fb]
                        state["user_events"].append(fb)
                    report = {
                        "job": "discuss",
                        "summary": "Analyzed cache.",
                        "intended_outcome": "Save analysis to docs/notes.json.",
                        "required_behaviors": [],
                        "constraints": [],
                        "acceptance_tests": [],
                        "source_refs": ["app/metadata.py:1", "task"],
                        "proposed_assumptions": [],
                        "open_questions": [],
                        "requirements": [
                            {
                                "id": "R1",
                                "text": "Analyze app/metadata.py cache behavior.",
                                "source_quote": "Analyze app/metadata.py cache behavior.",
                            }
                        ],
                        "ignored_statements": [],
                        "conflicts": [],
                        "proposed_reframes": [],
                        "findings": [],
                    }
                    spec = report_check.build_spec(
                        stage="requirements_gather", workspace=workspace, schema={"type": "object"}, state=state
                    )
                    self.assertEqual(
                        [], requirements_faults.discussion_faults(report, spec[requirements_faults.SPEC_KEY])
                    )
                    self.assertEqual([], report_check.check_report(json.dumps(report), spec=spec))
                    state["requirements_handoff"] = {
                        "report": {
                            **report,
                            "findings": [
                                {
                                    "requirement_ids": ["R1"],
                                    "kind": "finding",
                                    "statement": "app/metadata.py stores CACHE in-process.",
                                    "evidence": ["app/metadata.py:1"],
                                    "would_settle": "",
                                }
                            ],
                        },
                        "output": str(workspace / "req.json"),
                    }
                    self.assertFalse(requirements_chat.answer_now(state, {"output": str(workspace / "req.json")}))
                    self.assertNotEqual("TASK_COMPLETE", state["status"])
                    self.assertFalse(discussion_scope.is_read_only_discussion(state))

    def test_follow_up_turn_scopes_workspace_write_detection_to_current_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "metadata.py").write_text("CACHE = {}\n")
            # Turn 1 wrote a decision file via task, answer, brief_feedback, and handoff, then completed.
            state = _base_state(
                workspace,
                kind="discuss",
                task="Analyze app/metadata.py and write docs/decisions/metadata-cache.json.",
            )
            state["settings"]["roles"] = {"requirements": {}}
            turn1_answer = {"kind": "answer", "question_id": "Q1", "text": "Also write docs/extra.md."}
            turn1_feedback = {
                "kind": "brief_feedback",
                "id": "feedback-turn1",
                "actor": "user_cli",
                "text": "Persist findings to docs/turn1-notes.md.",
            }
            state["answers"] = {"Q1": turn1_answer}
            state["brief_feedback"] = [turn1_feedback]
            state["user_events"].extend([turn1_answer, turn1_feedback])
            state["requirements_handoff"] = {
                "output": str(workspace / "req-turn1.json"),
                "report": {
                    "job": "discuss",
                    "required_behaviors": ["Write docs/decisions/metadata-cache.json"],
                    "acceptance_tests": ["docs/decisions/metadata-cache.json is valid JSON"],
                },
            }
            state["status"] = "TASK_COMPLETE"
            state["completed_at"] = "2026-12-17T08:55:00Z"

            # Turn 2 follow-up asks a pure read-only question; follow_up.accept embeds Turn 1's task as context.
            follow_up.accept(state, "Why does app/metadata.py stay in-process?", workspace, "2026-12-17T09:00:00Z")
            self.assertIn("write docs/decisions/metadata-cache.json", state["task"])
            self.assertEqual(["Why does app/metadata.py stay in-process?"], discussion_scope.user_texts(state))
            # Stale Turn 1 handoff must not trigger answer_now before Turn 2 has its own handoff.
            self.assertFalse(requirements_chat.answer_now(state, {"output": str(workspace / "req-turn1.json")}))

            # Turn 2 read-only discussion still enforces #4237 (rejects empty findings) and completes once evidenced.
            turn2_report = {
                "summary": "app/metadata.py keeps CACHE in-process.",
                "intended_outcome": "Explain why app/metadata.py keeps CACHE in-process.",
                "required_behaviors": [],
                "constraints": [],
                "acceptance_tests": [],
                "source_refs": ["app/metadata.py:1", "task"],
                "proposed_assumptions": [],
                "open_questions": [],
                "requirements": [
                    {
                        "id": "R1",
                        "text": "Explain why app/metadata.py stays in-process.",
                        "source_quote": "Why does app/metadata.py stay in-process?",
                    }
                ],
                "ignored_statements": [],
                "conflicts": [],
                "proposed_reframes": [],
                "job": "discuss",
                "assistant_reply": "app/metadata.py defines a module-level CACHE dict.",
                "findings": [],
            }
            self.assertTrue(
                requirements_faults.discussion_faults(turn2_report, requirements_faults.discussion_context(state))
            )
            evidenced_turn2 = {
                **turn2_report,
                "findings": [
                    {
                        "requirement_ids": ["R1"],
                        "kind": "finding",
                        "statement": "app/metadata.py declares a module-level CACHE dict on line 1.",
                        "evidence": ["app/metadata.py:1"],
                        "would_settle": "",
                    }
                ],
            }
            requirements_handoff.accept(
                state,
                copy.deepcopy(evidenced_turn2),
                {"output": str(workspace / "req-turn2.json")},
                check_code_refs=mock.Mock(),
                queue=mock.Mock(),
            )
            self.assertEqual("TASK_COMPLETE", state["status"])
            self.assertIn("answer", state)
            self.assertTrue(discussion_scope.is_read_only_discussion(state))

            # Turn 3 follow-up starts read-only, then Turn 3's own answer and feedback are retained and prevent short-circuit.
            follow_up.accept(state, "Explain app/metadata.py cache lifetime.", workspace, "2026-12-17T09:05:00Z")
            self.assertEqual(["Explain app/metadata.py cache lifetime."], discussion_scope.user_texts(state))
            turn3_answer = {"kind": "answer", "question_id": "Q3", "text": "Write docs/turn3-answer.md."}
            turn3_fb = {
                "kind": "brief_feedback",
                "id": "feedback-turn3",
                "actor": "user_cli",
                "text": "Save notes to docs/turn3-fb.md.",
            }
            state["answers"]["Q3"] = turn3_answer
            state["brief_feedback"].append(turn3_fb)
            state["user_events"].extend([turn3_answer, turn3_fb])
            self.assertEqual(
                [
                    "Explain app/metadata.py cache lifetime.",
                    "Save notes to docs/turn3-fb.md.",
                    "Write docs/turn3-answer.md.",
                ],
                discussion_scope.user_texts(state),
            )
            state["workflow"]["kind"] = "discuss"
            self.assertFalse(discussion_scope.is_read_only_discussion(state))

    def test_delegated_answers_and_assistant_conversation_turns_do_not_trigger_workspace_write(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            stamp = "2026-12-17T09:00:00Z"
            document = {
                "id": "b" * 32,
                "title": "Cache Discussion",
                "created_at": stamp,
                "messages": [
                    {
                        "id": "u1",
                        "role": "user",
                        "speaker": "You",
                        "text": "Why does app/cache.py stay in-process?",
                        "created_at": stamp,
                        "status": "saved",
                        "client_request_id": "req1",
                        "logical_turn_id": "turn1",
                        "in_reply_to": None,
                    },
                    {
                        "id": "a1",
                        "role": "assistant",
                        "speaker": "Planner",
                        "text": "It uses a dict. I can write docs/decisions/cache.json for you.",
                        "created_at": stamp,
                        "status": "saved",
                        "client_request_id": None,
                        "logical_turn_id": "reply1",
                        "in_reply_to": "turn1",
                    },
                    {
                        "id": "u2",
                        "role": "user",
                        "speaker": "You",
                        "text": "No thanks, just explain the tradeoffs.",
                        "created_at": stamp,
                        "status": "saved",
                        "client_request_id": "req2",
                        "logical_turn_id": "turn2",
                        "in_reply_to": "reply1",
                    },
                ],
                "drafts": [],
                "requirements": {"revisions": [], "provenance": []},
                "configured_routes": {
                    "requirements_gatherer": {
                        "engine": "codex",
                        "provider": "codex",
                        "model": "fixture",
                        "reasoning_effort": "high",
                    }
                },
            }
            task = conversation.task_text(conversation.handoff_from_document(document))
            state = _base_state(workspace, kind="discuss", task=task)
            state["answers"] = {
                "Q1": {"kind": "delegated", "question_id": "Q1", "text": "Write docs/decisions/cache.json."},
                "Q2": {"kind": "permission", "question_id": "Q2", "text": "Write docs/other.json."},
                "Q3": {"kind": "checkpoint_answer", "question_id": "Q3", "text": "Create docs/third.json."},
            }
            self.assertEqual(
                ["Why does app/cache.py stay in-process?", "No thanks, just explain the tradeoffs."],
                discussion_scope.user_texts(state),
            )
            self.assertTrue(discussion_scope.is_read_only_discussion(state))


if __name__ == "__main__":
    unittest.main()
