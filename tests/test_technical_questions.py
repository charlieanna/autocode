"""Internal planning choices are AutoCode's work, never human authorization."""

import copy
import json
import unittest
from pathlib import Path
from unittest import mock

import autocode_chat_history as chat_history
import autocode_code_citations as code_citations
import autocode_goal_lifecycle as lifecycle
import autocode_goals as goals
import autocode_report_repair_context as repair_context
import autocode_requirement_cues as requirement_cues
import autocode_source_log as source_log
import autocode_technical_questions as technical
import autocode_util as util
from goal_fixtures import body
from units import autoplanner as planner

from .test_autoplanner_step2 import EpisodeCase, clarification_only, discovery, requirements
from .test_autoplanner_step3 import NO_TASK


def question(qid="Q1", **extra):
    return {
        "id": qid,
        "question": "May AC4 use the complete CSV fixture and exact Python command?",
        "why": "Make the example executable without changing the requested output.",
        "options": [],
        "proposed_default": "Use the complete fixture and python3 reports/export.py.",
        "kind": "decision",
        "category": "technical",
        "delegable": False,
        "convention_ref": "config.py:1",
        **extra,
    }


# The files a planning stage read in these tests; discovery's verify_citation decides it in a run.
READ = {"config.py"}


def fake_verify(state, stage, ref, **_):
    path = ref.split(":", 1)[0].strip()
    return None if path in READ else f"convention_ref entry {ref!r} cites {path!r}, which this stage never read"


