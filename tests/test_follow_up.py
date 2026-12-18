"""A follow-up to a finished run: the next turn of the same conversation (issue #51).

The whole conversation (review, then "Fix them.") runs end to end in the
review-then-fix scenario; these are the pure rules behind it, and the CLI's
answer to a finished run (docs/cli.md, "Waiting or finished").
"""

import copy
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

import autocode_chat_history as chat_history
import autocode_contract_identity as identity
import autocode_contract_revision as revision
import autocode_follow_up as follow_up
import autocode_run_view as run_view
import autocode_source_scope as scope
import autocode_status as status_view
import autocode_util as util
import autocode_workflows as workflows
from goal_fixtures import body
from units import autoplanner

FINDINGS = [
    {
        "id": "F1",
        "severity": "blocking",
        "file": "regclient/client.py",
        "lines": [26, 28],
        "summary": "Timeout resends without asking the registry",
        "evidence": "README Retries",
        "proven_by": [],
    },
    {
        "id": "F2",
        "severity": "blocking",
        "file": "regclient/policies.py",
        "lines": [33, 39],
        "summary": ".de is retried",
        "evidence": "README .de",
        "proven_by": [],
    },
    {
        "id": "S1",
        "severity": "advisory",
        "file": "regclient/policies.py",
        "lines": [18, 25],
        "summary": "_errors is clumsy",
        "evidence": "reading",
    },
]


def finished_review(workspace: Path) -> dict:
    (workspace / "review").mkdir()
    (workspace / "review" / "findings.json").write_text(
        json.dumps({"verdict": "request_changes", "findings": FINDINGS})
    )
    return {
        "status": "TASK_COMPLETE",
        "phase": "COMPLETE",
        "next_stage": None,
        "completed_at": "t0",
        "task": "Review pr-184.patch before I merge it.",
        "settings": {},
        "workspace": str(workspace),
        "workflow": {
            "kind": "review",
            "reason": "a patch",
            "signals": [],
            "source": "model",
            "then": "requirements_gather",
        },
        "review": {
            "report_path": "review/findings.json",
            "verdict": "request_changes",
            "change_under_review": "pr-184.patch",
            "change_patch": "pr-184.patch",
            "blocking": 2,
            "advisory": 1,
        },
    }


def finished_design(workspace: Path, stages: list[dict], *, turns=None) -> dict:
    """A run whose design turn asked for a new design: the Builder wrote it in the build pipeline."""
    return {
        "status": "TASK_COMPLETE",
        "phase": "COMPLETE",
        "next_stage": None,
        "completed_at": "t0",
        "task": "Shared it is; design it.",
        "settings": {},
        "workspace": str(workspace),
        "stages": stages,
        "workflow": {
            "kind": "design",
            "reason": "a design",
            "signals": [],
            "source": "model",
            "then": "requirements_gather",
        },
        "design_review": {"mode": "propose", "output": "o"},
        **({"turns": turns} if turns else {}),
    }


def stage(name: str, *changed: str, **extra) -> dict:
    return {"stage": name, "changed_files": list(changed), **extra}


def began(workspace: Path, name: str = "requirements_gather") -> dict:
    """A stage record whose before-snapshot is the workspace now, as the runner saves one."""
    ref = workspace / ".autocode" / f"{uuid.uuid4().hex}.before.json"
    ref.parent.mkdir(exist_ok=True)
    ref.write_text(json.dumps(util.snapshot(workspace)))
    return {"stage": name, "changed_files": [], "before_ref": str(ref)}


