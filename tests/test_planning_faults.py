"""Regression tests for #4308: planning report-check parity, multi-fault rejection, auto-lane bounce, and draft_plan prompt trimming."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_auto_lane as auto_lane
import autocode_goal_lifecycle as lifecycle
import autocode_report_check as report_check
import goal_fixtures
from units import autoplanner as planner


def _draft_state(workspace: Path, *, task: str = "Fix `parse_row` in app/parser.py.", kind: str = "bugfix") -> dict:
    return {
        "version": 3,
        "task_id": "t-4308",
        "task": task,
        "workspace": str(workspace),
        "status": "RUNNING",
        "phase": "DISCOVERING",
        "workflow": {"kind": kind, "source": "user", "clarity": "clear"},
        "settings": {
            "joint_planning": True,
            "milestone_checkpoints": {"enabled": True},
            "context_soft_tokens": 10000,
            "protected_tests": {"files": {"tests/test_parser.py": "sha"}},
            "roles": {
                name: {"model": "fixed-model", "engine": "codex"}
                for name in (
                    "task_planner",
                    "planner",
                    "builder",
                    "tester",
                    "requirements",
                    "plan_reviewer",
                    "resolver",
                )
            },
        },
        "answers": {},
        "user_events": [{"id": "task", "kind": "task", "text": task}],
        "brief_feedback": [],
        "stages": [],
        "contract_history": [],
    }


def _complete_body(
    *,
    verification_method: str = "test: test_parse_row_handles_empty",
    criterion: str = "Empty input to `parse_row` returns [].",
    affected_paths: list[str] | None = None,
    questions: list[dict] | None = None,
    initial_kind: str = "implement",
    supersedes: list[dict] | None = None,
) -> dict:
    body = copy.deepcopy(goal_fixtures.body())
    paths = list(affected_paths) if affected_paths is not None else ["app/parser.py", "tests/test_parser.py"]
    body["open_blocking_questions"] = list(questions or [])
    body["acceptance_criteria"] = [
        {
            "id": "AC1",
            "criterion": criterion,
            "verification_method": verification_method,
            "human_review": False,
            **({"supersedes": list(supersedes)} if supersedes is not None else {}),
        }
    ]
    body["milestones"] = [
        {
            "id": "M1",
            "objective": "Fix parse_row",
            "depends_on": [],
            "acceptance_criteria": ["AC1"],
            "affected_paths": paths,
        }
    ]
    body["initial_task"] = {
        "kind": initial_kind,
        "milestone_id": "M1",
        "objective": "Fix parse_row",
        "requirements": ["Handle empty input in parse_row"],
        "acceptance_criteria": ["AC1"],
        "validation_plan": [verification_method],
        "affected_paths": paths,
    }
    return body


class PlanningReportCheckParityTests(unittest.TestCase):
    def test_valid_complete_draft_plan_passes_report_check_cleanly(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "test_parser.py").write_text("def test_parse_row_handles_empty():\n    pass\n")
            state = _draft_state(workspace)
            state["requirements_handoff"] = {
                "report": {
                    "requirements": [{"id": "R1", "text": "Fix `parse_row`", "source_quote": "Fix `parse_row`"}],
                    "open_questions": [],
                    "source_refs": ["app/parser.py"],
                }
            }
            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            src_id = spec["sources"][0]["id"]
            body = _complete_body()
            body["acceptance_criteria"][0]["sources"] = [{"source_id": src_id, "quote": f"{src_id}#1"}]
            report = {
                "contract": body,
                "code_refs": ["app/parser.py:1"],
                "requirement_trace": [{"requirement_id": "R1", "disposition": "covered", "evidence": "AC1"}],
                "machine_resolutions": [],
            }
            self.assertEqual([], report_check.check_report(json.dumps(report), spec=spec))

    def test_report_check_catches_git_status_shell_syntax_literals_selectors_trace_and_refs(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            state = _draft_state(
                workspace, task="Fix `strict_csv_mode` in app/parser.py and keep TestParseRow passing."
            )
            state["requirements_handoff"] = {
                "report": {
                    "requirements": [
                        {"id": "R1", "text": "Fix `strict_csv_mode`", "source_quote": "Fix `strict_csv_mode`"}
                    ],
                    "open_questions": [{"id": "Q1", "question": "Which separator?"}],
                    "source_refs": ["app/parser.py"],
                }
            }
            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            # 1. git status in verification_method + missing brief_literals + empty code_refs + dropped R1 & Q1 + machine_resolutions
            body = _complete_body(
                verification_method="git status --short",
                criterion="Empty input returns an empty list.",
            )
            report = {
                "contract": body,
                "code_refs": [],
                "requirement_trace": [],
                "machine_resolutions": [{"question_id": "Q9", "answer": "guessed"}],
            }
            errs = report_check.check_report(json.dumps(report), spec=spec)
            joined = "\n".join(errs)
            self.assertIn("git status", joined)
            self.assertIn("strict_csv_mode", joined)
            self.assertIn("code_refs", joined)
            self.assertIn("R1", joined)
            self.assertIn("Q1", joined)
            self.assertIn("machine_resolutions", joined)

            # 2. Dotted Python test: selector + bad code_refs path + non-protected supersedes
            bad_selector_body = _complete_body(
                verification_method="test: tests.test_parser.test_parse_row",
                supersedes=[{"file": "tests/not_protected.py", "test": "test_old"}],
            )
            errs2 = report_check.check_report(
                json.dumps(
                    {
                        "contract": bad_selector_body,
                        "code_refs": ["app/does_not_exist.py:1"],
                        "requirement_trace": [{"requirement_id": "R1", "disposition": "covered", "evidence": "AC1"}],
                    }
                ),
                spec=spec,
            )
            joined2 = "\n".join(errs2)
            self.assertIn("dotted", joined2.lower())
            self.assertIn("not a protected test file", joined2)
            self.assertIn("does_not_exist.py", joined2)

            # 3. Non-clarification-only draft with open_blocking_questions
            mixed_body = _complete_body(
                questions=[{"id": "Q1", "kind": "decision", "question": "Which separator?", "why": "Changes output."}],
                initial_kind="implement",
            )
            errs3 = report_check.check_report(
                json.dumps(
                    {
                        "contract": mixed_body,
                        "code_refs": ["app/parser.py:1"],
                        "requirement_trace": [{"requirement_id": "R1", "disposition": "covered", "evidence": "Q1"}],
                    }
                ),
                spec=spec,
            )
            self.assertTrue(any("clarification-only draft" in err for err in errs3), errs3)

            # 4. Unterminated exact-output literal in criterion
            unterm_body = _complete_body(
                criterion=r"Calling `parse_row` prints exactly 'ok\n\' to stdout.",
            )
            errs4 = report_check.check_report(
                json.dumps(
                    {
                        "contract": unterm_body,
                        "code_refs": ["app/parser.py:1"],
                        "requirement_trace": [{"requirement_id": "R1", "disposition": "covered", "evidence": "AC1"}],
                    }
                ),
                spec=spec,
            )
            self.assertTrue(any("unterminated exact-output literal" in err for err in errs4), errs4)


class MultiFaultRejectionAndAutoLaneTests(unittest.TestCase):
    def test_install_draft_reports_all_decidable_faults_in_one_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "test_parser.py").write_text("def test_ok():\n    pass\n")
            state = _draft_state(workspace)
            # Combine TWO independent faults: an unterminated exact-output literal AND git status in verification_method.
            body = _complete_body(
                verification_method="git status",
                criterion=r"Calling `parse_row` prints exactly 'ok\n\' to stdout.",
            )
            with self.assertRaises(ValueError) as caught:
                lifecycle.install_draft(state, body, origin="planner_draft", queue_human=False)
            message = str(caught.exception)
            self.assertIn("unterminated exact-output literal", message)
            self.assertIn("git status", message)

    def test_auto_lane_does_not_commit_when_base_guards_bounce_discovery_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "test_parser.py").write_text("def test_ok():\n    pass\n")
            state = _draft_state(workspace)
            state["settings"]["auto_lane"] = {"enabled": True, "lane": None}
            body = _complete_body()
            injected_question = {
                "id": "plan-base-guard-defect",
                "kind": "discoverable",
                "question": "Fix base guard before approval",
                "why": "Base guard failed on unchanged code.",
            }
            with (
                patch.object(lifecycle.plan_tool_admission, "defect", return_value=None),
                patch.object(lifecycle.plan_base_guards, "defect", return_value=injected_question),
                patch.object(lifecycle.plan_test_suite, "check", return_value=None),
            ):
                lifecycle.install_draft(state, body, origin="planner_draft", queue_human=True)
            self.assertIsNone(auto_lane.lane(state))
            self.assertEqual(
                ["plan-base-guard-defect"],
                [q["id"] for q in state["goal_contract"]["body"]["open_blocking_questions"]],
            )


class DraftPlanPromptTrimmingAndCompactionTests(unittest.TestCase):
    def test_fresh_bugfix_draft_plan_trims_inapplicable_rules_and_keeps_legacy_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            state = _draft_state(workspace, kind="bugfix")
            state_path = workspace / ".autocode" / "runs" / "r1" / "state.json"

            with patch.object(planner, "workspace_inventory", return_value={"files": ["app/parser.py"]}):
                trimmed, _ = planner.context(state, "draft_plan", state_path)
                legacy_state = copy.deepcopy(state)
                legacy_state["settings"]["legacy_prompt_layout"] = True
                legacy_prompt, _ = planner.context(legacy_state, "draft_plan", state_path)

            self.assertIn("Progressive planning does not apply to this bug fix", trimmed)
            self.assertNotIn("DRAFT EXAMPLE CORRECTIONS:", trimmed)
            self.assertNotIn("PROTECTED REVISION CONFLICTS:", trimmed)
            self.assertNotIn("brief_acceptance in a contract is runner-owned.", trimmed)
            self.assertGreater(len(legacy_prompt.encode()) - len(trimmed.encode()), 8000)
            self.assertIn("DRAFT EXAMPLE CORRECTIONS:", legacy_prompt)
            self.assertIn("PROTECTED REVISION CONFLICTS:", legacy_prompt)
            self.assertIn("brief_acceptance in a contract is runner-owned.", legacy_prompt)

    def test_multi_round_draft_plan_compacts_requirements_review_answers_investigation_and_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            state = _draft_state(workspace, kind="bugfix")
            huge_prompt = "Requirements summary:\n" + ("- Requirement detail line.\n" * 60)
            review_answer = {
                "kind": "answer",
                "id": "requirements-review-1",
                "question_id": "requirements-review-1",
                "text": "Confirmed.",
                "question": {"id": "requirements-review-1", "question": huge_prompt, "why": "Confirm scope."},
            }
            ordinary_answer = {
                "kind": "answer",
                "id": "Q1",
                "question_id": "Q1",
                "text": "Use comma.",
                "question": {"id": "Q1", "question": "Which separator?" + ("x" * 350), "why": "Format."},
            }
            state["answers"] = {
                "requirements-review-1": copy.deepcopy(review_answer),
                "Q1": copy.deepcopy(ordinary_answer),
            }
            state["user_events"] = [
                {"id": "task", "kind": "task", "text": state["task"]},
                copy.deepcopy(review_answer),
                copy.deepcopy(ordinary_answer),
            ]
            state["requirements_handoff"] = {
                "report": {
                    "requirements": [{"id": "R1", "text": "Fix `parse_row`", "source_quote": "Fix `parse_row`"}],
                    "source_refs": ["app/parser.py"],
                }
            }
            state["investigation_request"] = {
                "stage": "draft_plan",
                "prior_output": "/run/iterations/001/discovery-01.json",
                "prior_report": {
                    "summary": "Initial draft paused on base guard.",
                    "open_blocking_questions": [{"id": "Q-inv", "question": "Check guard"}],
                    "contract": {"huge_blob": "z" * 5000},
                },
            }
            before_state = copy.deepcopy(state)
            state_path = workspace / ".autocode" / "runs" / "r1" / "state.json"

            with patch.object(planner, "workspace_inventory", return_value={"files": ["app/parser.py"]}) as mock_inv:
                prompt, _ = planner.context(state, "draft_plan", state_path)

            # Never mutates state.
            self.assertEqual(before_state, state)
            # Bounded inventory limit when requirements_handoff already supplies source_refs.
            mock_inv.assert_called_once()
            self.assertEqual(15, mock_inv.call_args.kwargs.get("limit"))
            _, raw = prompt.split("\nCURRENT HANDOFF DATA\n", 1)
            packet = json.loads(raw)
            # requirements-review-* verbose question stubbed, ordinary Q1 untouched, user_events still deduplicated.
            self.assertEqual(
                "(see requirements_handoff)", packet["saved_answers"]["requirements-review-1"]["question"]["question"]
            )
            self.assertEqual(ordinary_answer, packet["saved_answers"]["Q1"])
            self.assertTrue(
                any(
                    ev.get("same_as") == "saved_answers.requirements-review-1"
                    for ev in packet["user_events"]
                    if isinstance(ev, dict)
                ),
                packet["user_events"],
            )
            # Embedded prior_report compacted when prior_output exists on disk.
            inv = packet["investigation_request"]
            self.assertEqual("see prior_output", inv["prior_report"]["prior_report_omitted"])
            self.assertNotIn("contract", inv["prior_report"])
            self.assertEqual("Initial draft paused on base guard.", inv["prior_report"]["summary"])

    def test_finalize_plan_report_check_and_final_token_reject_unresolved_without_questions(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "test_parser.py").write_text("def test_parse_row_handles_empty():\n    pass\n")
            state = _draft_state(workspace)
            state["planning"] = {
                "plan_review_calls": 2,
                "final_token": None,
                "reports": {
                    "review_plan": {
                        "report": {
                            "concerns": [
                                {
                                    "id": "C1",
                                    "concern": "Ambiguous empty-input behavior",
                                    "blocking": True,
                                    "requested_change": "Clarify empty input",
                                    "acceptance_test": "test_parse_row_handles_empty",
                                    "evidence_refs": ["app/parser.py:1"],
                                }
                            ]
                        },
                        "output": "r.json",
                    }
                },
            }
            spec = report_check.build_spec(
                stage="finalize_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            self.assertEqual(["C1"], spec["concern_ids"])
            body = _complete_body()
            src_id = spec["sources"][0]["id"]
            body["acceptance_criteria"][0]["sources"] = [{"source_id": src_id, "quote": f"{src_id}#1"}]
            errs = report_check.check_report(
                json.dumps(
                    {
                        "contract": body,
                        "decisions": [{"concern_id": "C1", "resolved": False, "rationale": "Still unresolved"}],
                    }
                ),
                spec=spec,
            )
            self.assertTrue(any("Unresolved planning decisions" in err for err in errs), errs)

            missing_errs = report_check.check_report(json.dumps({"contract": body, "decisions": []}), spec=spec)
            self.assertTrue(any("Every plan-review concern" in err for err in missing_errs), missing_errs)

            # Also check stamp_final_token: bounced or question-bearing drafts do not stamp final_token.
            lifecycle.install_draft(
                state,
                _complete_body(
                    questions=[
                        {
                            "id": "Q1",
                            "kind": "decision",
                            "category": "requested_outcome",
                            "question": "Return [] or None?",
                            "why": "Changes API",
                            "options": ["Return []", "Return None"],
                            "proposed_default": "Return []",
                        }
                    ]
                ),
                origin="finalize_plan",
            )
            self.assertEqual("RESOLVER_PENDING", state["status"])
            planner.stamp_final_token(state, {"C1"})
            self.assertIsNone(state["planning"]["final_token"])

            # Optionless technical decision or non-plan_defect naming M1 with milestones=[] is rejected pre-submit (#4468).
            bad_q_body = _complete_body(
                questions=[
                    {
                        "id": "Q-tech",
                        "kind": "decision",
                        "category": "technical",
                        "question": "How should M1 run tests?",
                        "why": "M1 command failed",
                        "options": [],
                        "proposed_default": "",
                    }
                ],
                initial_kind="none",
            )
            bad_q_body["milestones"] = []
            bad_q_body["technical_approach"] = []
            with self.assertRaisesRegex(ValueError, "Technical question Q-tech"):
                lifecycle.validate_body(state, bad_q_body)
            m1_q_body = copy.deepcopy(bad_q_body)
            m1_q_body["open_blocking_questions"] = [
                {
                    "id": "Q-m1",
                    "kind": "decision",
                    "category": "requested_outcome",
                    "question": "Should M1 include the extra flag?",
                    "why": "Scope",
                    "options": ["Yes", "No"],
                    "proposed_default": "No",
                }
            ]
            with self.assertRaisesRegex(ValueError, "names milestone M1 while milestones=\\[\\]"):
                lifecycle.validate_body(state, m1_q_body)
            m1_errs = report_check.check_report(
                json.dumps(
                    {"contract": m1_q_body, "decisions": [{"concern_id": "C1", "resolved": False, "rationale": "r"}]}
                ),
                spec=spec,
            )
            self.assertTrue(any("names milestone M1 while milestones=[]" in err for err in m1_errs), m1_errs)

            # Open-ended behavior/product questions with options=[] are also rejected pre-submit (#4476, #4482).
            open_beh_body = copy.deepcopy(bad_q_body)
            open_beh_body["open_blocking_questions"] = [
                {
                    "id": "Q-read-forms",
                    "kind": "decision",
                    "category": "behavior",
                    "question": "How will C1 prove the read forms?",
                    "why": "Plan proof incomplete",
                    "options": [],
                    "proposed_default": "",
                }
            ]
            with self.assertRaisesRegex(
                ValueError, "Question Q-read-forms cannot reach the person without at least two concrete options"
            ):
                lifecycle.validate_body(state, open_beh_body)
            beh_errs = report_check.check_report(
                json.dumps(
                    {
                        "contract": open_beh_body,
                        "decisions": [{"concern_id": "C1", "resolved": False, "rationale": "r"}],
                    }
                ),
                spec=spec,
            )
            self.assertTrue(any("Question Q-read-forms cannot reach the person" in err for err in beh_errs), beh_errs)

            # Decision questions asking how to reconcile existing tests or contract bookkeeping are refused (#4498).
            reconcile_body = copy.deepcopy(bad_q_body)
            reconcile_body["open_blocking_questions"] = [
                {
                    "id": "PD6",
                    "kind": "decision",
                    "category": "behavior",
                    "question": "How should the plan handle tests/test_parser.py::test_refuses_unknown_flag?",
                    "why": "Adding an unrequested flag breaks the existing refusal test",
                    "options": [
                        "Drop the unrequested flag so tests/test_parser.py::test_refuses_unknown_flag stays passing",
                        "Keep the flag and list tests/test_parser.py::test_refuses_unknown_flag in supersedes",
                    ],
                    "proposed_default": "Drop the unrequested flag so tests/test_parser.py::test_refuses_unknown_flag stays passing",
                }
            ]
            with self.assertRaisesRegex(ValueError, "Question PD6 asks the person how to reconcile"):
                lifecycle.validate_body(state, reconcile_body)
            rec_errs = report_check.check_report(
                json.dumps(
                    {
                        "contract": reconcile_body,
                        "decisions": [{"concern_id": "C1", "resolved": False, "rationale": "r"}],
                    }
                ),
                spec=spec,
            )
            self.assertTrue(any("Question PD6 asks the person how to reconcile" in err for err in rec_errs), rec_errs)

    def test_draft_plan_report_check_normalizes_not_applicable_progressive_and_catches_invalid_two_slice_proposal(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "app").mkdir()
            (workspace / "app" / "parser.py").write_text("def parse_row(x):\n    return []\n")
            (workspace / "tests").mkdir()
            (workspace / "tests" / "test_parser.py").write_text("def test_parse_row_handles_empty():\n    pass\n")
            state = _draft_state(workspace)
            spec = report_check.build_spec(
                stage="draft_plan", workspace=workspace, schema={"type": "object"}, state=state
            )
            body = _complete_body()
            src_id = spec["sources"][0]["id"]
            body["acceptance_criteria"][0]["sources"] = [{"source_id": src_id, "quote": f"{src_id}#1"}]
            ok_report = {
                "contract": body,
                "code_refs": ["app/parser.py:1"],
                "requirement_trace": [],
                "progressive_proposal": {
                    "version": 0,
                    "needed_because": "Not applicable — two-line fix.",
                    "shared_decisions": [],
                    "outstanding_criteria": [],
                    "done_slices": [],
                    "slices": [],
                },
            }
            self.assertEqual([], report_check.check_report(json.dumps(ok_report), spec=spec))

            bad_report = {
                **ok_report,
                "progressive_proposal": {
                    "version": 1,
                    "needed_because": "Real multi-slice attempt",
                    "shared_decisions": [],
                    "outstanding_criteria": [],
                    "done_slices": [],
                    "slices": [
                        {
                            "id": "S1",
                            "intended_result": "First",
                            "criterion_ids": ["AC1"],
                            "paths": ["app"],
                            "depends_on": [],
                            "checks": [
                                {
                                    "id": "K1",
                                    "method": "pytest tests/test_parser.py",
                                    "relation": "contributes_to",
                                    "criterion_ids": ["AC1"],
                                }
                            ],
                            "tentative": False,
                        },
                        {
                            "id": "S2",
                            "intended_result": "Second",
                            "criterion_ids": ["AC1"],
                            "paths": ["app"],
                            "depends_on": ["S1"],
                            "checks": [
                                {
                                    "id": "K2",
                                    "method": "sh -c 'test -z \"$(git status --porcelain app)\"'",
                                    "relation": "fully_verify",
                                    "criterion_ids": ["AC1"],
                                }
                            ],
                            "tentative": True,
                        },
                    ],
                },
            }
            errs = report_check.check_report(json.dumps(bad_report), spec=spec)
            self.assertTrue(any("git status" in err for err in errs), errs)


if __name__ == "__main__":
    unittest.main()