class ReadCitations(unittest.TestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(code_citations, "verify_citation", create=True, side_effect=fake_verify)
        self.verify = patcher.start()
        self.addCleanup(patcher.stop)


def state():
    return {
        "version": 3,
        "task_id": "task-technical",
        "task": "Add JSON output while retaining the existing totals.",
        "workspace": "/absent-workspace",
        "status": "RUNNING",
        "next_stage": "draft_plan",
        "settings": {"joint_planning": True},
        "answers": {},
        "user_events": [],
    }


def verified(ref):
    return fake_verify({}, None, ref)


class TechnicalQuestionPolicyTests(ReadCitations):
    def test_selects_technical_defaults_without_requiring_human_delegation(self):
        rows = [question(), question("Q2", kind="inferable")]
        original = copy.deepcopy(rows)
        self.assertEqual((rows, []), technical.split(rows, set(), verify=verified))
        self.assertEqual(original, rows)

    def test_a_technical_label_without_code_that_was_read_stays_the_persons(self):
        # #3603: a product choice labelled technical was settled silently on the label alone.
        rows = [
            question("unread", convention_ref="cli.py:4"),
            question("uncited", convention_ref=""),
            question("absent", convention_ref=None),
        ]
        rows[2].pop("convention_ref")
        self.assertEqual(([], rows), technical.split(rows, set(), verify=verified))

    def test_settle_asks_the_person_when_the_default_cites_code_nobody_read(self):
        current = state()
        row = question(convention_ref="reports/export.py:12")
        self.assertEqual([row], technical.settle(current, [row], "r1:draft"))
        self.assertEqual([], current["user_events"])
        self.verify.assert_called_once_with(current, None, "reports/export.py:12", field="convention_ref")

    def test_settle_checks_the_citation_against_the_named_stage(self):
        current = state()
        self.assertEqual([], technical.settle(current, [question()], "r1:draft", stage="requirements_gather"))
        self.verify.assert_called_once_with(current, "requirements_gather", "config.py:1", field="convention_ref")
        self.assertEqual("config.py:1", current["user_events"][-1]["question"]["convention_ref"])

    def test_keeps_human_intent_protected_and_legacy_questions_visible(self):
        rows = [
            question(str(i), category=category)
            for i, category in enumerate(
                ("behavior", "requested_outcome", "permission", "cost", "quota", "external_side_effect", "other")
            )
        ]
        rows += [question("empty", proposed_default=" "), question("fact", kind="discoverable")]
        legacy = question("legacy")
        legacy.pop("category")
        rows.append(legacy)
        self.assertEqual(([], rows), technical.split(rows, set(), verify=verified))

    def test_never_self_answers_a_rejected_assumption_obligation(self):
        row = question()
        self.assertEqual(([], [row]), technical.split([row], {"Q1"}, verify=verified))

    def test_records_an_internal_answer_without_changing_user_intent(self):
        current = state()
        source_log.seed(current)
        current["clarification_episode"] = {"id": "unchanged", "investigation_used": True}
        before_log = copy.deepcopy(current["source_log"])
        row = question()
        self.assertEqual([], technical.settle(current, [row], "r1:original"))
        event = current["user_events"][-1]
        self.assertEqual("autocode", event["actor"])
        self.assertEqual("technical_decision", event["kind"])
        self.assertEqual(row["proposed_default"], event["text"])
        self.assertEqual("r1:original", event["contract_token"])
        self.assertEqual(row, event["question"])
        self.assertIn(event, current["user_events"])
        self.assertNotIn("starts_episode", event)
        self.assertEqual(before_log, current["source_log"])
        self.assertEqual({}, current["answers"])
        self.assertEqual("unchanged", current["clarification_episode"]["id"])
        self.assertEqual([current["task"]], [r["text"] for r in chat_history.messages(current)])
        row["question"] = "changed by caller"
        self.assertNotEqual(row, event["question"])

    def test_mixed_questions_return_only_genuine_user_choices(self):
        current = state()
        human = question("Q2", category="behavior", question="Should empty input print an empty object?")
        self.assertEqual([human], technical.settle(current, [question(), human], "r1:draft"))
        self.assertEqual(["Q1"], [e["question_id"] for e in current["user_events"]])
        self.assertEqual({}, current["answers"])

    def test_internal_receipts_never_become_requirement_sources_or_repair_authority(self):
        current = state()
        technical.settle(current, [question()], "r1:draft")
        self.assertEqual([current["task"]], requirement_cues.source_texts(current))
        self.assertEqual([current["task"]], requirement_cues.scan_texts(current))
        self.assertEqual(
            [], repair_context.requirements_sources(current, "requirements_gather")["requirements_correction_sources"]
        )

    def test_an_unresolved_workspace_fact_is_not_answered_with_a_guessed_default(self):
        current = state()
        current["clarification_episode"] = {"converted_to_decision": ["Q1"]}
        row = question()
        self.assertEqual([row], technical.settle(current, [row], "r1:draft"))
        self.assertEqual([], current["user_events"])

    def test_repeated_internal_questions_require_report_repair_instead_of_another_planning_loop(self):
        current = state()
        technical.settle(current, [question()], "r1:draft")
        before = copy.deepcopy(current)
        with self.assertRaisesRegex(ValueError, "already settled"):
            technical.settle(current, [question()], "r2:draft")
        self.assertEqual(before, current)
        current["user_events"].append({"kind": "brief_feedback", "actor": "user_cli", "text": "Use a different input."})
        self.assertEqual([], technical.settle(current, [question()], "r3:draft"))

    def test_reworded_internal_question_cannot_repeat_the_same_settled_decision(self):
        current = state()
        technical.settle(current, [question("OWNER")], "r1:draft")
        repeated = question(
            "OWNER",
            question="Which owner will carry the already selected work?",
            why="The assignment has not changed since the previous draft.",
            proposed_default="Use the saved owner decision and refresh its assignment.",
        )
        before = copy.deepcopy(current)
        with self.assertRaisesRegex(ValueError, "OWNER.*already settled"):
            technical.settle(current, [question("NEW"), repeated], "r2:draft")
        self.assertEqual(before, current, "Refusal must not record other defaults from the rejected report")

    def test_distinct_internal_question_can_be_settled_after_another_decision(self):
        current = state()
        technical.settle(current, [question("FIRST")], "r1:draft")
        self.assertEqual([], technical.settle(current, [question("SECOND")], "r2:draft"))
        self.assertEqual(["FIRST", "SECOND"], [event["question_id"] for event in current["user_events"]])


class TechnicalDraftTests(ReadCitations):
    def test_nonjoint_runs_keep_their_existing_human_question_path(self):
        current = state()
        current["settings"]["joint_planning"] = False
        draft = body()
        draft["open_blocking_questions"] = [question()]
        lifecycle.install_draft(current, draft, origin="draft_plan")
        self.assertEqual("RESOLVER_PENDING", current["status"])
        self.assertEqual([], current["user_events"])
        self.assertEqual(["Q1"], [q["id"] for q in lifecycle.human.internal_questions(current)])

    def test_all_internal_questions_redraft_without_a_human_request_or_approval(self):
        current = state()
        draft = body()
        draft["open_blocking_questions"] = [question()]
        lifecycle.install_draft(current, draft, origin="revise_plan")
        self.assertEqual("RUNNING", current["status"])
        self.assertEqual("draft_plan", current["next_stage"])
        self.assertEqual("DISCOVERING", current["phase"])
        self.assertEqual("none", lifecycle.human.evaluate(current))
        self.assertEqual([], current["pending_questions"])
        self.assertEqual([], current["goal_contract"]["body"]["open_blocking_questions"])
        self.assertEqual("draft", current["goal_contract"]["approval_status"])
        self.assertIsNone(current["goal_contract"]["approval_event"])
        self.assertFalse(goals.approved(current))
        contract = current["goal_contract"]
        self.assertEqual(util.digest({k: contract[k] for k in ("task_id", "revision", "body")}), contract["hash"])
        self.assertEqual(["Q1"], [q["id"] for q in draft["open_blocking_questions"]])

    def test_mixed_draft_publishes_only_the_human_question(self):
        current = state()
        draft = body()
        draft["open_blocking_questions"] = [question(), question("Q2", category="behavior", options=["Object", "None"])]
        lifecycle.install_draft(current, draft, origin="planner_draft")
        lifecycle.human.evaluate(current)
        self.assertEqual("WAITING_FOR_USER", current["status"])
        self.assertEqual(["Q2"], [q["id"] for q in current["pending_questions"]])
        self.assertEqual(["Q1"], [e["question_id"] for e in current["user_events"]])

    def test_queue_disabled_does_not_answer_a_private_candidate(self):
        current = state()
        draft = body()
        draft["open_blocking_questions"] = [question()]
        lifecycle.install_draft(current, draft, origin="planner_draft", queue_human=False)
        self.assertEqual({}, current["answers"])

    def test_internal_answers_do_not_authorize_protected_behavior_changes(self):
        current = state()
        draft = body()
        draft["open_blocking_questions"] = [question()]
        lifecycle.install_draft(current, draft, origin="planner_draft")
        changed = copy.deepcopy(current["goal_contract"]["body"])
        changed["required_behaviors"] = []
        changes = [
            {"item": draft["required_behaviors"][0], "change": "removed", "basis": "user_answer", "answer_id": "Q1"}
        ]
        with self.assertRaisesRegex(ValueError, "saved user"):
            goals.revision_guard(current, changed, changes, "revise_plan")

    def test_internal_answers_cannot_be_laundered_into_user_or_delegated_decisions(self):
        for basis in ("user_answer", "delegated"):
            with self.subTest(basis=basis):
                current = state()
                technical.settle(current, [question()], "r1:draft")
                draft = body()
                draft["accepted_assumptions"] = [{"text": "A new user decision", "basis": basis, "answer_id": "Q1"}]
                with self.assertRaisesRegex(ValueError, "saved user event"):
                    lifecycle.validate_body(current, draft)

    def test_redrafting_an_internal_default_keeps_earlier_approved_scope_protected(self):
        current = state()
        approved = body()
        current["goal_contract"] = {
            "task_id": current["task_id"],
            "revision": 1,
            "hash": "approved",
            "body": approved,
            "origin": "finalize_plan",
            "approval_status": "approved",
            "approval_event": {"kind": "goal_approval"},
        }
        draft = copy.deepcopy(approved)
        draft["open_blocking_questions"] = [question()]
        lifecycle.install_draft(current, draft, origin="revise_plan")
        changed = body()
        changed["permission_boundaries"] = ["Allow network writes"]
        with self.assertRaisesRegex(ValueError, "user-backed"):
            lifecycle.install_draft(current, changed, origin="planner_draft")


class TechnicalPlanningTests(ReadCitations, EpisodeCase):
    def test_requirements_redraft_internal_questions_before_asking_the_human(self):
        self.state["settings"]["spec_first"] = True
        self.apply("requirements_gather", requirements([question()], assistant_reply="May AC4 use the full fixture?"))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("requirements_gather", self.state["next_stage"])
        self.assertEqual("none", lifecycle.human.evaluate(self.state))
        self.assertEqual({}, self.state["answers"])
        self.apply("requirements_gather", requirements([], assistant_reply="Here is what I understand."))
        self.assertEqual("escalate", lifecycle.human.evaluate(self.state))
        self.assertEqual("WAITING_FOR_USER", self.state["status"])
        self.assertTrue(self.state["pending_questions"][0]["id"].startswith("requirements-review-"))

    def test_v2_requirements_redraft_internal_questions_without_human_authority(self):
        from .test_planning_flow_v2 import requirements as v2_requirements

        current = state()
        current["settings"]["planning_flow"] = "v2"
        draft = v2_requirements()
        draft["open_blocking_questions"] = [question()]
        lifecycle.apply_requirements(current, draft, artifact_sha256="fixture")
        self.assertEqual("RUNNING", current["status"])
        self.assertEqual("requirements", current["next_stage"])
        self.assertEqual("none", lifecycle.human.evaluate(current))
        self.assertEqual({}, current["answers"])

    def test_planning_prompts_distinguish_internal_choices_from_human_authorization(self):
        for stage in ("requirements_gather", "draft_plan", "revise_plan", "finalize_plan"):
            with self.subTest(stage=stage):
                prompt, _ = planner.context(self.state, stage, Path("/fixture/state.json"))
                for clause in (
                    "INTERNAL TECHNICAL DECISIONS",
                    "technical_decision",
                    "never a user_answer or delegated",
                    "plain words without criterion IDs or stage names",
                ):
                    self.assertTrue(clause in prompt, f"{stage} is missing {clause}")

    def test_discovery_keeps_the_redraft_frontier_and_requires_a_reviewed_plan(self):
        self.apply("requirements_gather", requirements([]))
        self.apply("draft_plan", discovery(clarification_only([question()])))
        self.assertEqual("RUNNING", self.state["status"])
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertEqual("none", lifecycle.human.evaluate(self.state))
        self.assertEqual("autocode", self.state["user_events"][-1]["actor"])
        prompt, _ = planner.context(self.state, "draft_plan", Path("/fixture/state.json"))
        packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
        self.assertTrue(any(row.get("kind") == "technical_decision" for row in packet["user_events"]))
        self.assertEqual({}, packet["saved_answers"])
        self.apply("draft_plan", discovery(body()))
        self.assertEqual("review_plan", self.state["next_stage"])
        self.assertFalse(goals.approved(self.state))

    def test_revision_does_not_skip_redrafting_after_an_internal_answer(self):
        self.apply("requirements_gather", requirements([]))
        self.apply("draft_plan", discovery(body()))
        self.apply("review_plan", {"summary": "Review", "concerns": []})
        draft = body()
        draft["open_blocking_questions"] = [question()]
        self.apply(
            "revise_plan",
            {
                "contract": draft,
                "summary": "Internal example repair",
                "code_refs": ["config.py:1"],
                "responses": [],
                "contract_changes": [],
                "requirement_trace": [],
            },
        )
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertEqual("none", lifecycle.human.evaluate(self.state))

    def test_final_review_returns_internal_choices_to_planning_without_approval(self):
        self.apply("requirements_gather", requirements([]))
        self.apply("draft_plan", discovery(body()))
        self.apply("review_plan", {"summary": "Review", "concerns": []})
        draft = body()
        draft["open_blocking_questions"] = [question()]
        draft["initial_task"] = copy.deepcopy(NO_TASK)
        self.apply(
            "finalize_plan",
            {
                "contract": draft,
                "summary": "Internal example repair",
                "decisions": [],
                "contract_changes": [],
                "requirement_trace": [],
            },
        )
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.assertEqual("none", lifecycle.human.evaluate(self.state))
        self.assertFalse(goals.approved(self.state))
        # The restart is AutoCode's own answer, recorded so the next cycle can renew a spent review allowance.
        self.assertTrue(self.state["planning"]["internal_answer_restart"])

    def redraft_after_internal_answer(self, limit=2):
        """Draft, a blocking review, a revision that asks a technical question AutoCode answers, and the redraft."""
        self.state["settings"]["planning_review_call_limit"] = limit
        self.apply("requirements_gather", requirements([]))
        self.apply("draft_plan", discovery(body()))
        planner.charge(self.state, "review_plan")
        concern = {
            "id": "C1",
            "concern": "M1 owns no tests",
            "evidence_refs": ["goal_contract.body.milestones"],
            "requested_change": "Give M1 its regression tests",
            "acceptance_test": "M1's affected_paths name a test file",
            "blocking": True,
        }
        self.apply("review_plan", {"summary": "Review", "concerns": [concern]})
        draft = body()
        draft["open_blocking_questions"] = [question()]
        response = {
            "concern_id": "C1",
            "response": "M1 now owns test_greeting.py",
            "evidence_refs": ["config.py:1"],
            "change": "Added the test file to M1",
            "acceptance_test": "M1's affected_paths name test_greeting.py",
        }
        self.apply(
            "revise_plan",
            {
                "contract": draft,
                "summary": "Revision with an internal question",
                "code_refs": ["config.py:1"],
                "responses": [response],
                "contract_changes": [],
                "requirement_trace": [],
            },
        )
        self.assertEqual("draft_plan", self.state["next_stage"])
        self.apply("draft_plan", discovery(body()))

    def test_the_redraft_after_an_internal_answer_continues_the_reviewed_cycle(self):
        # Live 2026-10-20: the restart renewed the allowance and the reviewer saw nothing of its first review.
        self.redraft_after_internal_answer()
        record = self.state["planning"]
        self.assertEqual(1, len(self.state["planning_history"]))
        self.assertEqual(1, record["plan_review_calls"], "the first review's charge is carried, not renewed")
        self.assertEqual({"review_plan", "revise_plan", "draft_plan"}, set(record["reports"]))
        self.assertEqual("finalize_plan", self.state["next_stage"], "one call left: the final review decides")
        self.assertEqual("none", lifecycle.human.evaluate(self.state))
        self.assertFalse(goals.approved(self.state))
        prompt, _ = planner.context(self.state, "finalize_plan", Path("/fixture/state.json"))
        packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
        self.assertEqual(
            ["C1"], [row["id"] for row in packet["planning"]["reports"]["review_plan"]["report"]["concerns"]]
        )
        self.assertTrue(any(row.get("kind") == "technical_decision" for row in packet["user_events"]))

    def test_with_calls_to_spare_the_redraft_is_re_reviewed_with_the_default_named(self):
        self.redraft_after_internal_answer(limit=3)
        self.assertEqual("review_plan", self.state["next_stage"])
        prompt, _ = planner.context(self.state, "review_plan", Path("/fixture/state.json"))
        self.assertIn(planner.REREVIEW_RULE, prompt)
        packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
        answered = packet["previous_review"]["answered_questions"]
        self.assertEqual([("Q1", "autocode")], [(row["id"], row["answered_by"]) for row in answered])


if __name__ == "__main__":
    unittest.main()