def write(workspace: Path, *paths: str) -> None:
    for path in paths:
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text(f"{path}\n")


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        self.state = finished_review(self.workspace)
        # A turn's changes are measured against Git-backed snapshots, as the runner takes them.
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.workspace),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.test",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "seed",
            ],
            check=True,
        )

    def test_a_follow_up_to_a_review_reopens_the_run_and_plans_it_as_a_build_without_requirements(self):
        follow_up.accept(self.state, "  Fix them.  ", self.workspace, "t1")
        self.assertEqual(
            ("RUNNING", workflows.planner_stage(self.state), "build", "default"),
            (
                self.state["status"],
                self.state["next_stage"],
                workflows.kind(self.state),
                self.state["workflow"]["source"],
            ),
        )
        self.assertNotIn("completed_at", self.state)
        self.assertTrue(self.state["task"].startswith("Fix them.\n"))
        self.assertIn("Review pr-184.patch before I merge it.", self.state["task"])
        turn = follow_up.current(self.state)
        self.assertEqual(
            ("Fix them.", "review", "Review pr-184.patch before I merge it."),
            (turn["say"], turn["previous"]["workflow"], turn["previous"]["task"]),
        )
        self.assertEqual(
            (["F1", "F2"], ["S1"]),
            (
                [f["id"] for f in turn["previous"]["review"]["blocking"]],
                [f["id"] for f in turn["previous"]["review"]["advisory"]],
            ),
        )
        # The findings stand in for requirements: the build goes straight to the Planner, planned from them.
        self.assertEqual(workflows.planner_stage(self.state), self.state["workflow"]["then"])
        self.assertIsNotNone(follow_up.review_findings(self.state))

    def requirements_flow(self):
        """The run's saved flow starts every turn at Requirements, which names the next job."""
        self.state["settings"] = {"roles": {"requirements": {"model": "r"}}}

    def test_follow_up_archives_the_finished_assignment_before_showing_or_planning_the_next_turn(self):
        for requirements in (False, True):
            for assigned_at in (None, "2026-11-14T00:00:00+00:00"):
                with self.subTest(requirements=requirements, assigned_at=assigned_at):
                    state = copy.deepcopy(self.state)
                    if requirements:
                        state["settings"] = {"roles": {"requirements": {"model": "r"}}}
                    old = {"id": "prior-task", "objective": "Old task label"}
                    if assigned_at:
                        old["assigned_at"] = assigned_at
                    state["current_task"] = old
                    follow_up.accept(state, "New task request", self.workspace, "2026-11-15T00:00:00+00:00")
                    self.assertIsNone(run_view.view(state, workspace=self.workspace)["current_task"])
                    label = status_view.record(state, timestamp=100)["text"]
                    self.assertNotIn("Old task label", label)
                    self.assertIn("New task request", label)
                    self.assertEqual(old, state["task_archive"][-1])
                    self.assertIn("New task request", state["task"])
                    self.assertIn("Review pr-184.patch", state["task"])
                    state["current_task"] = {"id": "new-task", "objective": "New assignment"}
                    self.assertIn("New assignment", status_view.record(state, timestamp=101)["text"])

    def test_new_follow_up_updates_progress_even_when_the_stage_is_unchanged(self):
        self.requirements_flow()
        follow_up.accept(self.state, "First follow-up", self.workspace, "t1")
        self.assertIn("First follow-up", status_view.record(self.state, timestamp=100)["text"])
        first_stage = self.state["next_stage"]
        self.state["status"] = "TASK_COMPLETE"
        follow_up.accept(self.state, "Second follow-up", self.workspace, "t2")
        self.assertEqual(first_stage, self.state["next_stage"])
        self.assertIn("Second follow-up", status_view.record(self.state, timestamp=101)["text"])

    def test_requirements_reads_the_new_message_with_the_earlier_turn_as_context(self):
        self.requirements_flow()
        follow_up.accept(self.state, "Fix them.", self.workspace, "t1")
        self.assertEqual(("requirements_gather", None), (self.state["next_stage"], workflows.kind(self.state)))
        self.assertEqual(
            {
                "message": "Fix them.",
                "previous_workflow": "review",
                "previous_request": "Review pr-184.patch before I merge it.",
                "previous_review": {"verdict": "request_changes", "blocking": 2, "advisory": 1},
                "previous_result": "Review complete: 2 blocking findings, 1 advisory findings.\n"
                "Report: review/findings.json",
                "previous_changed": ["review/findings.json"],
            },
            workflows.follow_up(self.state),
        )
        workflows.from_requirements(self.state, {"job": "build", "intended_outcome": "Act on the findings"})
        self.assertEqual(workflows.planner_stage(self.state), self.state["next_stage"])
        self.assertIsNone(workflows.follow_up(self.state))

    def finished_build(self):
        """A build that finished: its plan, the result the person saw, and a file it changed."""
        self.requirements_flow()
        self.state["stages"] = [began(self.workspace)]
        write(self.workspace, "app/greet.py")
        self.state.update(
            task="Reject empty names in greet.",
            workflow={"kind": "build", "reason": "a change", "signals": [], "source": "model", "then": "draft_plan"},
            final_decision={"report": {"summary": "greet now rejects empty names; tests/test_greet.py covers it."}},
            goal_contract={
                "revision": 1,
                "hash": "h",
                "body": {
                    "acceptance_criteria": [
                        {
                            "id": "C1",
                            "criterion": "Empty names are rejected",
                            "verification_method": "tests/test_greet.py",
                        }
                    ]
                },
            },
        )
        self.state.pop("review")

    def test_a_question_after_a_build_reaches_requirements_with_what_the_build_did(self):
        """2026-11-16: a person asking about finished work ("what did you change?") was answered from the
        request text alone; Requirements now gets the finished turn's result, changed files and plan."""
        self.finished_build()
        follow_up.accept(self.state, "What did you change, and was it tested?", self.workspace, "t1")
        context = workflows.follow_up(self.state)
        self.assertEqual("What did you change, and was it tested?", context["message"])
        self.assertEqual("greet now rejects empty names; tests/test_greet.py covers it.", context["previous_result"])
        self.assertEqual(["app/greet.py"], context["previous_changed"])
        self.assertEqual(
            [{"criterion": "Empty names are rejected", "checked_by": "tests/test_greet.py"}], context["previous_plan"]
        )
        # The prompt Requirements is launched with carries it, with the rule for answering from it.
        self.state.update(
            version=3,
            task_id="t",
            iteration=1,
            answers={},
            user_events=[],
            history=[],
            sessions={},
            settings={
                "joint_planning": True,
                "roles": {
                    role: {"model": role[0]}
                    for role in ("requirements", "planner", "plan_reviewer", "builder", "tester")
                }
                | {"task_planner": {"model": "a", "engine": "codex"}},
            },
        )
        prompt, _ = autoplanner.context(self.state, "requirements_gather", self.workspace / "state.json")
        self.assertIn('"previous_result":"greet now rejects empty names', prompt)
        self.assertIn('"previous_changed":["app/greet.py"]', prompt)
        self.assertIn("follow_up.previous_result is what the finished job told the user", " ".join(prompt.split()))
        self.assertIn(
            "follow_up.earlier_turns, when present, is the conversation before that", " ".join(prompt.split())
        )

    def test_a_second_question_sees_the_answer_to_the_first(self):
        self.finished_build()
        follow_up.accept(self.state, "Why this way?", self.workspace, "t1")
        workflows.from_requirements(self.state, {"job": "discuss"})
        self.state.update(status="TASK_COMPLETE", answer={"answer": "A guard keeps callers simple."})
        follow_up.accept(self.state, "Could it raise instead?", self.workspace, "t2")
        self.assertEqual("A guard keeps callers simple.", workflows.follow_up(self.state)["previous_result"])

    def test_a_later_question_sees_every_earlier_answer_in_the_conversation(self):
        """Owner decision 2026-11-18: "go with your first option" names an answer from several turns back.
        Before, Requirements saw only the newest finished turn's result."""
        self.finished_build()
        answers = ["A guard keeps callers simple.", "Raising moves the check to every caller."]
        follow_up.accept(self.state, "Why this way?", self.workspace, "t1")
        for at, (answer, say) in enumerate(
            zip(answers, ["Could it raise instead?", "Go with your first option."], strict=True)
        ):
            workflows.from_requirements(self.state, {"job": "discuss"})
            self.state.update(status="TASK_COMPLETE", answer={"answer": answer})
            follow_up.accept(self.state, say, self.workspace, f"t{at + 2}")
        context = workflows.follow_up(self.state)
        self.assertEqual("Go with your first option.", context["message"])
        self.assertEqual("Raising moves the check to every caller.", context["previous_result"])
        self.assertEqual(
            [
                {
                    "message": "Reject empty names in greet.",
                    "result": "greet now rejects empty names; tests/test_greet.py covers it.",
                },
                {"message": "Why this way?", "result": "A guard keeps callers simple."},
            ],
            context["earlier_turns"],
        )
        self.assertNotIn("earlier_turns_omitted", context)

    def test_the_earlier_conversation_is_bounded_and_absent_after_one_turn(self):
        def turn(say, result):
            return {"say": say, "previous": {"task": "First request", "chat_response": result}}

        self.assertEqual({}, workflows.earlier_context([turn("Second", "first answer")]))
        turns = [turn(f"Message {index}", "r" * (workflows.EARLIER_RESULT_CHARS + 5)) for index in range(12)]
        turns[3]["say"] = " "  # a turn whose message is empty names nothing
        turns[5]["previous"]["chat_response"] = ""  # nor a result the person was not shown
        context = workflows.earlier_context(turns)
        self.assertEqual(workflows.EARLIER_TURNS, len(context["earlier_turns"]))
        self.assertEqual(2, context["earlier_turns_omitted"])
        self.assertEqual({"message": "Message 4"}, context["earlier_turns"][2])
        self.assertEqual(workflows.EARLIER_RESULT_CHARS, len(context["earlier_turns"][0]["result"]))
        self.assertTrue(context["earlier_turns"][0]["result"].endswith("…"))

    def test_the_finished_turn_reaches_requirements_bounded(self):
        previous = {
            "chat_response": "x" * (workflows.RESULT_CHARS + 50),
            "wrote": [f"f{i}.py" for i in range(workflows.CHANGED_PATHS + 5)],
            "plan": [{"criterion": f"C{i}", "checked_by": ""} for i in range(workflows.PLAN_CRITERIA + 3)],
        }
        context = workflows.outcome_context(previous)
        self.assertEqual(workflows.RESULT_CHARS, len(context["previous_result"]))
        self.assertTrue(context["previous_result"].endswith("…"))
        self.assertEqual(workflows.CHANGED_PATHS, len(context["previous_changed"]))
        self.assertEqual(5, context["previous_changed_more"])
        self.assertEqual(workflows.PLAN_CRITERIA, len(context["previous_plan"]))
        self.assertEqual({"criterion": "C0"}, context["previous_plan"][0])
        # A turn that saved nothing adds nothing.
        self.assertEqual({}, workflows.outcome_context({"chat_response": " ", "wrote": [], "plan": []}))

    def test_the_planner_gets_the_findings_only_when_the_next_job_builds_or_fixes(self):
        self.assertIsNone(follow_up.review_findings(self.state))
        self.requirements_flow()
        follow_up.accept(self.state, "Fix them.", self.workspace, "t1")
        self.assertIsNone(follow_up.review_findings(self.state))  # Requirements has not named the job yet
        for kind, wanted in (("build", True), ("bugfix", True), ("discuss", False), ("review", False)):
            state = copy.deepcopy(self.state)
            workflows.from_requirements(state, {"job": kind})
            findings = follow_up.review_findings(state)
            with self.subTest(kind=kind):
                self.assertEqual(wanted, findings is not None)
                if findings:
                    self.assertEqual(
                        ("review/findings.json", "pr-184.patch", ["F1", "F2"]),
                        (findings["report_path"], findings["change_patch"], [f["id"] for f in findings["blocking"]]),
                    )

    def test_the_planner_plans_from_the_findings(self):
        subprocess.run(["git", "init", "-q"], cwd=self.workspace, check=True)
        self.state.update(
            version=3,
            stages=[],
            task_id="t",
            iteration=1,
            answers={},
            user_events=[],
            history=[],
            sessions={},
            settings={
                "joint_planning": True,
                "roles": {
                    role: {"model": role[0]}
                    for role in ("requirements", "planner", "plan_reviewer", "builder", "tester")
                }
                | {"task_planner": {"model": "a", "engine": "codex"}},
            },
        )
        follow_up.accept(self.state, "Fix them.", self.workspace, "t1")
        workflows.from_requirements(self.state, {"job": "build"})
        prompt, _ = autoplanner.context(self.state, "draft_plan", self.workspace / "state.json")
        self.assertIn(autoplanner.REVIEW_FINDINGS_RULE, prompt)
        self.assertIn("technical_approach", autoplanner.REVIEW_FINDINGS_RULE)
        self.assertIn("<change_patch> applied as the proof baseline", prompt)
        self.assertIn('"review_findings"', prompt)
        self.assertIn("Timeout resends without asking the registry", prompt)
        workflows.from_requirements(self.state, {"job": "discuss"})
        other, _ = autoplanner.context(self.state, "draft_plan", self.workspace / "state.json")
        self.assertNotIn(autoplanner.REVIEW_FINDINGS_RULE, other)

    def test_only_a_finished_run_takes_a_follow_up_and_the_message_must_say_something(self):
        for status in (
            "RUNNING",
            "WAITING_FOR_USER",
            "AWAITING_GOAL_APPROVAL",
            "PAUSED_INVALID_OUTPUT",
            "PAUSED_DESIGN_CONFLICT",
            "BLOCKED_HUMAN",
        ):
            state = {**copy.deepcopy(self.state), "status": status}
            before = copy.deepcopy(state)
            # The refusal names what such a run takes instead, an answer first.
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(ValueError, "continues a finished run.*--answer.*--feedback.*--resume-paused"),
            ):
                follow_up.accept(state, "Fix them.", self.workspace, "t1")
            self.assertEqual(before, state)
        with self.assertRaisesRegex(ValueError, "nonempty"):
            follow_up.accept(self.state, "   ", self.workspace, "t1")

    def test_a_follow_up_to_another_job_keeps_the_run_s_first_stage(self):
        state = {**copy.deepcopy(self.state), "workflow": {"kind": "discuss", "then": "requirements_gather"}}
        state.pop("review")
        follow_up.accept(state, "Now build it.", self.workspace, "t1")
        self.assertEqual("requirements_gather", state["workflow"]["then"])
        self.assertNotIn("review", follow_up.current(state)["previous"])

    def test_a_later_follow_up_goes_back_to_the_run_s_first_stage(self):
        self.requirements_flow()
        follow_up.accept(self.state, "Fix them.", self.workspace, "t1")
        workflows.from_requirements(self.state, {"job": "build"})
        self.state.update(status="TASK_COMPLETE", completed_at="t2")
        follow_up.accept(self.state, "Now add a retry for .org.", self.workspace, "t3")
        self.assertEqual("requirements_gather", self.state["next_stage"])
        self.assertEqual(2, len(self.state["turns"]))

    def test_follow_up_supplies_saved_user_basis_without_approving_or_relaxing_other_changes(self):
        body = {
            "required_behaviors": ["Preserve exact case."],
            "scope_exclusions": [],
            "constraints": [],
            "important_failure_cases": [],
            "permission_boundaries": ["No network."],
            "acceptance_criteria": [
                {
                    "id": "C1",
                    "criterion": "Original behavior passes.",
                    "verification_method": "guard: test_original",
                    "human_review": False,
                }
            ],
        }
        approval = {"kind": "goal_approval", "token": "r3:old"}
        self.state.update(
            goal_contract={
                "body": body,
                "revision": 3,
                "hash": "old",
                "approval_status": "approved",
                "approval_event": approval,
            },
            user_events=[approval],
            automatic_capacity_recoveries=[{"attempt": "kept"}],
            settings={"max_iterations": 6},
        )
        original = copy.deepcopy(self.state)
        message = "Add ignore_case=True for casefolding; preserve exact case by default."
        follow_up.accept(self.state, message, self.workspace, "t1")
        self.assertEqual(1, len(self.state.get("brief_feedback", [])), "Follow-up lacks saved provenance")
        [event] = self.state.get("brief_feedback", [])
        self.assertEqual((message, "r3:old", "t1"), (event["text"], event["contract_token"], event["at"]))
        self.assertTrue(revision.saved_user_basis(self.state, "user_feedback", event["id"]))
        self.assertEqual([approval, event], self.state["user_events"])
        for key in ("goal_contract", "automatic_capacity_recoveries", "settings"):
            self.assertEqual(original[key], self.state[key])
        after = copy.deepcopy(body)
        after["required_behaviors"] = ["Preserve exact case by default; casefold when ignore_case=True."]
        change = {
            "item": body["required_behaviors"][0],
            "change": "reworded",
            "basis": "user_feedback",
            "answer_id": event["id"],
            "replacement": after["required_behaviors"][0],
        }
        self.assertEqual([change], revision.revision_guard(self.state, after, [change], "draft_plan"))
        for fault in ("forged_id", "missing_event", "undeclared_permission", "undeclared_criterion"):
            state, proposed, declared = copy.deepcopy((self.state, after, [change]))
            if fault == "forged_id":
                declared[0]["answer_id"] = "feedback-invented"
            elif fault == "missing_event":
                state["user_events"] = [approval]
            elif fault == "undeclared_permission":
                proposed["permission_boundaries"] = ["Allow network."]
            else:
                proposed["acceptance_criteria"] = []
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                revision.revision_guard(state, proposed, declared, "draft_plan")

    def test_a_turn_records_where_its_stages_start_and_its_receipt(self):
        self.state["stages"] = [stage("recognize_workflow"), stage("review_change")]
        follow_up.accept(self.state, "Fix them.", self.workspace, "t1")
        turn = follow_up.current(self.state)
        self.assertEqual((2, self.state["brief_feedback"][-1]["id"]), (turn["stage_index"], turn["event_id"]))
        self.assertTrue(turn["event_id"].startswith("feedback-"))

    def test_a_design_planned_through_the_full_pipeline_carries_the_documents_its_turn_wrote(self):
        """Every task goes through the full pipeline (#3010), so a design job has no Designer record; its
        turn's Markdown documents are still carried, so "Build it." names that design to check."""
        start = began(self.workspace)
        write(self.workspace, "docs/design/cache.md")
        write(self.workspace, "docs/design/README.md")
        write(self.workspace, "app/notes.txt")
        state = finished_design(self.workspace, [start, stage("builder"), stage("tester")])
        del state["design_review"]
        self.assertEqual(
            {"mode": "propose", "documents": ["docs/design/cache.md"]}, follow_up.carried_design(state, self.workspace)
        )
        follow_up.accept(state, "Build it.", self.workspace, "t1")
        self.assertEqual(
            {"mode": "propose", "documents": ["docs/design/cache.md"]}, state["turns"][-1]["previous"]["design"]
        )
        # A design turn that wrote no document carries nothing, and another job's run carries no design.
        (self.workspace / "docs" / "design" / "cache.md").unlink()
        empty = finished_design(self.workspace, [began(self.workspace), stage("builder")])
        del empty["design_review"]
        self.assertIsNone(follow_up.carried_design(empty, self.workspace))
        empty["workflow"]["kind"] = "build"
        self.assertIsNone(follow_up.carried_design(empty, self.workspace))

    def test_a_turn_s_changes_are_what_it_left_in_the_workspace_including_set_aside_attempts(self):
        write(self.workspace, "app/old.py")
        first = began(self.workspace)  # the first request begins, and changes app/old.py
        (self.workspace / "app" / "old.py").write_text("changed\n")
        start = began(self.workspace)  # the design turn begins
        # An abandoned Builder wrote the design and the runner kept its edits ("workspace edits
        # retained"); the fresh Builder after it changed nothing. A read-only stage's stray write
        # was put back by the runner, so it is not in the workspace.
        write(self.workspace, "docs/design/cache.md")
        stages = [
            first,
            stage("tester"),
            start,
            stage("review_design", "app/stray.py", rejected=True),
            stage("builder", "docs/design/cache.md", rejected=True, abandoned=True),
            stage("builder"),
        ]
        turn = {"at": "t0", "say": "Design it.", "stage_index": 2, "previous": {}}
        state = finished_design(self.workspace, stages, turns=[turn])
        self.assertEqual(["docs/design/cache.md"], follow_up.turn_changes(state, self.workspace))
        self.assertEqual(
            {"mode": "propose", "documents": ["docs/design/cache.md"]}, follow_up.carried_design(state, self.workspace)
        )
        # The first request starts at 0; a turn saved before stage_index existed, or whose snapshot
        # cannot be read, attributes nothing.
        self.assertEqual(
            ["app/old.py", "docs/design/cache.md"],
            follow_up.turn_changes(finished_design(self.workspace, stages), self.workspace),
        )
        unknown = copy.deepcopy(state)
        unknown["turns"][0].pop("stage_index")
        self.assertEqual([], follow_up.turn_changes(unknown, self.workspace))
        Path(start["before_ref"]).unlink()
        self.assertEqual([], follow_up.turn_changes(state, self.workspace))

    def test_the_next_turn_knows_what_the_previous_job_wrote_and_its_task_names_it(self):
        discussion = {
            **finished_design(self.workspace, []),
            "task": "In-process or shared?",
            "workflow": {"kind": "discuss", "then": "requirements_gather"},
            "answer": {"answer": "shared", "note_path": "docs/decisions/cache.json", "questions": []},
        }
        discussion.pop("design_review")
        cases = {
            "discussion": (
                discussion,
                ["docs/decisions/cache.json"],
                "(discuss; it wrote docs/decisions/cache.json): In-process or shared?",
            ),
            "review": (self.state, [], "(review; it wrote review/findings.json): Review"),
            "design": (
                finished_design(self.workspace, []),
                ["docs/design/cache.md"],
                "(design; it wrote docs/design/cache.md): Shared it is",
            ),
            # At most eight paths are named.
            "build": (
                {**finished_design(self.workspace, []), "workflow": {"kind": "build"}},
                [f"app/m{n}.py" for n in range(10)],
                "(build; it wrote app/m0.py, app/m1.py, app/m2.py, app/m3.py, app/m4.py, app/m5.py, "
                "app/m6.py, app/m7.py and 2 more): Shared it is",
            ),
        }
        for name, (state, writes, said) in cases.items():
            with self.subTest(name):
                state = copy.deepcopy(state)
                if writes:  # the turn begins, then writes these
                    state["stages"] = [began(self.workspace)]
                    write(self.workspace, *writes)
                follow_up.accept(state, "Go on.", self.workspace, "t1")
                self.assertEqual(writes or ["review/findings.json"], follow_up.current(state)["previous"]["wrote"])
                self.assertIn(said, state["task"])

    def test_a_design_turn_carries_the_documents_it_wrote_and_a_review_its_report(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "secret.md").write_text("not in this repository\n")
        built = [began(self.workspace)]
        write(
            self.workspace,
            "docs/design/cache.md",
            "docs/design/README.md",
            "docs/design/Readme.MD",
            "docs/design/notes.txt",
        )
        # A link is refused wherever it points: outside the workspace, or to the design itself.
        (self.workspace / "docs" / "design" / "linked.md").symlink_to(Path(outside.name) / "secret.md")
        (self.workspace / "docs" / "design" / "alias.md").symlink_to("cache.md")
        state = finished_design(self.workspace, built)
        follow_up.accept(state, "Build it.", self.workspace, "t1")
        self.assertEqual(
            {"mode": "propose", "documents": ["docs/design/cache.md"]}, follow_up.current(state)["previous"]["design"]
        )
        (self.workspace / "review").mkdir(exist_ok=True)
        (self.workspace / "review" / "design-review.json").write_text(
            json.dumps(
                {
                    "design_under_review": "docs/design/cache.md",
                    "verdict": "request_changes",
                    "concerns": [
                        {
                            "id": "F1",
                            "area": "ordering",
                            "severity": "blocking",
                            "summary": "order lost",
                            "evidence": "e",
                            "example": "x",
                            "probe": "",
                        },
                        {"id": "F2", "area": "ops", "severity": "advisory", "summary": "no owner", "evidence": "e"},
                    ],
                    "questions": [{"id": "Q1", "question": "Per domain or per registry?", "options": ["a", "b"]}],
                }
            )
        )
        review = {
            **finished_design(self.workspace, [stage("review_design")]),
            "design_review": {
                "mode": "review",
                "report_path": "review/design-review.json",
                "blocking": 1,
                "advisory": 1,
                "questions": 1,
                "verdict": "request_changes",
            },
        }
        before = copy.deepcopy(review)
        follow_up.accept(review, "Ordering is per-domain.", self.workspace, "t1")
        # The whole report, so the Architect can revise it; a report from before revisions is revision 1.
        concern = lambda **fields: {
            "id": "",
            "area": "",
            "severity": "",
            "status": "open",
            "resolution": "",
            "summary": "",
            "evidence": "",
            "example": "",
            "probe": "",
            **fields,
        }
        self.assertEqual(
            {
                "mode": "review",
                "report_path": "review/design-review.json",
                "design_under_review": "docs/design/cache.md",
                "verdict": "request_changes",
                "summary": "",
                "satisfied": [],
                "concerns": [
                    concern(
                        id="F1", area="ordering", severity="blocking", summary="order lost", evidence="e", example="x"
                    ),
                    concern(id="F2", area="ops", severity="advisory", summary="no owner", evidence="e"),
                ],
                "blocking": [{"id": "F1", "area": "ordering", "summary": "order lost"}],
                "advisory": [{"id": "F2", "area": "ops", "summary": "no owner"}],
                "questions": [{"id": "Q1", "question": "Per domain or per registry?", "options": ["a", "b"]}],
                "revision": 1,
                "revisions": [],
            },
            follow_up.current(review)["previous"]["design"],
        )
        for unreadable in ("{not json", "[]"):
            (self.workspace / "review" / "design-review.json").write_text(unreadable)
            unread = copy.deepcopy(before)
            with (
                self.subTest(unreadable),
                self.assertRaisesRegex(ValueError, "design review's report review/design-review.json cannot be read"),
            ):
                follow_up.accept(unread, "Ordering is per-domain.", self.workspace, "t1")
            self.assertEqual(before, unread)
        # Another job's run carries no design.
        self.assertIsNone(follow_up.carried_design(self.state, self.workspace))

    def test_a_design_review_edited_since_the_architect_wrote_it_is_not_carried(self):
        """The reply revises the Architect's report, so a report changed by hand is refused, state unchanged."""
        (self.workspace / "review").mkdir(exist_ok=True)
        text = (
            json.dumps(
                {"design_under_review": "docs/design/cache.md", "verdict": "approve", "concerns": [], "questions": []}
            )
            + "\n"
        )
        (self.workspace / "review" / "design-review.json").write_text(text)
        review = {
            **finished_design(self.workspace, [stage("review_design")]),
            "design_review": {
                "mode": "review",
                "report_path": "review/design-review.json",
                "blocking": 0,
                "advisory": 0,
                "questions": 0,
                "verdict": "approve",
                "report_sha256": hashlib.sha256(text.encode()).hexdigest(),
            },
        }
        follow_up.accept(copy.deepcopy(review), "Looks good.", self.workspace, "t1")
        (self.workspace / "review" / "design-review.json").write_text(text.replace("approve", "request_changes"))
        before = copy.deepcopy(review)
        with self.assertRaisesRegex(ValueError, "review/design-review.json changed since the Architect's review"):
            follow_up.accept(review, "Looks good.", self.workspace, "t1")
        self.assertEqual(before, review)

    def test_an_unreadable_review_report_is_refused(self):
        (self.workspace / "review" / "findings.json").write_text("{not json")
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            follow_up.accept(self.state, "Fix them.", self.workspace, "t1")
        self.assertEqual(before, self.state)

    def test_completed_review_turn_records_authenticated_review_artifact_metadata_and_skips_unproven_files(self):
        run_dir = self.workspace / ".autocode/runs/review-turn"
        run_dir.mkdir(parents=True)
        # Start cleanly without review/findings.json in Turn 1's before snapshot.
        report = self.workspace / "review/findings.json"
        report.unlink()
        before_ref = run_dir / "start.before.json"
        util.atomic_json(before_ref, util.snapshot(self.workspace))

        plan = body()
        plan["milestones"] = [
            {
                "id": "M1",
                "objective": "Review",
                "acceptance_criteria": ["C1"],
                "affected_paths": ["review/findings.json"],
            }
        ]
        contract = {"task_id": "t", "revision": 1, "body": plan}
        contract["hash"] = util.digest(contract)
        approval = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(contract)}
        contract.update(approval_status="approved", approval_event=approval, origin="draft_plan")

        payload = json.dumps({"verdict": "request_changes", "findings": FINDINGS}) + "\n"
        report.write_text(payload)
        report.chmod(0o644)
        expected_mode = stat.S_IMODE(report.lstat().st_mode)
        expected_sha = hashlib.sha256(payload.encode()).hexdigest()

        base_state = {
            "version": 3,
            "status": "TASK_COMPLETE",
            "phase": "COMPLETE",
            "next_stage": None,
            "completed_at": "t0",
            "task": "Review pr-184.patch",
            "settings": {},
            "workspace": str(self.workspace),
            "run_dir": str(run_dir),
            "workflow": {"kind": "review", "reason": "review", "signals": [], "source": "model", "then": "draft_plan"},
            "goal_contract": contract,
            "user_events": [approval],
        }
        after = scope.snapshot(self.workspace, base_state)
        after_ref = run_dir / "builder.after.json"
        util.atomic_json(after_ref, after)
        base_state["stages"] = [
            {"stage": "requirements_gather", "exit_code": 0, "before_ref": str(before_ref)},
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": contract["hash"],
                "source_revision": after["revision"],
                "before_ref": str(before_ref),
                "after_ref": str(after_ref),
            },
        ]
        base_state["validation"] = {
            "verdict": "PASS",
            "source_revision": after["revision"],
            "contract_hash": contract["hash"],
            "contract_revision": contract["revision"],
        }

        # 1) Authentic regular file written by Turn 1 is recorded with exact sha256, mode, kind="file", and provenance.
        clean = copy.deepcopy(base_state)
        follow_up.accept(clean, "Fix them.", self.workspace, "t1")
        self.assertEqual(
            [
                {
                    "path": "review/findings.json",
                    "sha256": expected_sha,
                    "mode": expected_mode,
                    "kind": "file",
                    "provenance": {
                        "source": "validated_turn",
                        "contract_hash": contract["hash"],
                        "source_revision": after["revision"],
                        "before_ref": str(before_ref),
                        "after_ref": str(after_ref),
                    },
                }
            ],
            follow_up.current(clean)["previous"].get("review_artifacts"),
        )

        # 2) Post-completion edit or unrelated sibling under review/ is never authenticated.
        (self.workspace / "review/extra.json").write_text("{}\n")
        with_extra = copy.deepcopy(base_state)
        follow_up.accept(with_extra, "Fix them.", self.workspace, "t1")
        self.assertEqual(
            ["review/findings.json"],
            [row["path"] for row in follow_up.current(with_extra)["previous"].get("review_artifacts") or []],
        )
        (self.workspace / "review/extra.json").unlink()

        report.write_text(payload + "edited\n")
        tampered = copy.deepcopy(base_state)
        follow_up.accept(tampered, "Fix them.", self.workspace, "t1")
        self.assertNotIn("review_artifacts", follow_up.current(tampered)["previous"])

        # 3) Symlink or hardlink pointing to identical bytes is never authenticated.
        mirror = run_dir / "mirror.json"
        mirror.write_text(payload)
        mirror.chmod(expected_mode)
        report.unlink()
        report.symlink_to(mirror)
        linked = copy.deepcopy(base_state)
        follow_up.accept(linked, "Fix them.", self.workspace, "t1")
        self.assertNotIn("review_artifacts", follow_up.current(linked)["previous"])

        report.unlink()
        os.link(mirror, report)
        hardlinked = copy.deepcopy(base_state)
        follow_up.accept(hardlinked, "Fix them.", self.workspace, "t1")
        self.assertNotIn("review_artifacts", follow_up.current(hardlinked)["previous"])

        # 4) Unauthenticated legacy state["review"] without report_sha256 records no review_artifacts.
        report.unlink()
        report.write_text(payload)
        legacy_unhashed = copy.deepcopy(self.state)
        follow_up.accept(legacy_unhashed, "Fix them.", self.workspace, "t1")
        self.assertNotIn("review_artifacts", follow_up.current(legacy_unhashed)["previous"])


class FollowUpTranscriptTests(unittest.TestCase):
    """The finished turn's result is shown once where the follow-up was said.

    A live discuss chat (2026-11-22) showed the first answer as two AutoCode bubbles above the
    follow-up question: the turn record retained the result (turns[].previous.chat_response) and
    the event retained it again (assistant_reply), and the transcript rendered both copies.
    """

    ANSWER = (
        "Having read through the repo, my honest take: it's an unusually disciplined piece of "
        "engineering. In short: a serious, well-governed bet that agent output should be "
        "verified, not believed."
    )
    QUESTION = "what would u improve about autocode?"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.workspace),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.test",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "seed",
            ],
            check=True,
        )
        self.state = {
            "status": "TASK_COMPLETE",
            "phase": "COMPLETE",
            "next_stage": None,
            "completed_at": "t0",
            "task": "what do u think abt autocode",
            "settings": {"spec_first": True},
            "workspace": str(self.workspace),
            "workflow": {
                "kind": "discuss",
                "reason": "a question about this project",
                "signals": [],
                "source": "model",
                "then": "requirements_gather",
            },
            "answer": {
                "answer": self.ANSWER,
                "evidence": [{"claim": "Read while answering", "source": "RELIABILITY.md"}],
            },
            "requirements_handoff": {
                "report": {"job": "discuss", "summary": "The user asked what I think.", "assistant_reply": self.ANSWER}
            },
        }

    def test_the_finished_discuss_answer_is_shown_once_above_the_follow_up(self):
        follow_up.accept(self.state, self.QUESTION, self.workspace, "t1")
        texts = [row["text"] for row in chat_history.messages(self.state)]
        self.assertEqual(1, sum(1 for text in texts if "verified, not believed" in text), texts)
        said = next(index for index, text in enumerate(texts) if "verified, not believed" in text)
        asked = next(index for index, text in enumerate(texts) if self.QUESTION in text)
        self.assertLess(said, asked, "the finished turn's result stands above the question that follows it")

    def test_a_finished_turns_requirements_prose_is_not_re_served_with_the_follow_up(self):
        # The build's Requirements prose was already shown where it was spoken (the confirmation
        # exchange); a follow-up after the finished build must not serve it a second time.
        intro = "I'll add JSON serialization of versions to this library."
        state = finished_review(self.workspace)
        state["settings"] = {"spec_first": True}
        state["requirements_handoff"] = {
            "report": {"job": "build", "summary": "Serialization for versions.", "assistant_reply": intro}
        }
        state["user_events"] = [
            {
                "kind": "answer",
                "id": "requirements-review-1",
                "question_id": "requirements-review-1",
                "actor": "user_cli",
                "text": "plan",
                "assistant_reply": intro,
            }
        ]
        follow_up.accept(state, "Fix them.", self.workspace, "t1")
        texts = [row["text"] for row in chat_history.messages(state)]
        self.assertEqual(1, sum(1 for text in texts if intro in text), texts)
        self.assertEqual(1, sum(1 for text in texts if "Review complete" in text), texts)


class PlanAfreshArchiveTests(unittest.TestCase):
    """A build of the design the previous turn proposed moves that turn's plan records to their histories."""

    def test_only_records_the_earlier_job_holds_move_to_their_histories(self):
        state = {
            "turns": [{"say": "Build it.", "previous": {"design": {"mode": "propose"}}}],
            "requirements_handoff": {"id": "r1"},
            "planning": {},
            "current_task": None,
            "requirements_history": [{"id": "r0"}],
        }
        follow_up.plan_afresh(state)
        self.assertEqual([{"id": "r0"}, {"id": "r1"}], state["requirements_history"])
        self.assertNotIn("requirements_handoff", state)
        # Empty records stay where they are and are not archived.
        self.assertEqual({}, state["planning"])
        self.assertIsNone(state["current_task"])
        self.assertNotIn("planning_history", state)
        self.assertNotIn("task_archive", state)
        self.assertEqual(["requirements_handoff"], state["turns"][-1]["fresh_plan"]["archived"])


if __name__ == "__main__":
    unittest.main()
