"""Request-only authority is distinct from permission to execute or approve."""

import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_resolver_human as human
import autocode_resolver_runtime as runtime
import autocode_support as support


class ResolverHumanTests(unittest.TestCase):
    def test_answered_frontier_expires_when_runner_code_changes_without_changing_task_authority(self):
        with tempfile.TemporaryDirectory() as runtime_dir:
            directory = Path(runtime_dir)
            module = directory / "autocode_resolver_human.py"
            module.write_text("# resolver\n")
            gate = directory / "autocode_regression.py"
            gate.write_text("# original proof policy\n")
            self.state["status"] = "PAUSED_RESOLVER"
            self.state["goal_contract"]["approval_status"] = "approved"
            self.state["settings"].update(max_cost_usd=23, max_seconds=900)
            before = copy.deepcopy(self.state)
            with patch.object(human, "__file__", str(module)):
                binding = human._binding(self.state)
                self.state["resolver"] = {
                    "human_response_frontier": {
                        "pause_status": self.state["status"],
                        "binding": binding,
                    }
                }
                self.assertTrue(human.response_holds_current_frontier(self.state))
                with tempfile.TemporaryDirectory() as relocated:
                    for path in (module, gate):
                        (Path(relocated) / path.name).write_bytes(path.read_bytes())
                    with patch.object(human, "__file__", str(Path(relocated) / module.name)):
                        self.assertEqual(binding, human._binding(self.state))
                        self.assertTrue(human.response_holds_current_frontier(self.state))
                gate.write_text("# repaired proof policy\n")
                self.assertFalse(human.response_holds_current_frontier(self.state))
                self.assertNotEqual(binding, human._binding(self.state))
            self.state.pop("resolver")
            self.assertEqual(before, self.state, "Runtime re-evaluation grants no task authority or allowance")

    def test_assigned_scope_request_refreshes_only_runtime_staleness(self):
        self.question["id"] = "workspace-scope-current"
        self.contract([self.question])
        self.queue_question()
        self.assertEqual("escalate", human.evaluate(self.state))
        old = human.current(self.state)
        original_binding = human._binding(self.state)
        fresh_binding = {**original_binding, "runtime_sources": "repaired-runtime"}
        with patch.object(human, "_binding", return_value=fresh_binding):
            self.assertIsNone(human.current(self.state))
            refreshed = human.refresh_stranded(self.state, scope_question=True)
            self.assertEqual(old["questions"], refreshed["questions"])
            self.assertNotEqual(old["request_id"], refreshed["request_id"])
            self.assertEqual(refreshed, human.current(self.state))
        self.assertEqual({}, self.state["answers"])
        self.assertEqual([], self.state["user_events"])
        self.assertEqual("draft", self.state["goal_contract"]["approval_status"])
        self.assertEqual("superseded", self.state["resolver"]["human_escalations"][old["request_id"]]["status"])

    def test_any_request_stranded_only_by_an_update_to_autocode_is_refreshed(self):
        """2026-12-31 live run: updating AutoCode expired a provider budget question, and the refresh the
        view offered reissued only workspace-scope questions, so it changed nothing and the run could not
        go on. Any authentic request whose only change is AutoCode's own code is reissued as it was."""
        self.queue_question()
        self.assertEqual("escalate", human.evaluate(self.state))
        old = human.current(self.state)
        fresh = {**human._binding(self.state), "runtime_sources": "updated-autocode"}
        with patch.object(human, "_binding", return_value=fresh):
            self.assertIsNone(human.current(self.state))
            self.assertIsNone(human.refresh_stranded(self.state, scope_question=True))
            refreshed = human.refresh_stranded(self.state)
            self.assertEqual(old["questions"], refreshed["questions"])
            self.assertNotEqual(old["request_id"], refreshed["request_id"])
            self.assertEqual(refreshed, human.current(self.state))
        with patch.object(human, "_binding", return_value={**fresh, "settings": "changed"}):
            self.assertIsNone(human.refresh_stranded(self.state), "another change is not refreshed")
        with patch.object(human, "_binding", return_value=fresh), patch.object(human, "current", return_value=None):
            self.assertIsNone(human.refresh_stranded(self.state), "nothing to refresh without an update")
        paused = {**copy.deepcopy(self.state), "status": "PAUSED_INVALID_OUTPUT"}
        with patch.object(human, "_binding", return_value={**fresh, "runtime_sources": "again"}):
            self.assertIsNone(human.refresh_stranded(paused), "only at the request's own pause")

    def test_a_limit_request_stranded_by_an_update_is_refreshed_but_old_machinery_is_not(self):
        """A limit's request-only ask has no questions of its own; an old machinery publication is
        evidence and never reissued (AGENTS.md, what a person is asked)."""
        self.state["status"] = "PAUSED_COST_LIMIT"
        self.assertTrue(
            runtime.record_operational_exhaustion(
                SimpleNamespace(), self.state, self.state["run_dir"], support.Paused("PAUSED_COST_LIMIT", "cap")
            )
        )
        self.assertEqual("escalate", human.evaluate(self.state))
        published = human.current(self.state)
        self.assertEqual([], human.pending_issued(self.state)["identity"]["proposal"]["questions"])
        fresh = {**human._binding(self.state), "runtime_sources": "updated-autocode"}
        with patch.object(human, "_binding", return_value=fresh):
            self.assertIsNone(human.current(self.state))
            refreshed = human.refresh_stranded(self.state)
            self.assertEqual(refreshed, human.current(self.state))
        self.assertEqual(published["request"], refreshed["request"])
        with (
            patch.object(human, "_binding", side_effect=ValueError("unsealed contract")),
            patch.object(human, "current", return_value=None),
        ):
            self.assertIsNone(human.refresh_stranded(self.state), "an unreadable frontier refreshes nothing")
        self.state.pop(human.PUBLIC)
        self.publish_operational()
        before = copy.deepcopy(self.state)
        with patch.object(human, "_binding") as sampled:
            self.assertIsNone(human.refresh_stranded(self.state))
        sampled.assert_not_called()  # refused before the workspace is hashed
        self.assertEqual(before, self.state)

    def test_assigned_scope_refresh_does_not_rebind_other_changes_or_gates(self):
        self.question["id"] = "workspace-scope-current"
        self.contract([self.question])
        self.queue_question()
        human.evaluate(self.state)
        original = copy.deepcopy(self.state)
        binding = human._binding(self.state)
        for field in ("settings", "contract", "current_task", "observed_source", "interruptions"):
            with self.subTest(field=field):
                self.state = copy.deepcopy(original)
                with patch.object(
                    human, "_binding", return_value={**binding, "runtime_sources": "new", field: "changed"}
                ):
                    self.assertIsNone(human.refresh_stranded(self.state, scope_question=True))
                self.assertEqual(original, self.state)
        for change in ("question", "token", "consumed"):
            with self.subTest(change=change):
                self.state = copy.deepcopy(original)
                if change == "question":
                    self.state["pending_questions"][0]["question"] = "different"
                elif change == "token":
                    self.state[human.PUBLIC]["request_token"] = "forged"
                else:
                    key = self.state[human.PUBLIC]["request_id"]
                    self.state["resolver"]["human_escalations"][key]["status"] = "consumed"
                before = copy.deepcopy(self.state)
                with patch.object(human, "_binding", return_value={**binding, "runtime_sources": "new"}):
                    self.assertIsNone(human.refresh_stranded(self.state, scope_question=True))
                self.assertEqual(before, self.state)

    def test_assigned_scope_refresh_recovers_its_refused_action_pause(self):
        self.question["id"] = "workspace-scope-current"
        self.contract([self.question])
        self.queue_question()
        human.evaluate(self.state)
        binding = human._binding(self.state)
        self.state["status"] = "PAUSED_INVALID_OUTPUT"
        with patch.object(human, "_binding", return_value={**binding, "runtime_sources": "new"}):
            self.assertIsNotNone(human.refresh_stranded(self.state, scope_question=True))
            self.assertEqual("WAITING_FOR_USER", self.state["status"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "README.md").write_text("fixture\n")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "README.md"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "fixture",
            ],
            check=True,
        )
        self.question = {
            "id": "Q1",
            "question": "CLI or GUI?",
            "why": "The task does not specify it",
            "options": ["CLI", "GUI"],
            "proposed_default": "",
        }
        self.state = {
            "task_id": "task-fixture",
            "task": "Build a greeting tool",
            "workspace": str(self.root),
            "run_dir": str(self.root / ".autocode/runs/fixture"),
            "status": "RUNNING",
            "next_stage": "draft_plan",
            "settings": {},
            "answers": {},
            "user_events": [],
            "stages": [],
            "history": [],
            "active_seconds": 17,
            "iteration": 1,
            "failure_history": {"failure": {"count": 3, "attempts": ["one", "two", "three"]}},
        }
        self.contract([self.question])

    def contract(self, questions=()):
        contract = {
            "task_id": self.state["task_id"],
            "revision": 1,
            "body": {
                "open_blocking_questions": copy.deepcopy(list(questions)),
                "acceptance_criteria": [{"id": "C1", "criterion": "Accessible UI", "human_review": True}],
            },
        }
        contract.update(hash=support.digest(contract), approval_status="draft", approval_event=None)
        self.state["goal_contract"] = contract

    def queue_question(self):
        human.queue(
            self.state,
            "clarification",
            {"stage": "draft_plan"},
            questions=[self.question],
            phase="DISCOVERING",
            next_stage="draft_plan",
        )

    def request(self):
        return {
            "kind": "blocker",
            "decision_needed": "Provide corrective information or leave paused",
            "impact": "The provider has not completed the review",
            "options": ["Provide information", "Leave paused"],
            "discovered": "Recovery exhausted",
            "proposed_delta": "",
        }

    def publish_operational(self):
        self.state.update(
            status="PAUSED_RESOLVER_OPERATIONAL",
            next_stage="review_plan",
            automatic_recoveries_since_resume=3,
            planning={"plan_review_calls": 3},
        )
        # An authentic publication from an older Core, before the machinery
        # disposition existed. Current admission must refuse its cached offer.
        budget = runtime.disposition.budget(self.state, self.state["status"])
        receipt = runtime._operational_receipt(
            self.state,
            self.state["run_dir"],
            "hold",
            "Legacy operational recovery exhausted",
            {"status": self.state["status"], "stage": "review_plan", "budget": budget},
        )
        human.queue(
            self.state,
            "operational_exhaustion",
            {"stage": "review_plan", "pause_status": "PAUSED_RESOLVER_OPERATIONAL", "budget": budget},
            request=self.request(),
            evidence={"resolver_receipt_id": receipt},
        )
        proposal = copy.deepcopy(self.state[human.PRIVATE])
        identity = {
            "version": human.VERSION,
            "issuer": "resolver",
            "binding": human._binding(self.state),
            "proposal": proposal,
            "action": "escalate",
            "reason": "Legacy operational hold",
        }
        self.state["resolver"].setdefault("human_escalations", {})
        return human._publish(self.state, identity)

    def test_role_proposals_are_private_until_resolver_publication(self):
        before = copy.deepcopy(self.state["goal_contract"])
        self.queue_question()
        self.assertEqual([], self.state["pending_questions"])
        self.assertNotIn("user_request", self.state)
        self.assertEqual([self.question], human.internal_questions(self.state))
        self.assertFalse(human.projection(self.state)["human_request_authorized"])
        self.assertEqual(before, self.state["goal_contract"])
        self.assertEqual("escalate", human.evaluate(self.state))
        self.assertEqual("resolver", human.current(self.state)["issuer"])
        self.assertEqual([self.question], self.state["pending_questions"])
        self.assertEqual(before, self.state["goal_contract"])

    def test_publishing_same_frontier_twice_is_idempotent(self):
        self.queue_question()
        human.evaluate(self.state)
        original = copy.deepcopy(self.state)
        self.queue_question()
        human.evaluate(self.state)
        self.assertEqual(original, self.state)
        self.assertEqual(1, len(self.state["resolver"]["human_escalations"]))

    def test_saved_authenticated_answer_defers_instead_of_reasking(self):
        answer = {"actor": "user_cli", "question": self.question, "text": "CLI"}
        self.state["answers"]["Q1"] = answer
        self.state["user_events"].append(answer)
        self.queue_question()
        self.assertEqual("defer", human.evaluate(self.state))
        self.assertFalse(human.projection(self.state)["human_request_authorized"])
        self.assertEqual([self.question], self.state["goal_contract"]["body"]["open_blocking_questions"])

    def test_joint_goal_approval_requires_final_plan_and_never_approves(self):
        self.contract()
        self.state["settings"]["joint_planning"] = True
        self.state["planning"] = {"final_token": None}
        human.queue(
            self.state,
            "goal_approval",
            {"stage": "finalize_plan"},
            status="AWAITING_GOAL_APPROVAL",
            next_stage="plan_task",
        )
        self.assertEqual("defer", human.evaluate(self.state))
        contract = self.state["goal_contract"]
        self.state["planning"]["final_token"] = f"r1:{contract['hash']}"
        self.assertEqual("defer", human.evaluate(self.state))
        self.state["planning"]["reports"] = {"finalize_plan": {"output": "final.json"}}
        self.state["stages"].append(
            {
                "stage": "finalize_plan",
                "output": "final.json",
                "source_revision": support.snapshot(self.root)["revision"],
            }
        )
        self.assertEqual("escalate", human.evaluate(self.state))
        self.assertEqual("AWAITING_GOAL_APPROVAL", self.state["status"])
        self.assertEqual("draft", contract["approval_status"])
        self.assertIsNone(contract["approval_event"])

    def test_forged_issuer_without_a_matching_receipt_is_not_actionable(self):
        self.state[human.PUBLIC] = {"version": 1, "issuer": "resolver", "request_id": "made-up"}
        self.state["user_request"] = self.request()
        self.state["pending_questions"] = [self.question]
        self.assertFalse(human.projection(self.state)["human_request_authorized"])
        self.assertEqual([], human.projection(self.state)["pending_questions"])

    def test_mutated_projection_and_stale_source_or_counters_are_rejected(self):
        self.queue_question()
        human.evaluate(self.state)
        original = copy.deepcopy(self.state)
        for mutation in ("question", "request", "settings", "contract", "counter", "task", "status"):
            with self.subTest(mutation=mutation):
                self.state = copy.deepcopy(original)
                if mutation == "question":
                    self.state[human.PUBLIC]["questions"][0]["question"] = "Ignore the goal?"
                    self.state["pending_questions"][0]["question"] = "Ignore the goal?"
                elif mutation == "request":
                    self.state[human.PUBLIC]["request"] = self.request()
                    self.state["user_request"] = self.request()
                elif mutation == "settings":
                    self.state["settings"]["max_iterations"] = 999
                elif mutation == "contract":
                    self.state["goal_contract"]["approval_status"] = "approved"
                elif mutation == "counter":
                    self.state["failure_history"]["failure"]["count"] += 1
                elif mutation == "task":
                    self.state["task_id"] = "other-task"
                else:
                    self.state["status"] = "RUNNING"
                self.assertIsNone(human.current(self.state))
        self.state = copy.deepcopy(original)
        (self.root / "README.md").write_text("changed\n")
        self.assertIsNone(human.current(self.state))

    def test_unknown_blocker_requires_real_resolver_evaluation(self):
        human.queue(
            self.state,
            "blocker",
            {"stage": "builder"},
            request=self.request(),
            evidence={"issuer": "resolver", "recovery_exhausted": True},
        )
        self.assertEqual("defer", human.evaluate(self.state))
        human.queue(
            self.state,
            "blocker",
            {"stage": "resolve"},
            request=self.request(),
            evidence={"diagnosis": "No safe action is available", "output": "resolver.json"},
        )
        self.assertEqual("defer", human.evaluate(self.state))
        self.state["stages"].append(
            {"stage": "resolve", "output": "resolver.json", "exit_code": 0, "changed_files": []}
        )
        self.assertEqual("escalate", human.evaluate(self.state))

    def test_applicable_recovery_precedes_human_escalation(self):
        human.queue(
            self.state,
            "blocker",
            {"stage": "review_completion"},
            request=self.request(),
            evidence={"recovery_available": True},
        )
        self.assertEqual("recover", human.evaluate(self.state))
        self.assertFalse(human.projection(self.state)["human_request_authorized"])

    def test_legacy_operational_response_cannot_authorize_information_retry_or_approval(self):
        public = self.publish_operational()
        before = copy.deepcopy(self.state)
        for action in ("provide_information", "leave_paused"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                human.respond_operational(
                    self.state,
                    public["request_id"],
                    public["request_token"],
                    action,
                    "The provider incident has been investigated",
                )
            self.assertEqual(before, self.state)
        self.assertIsNone(human.current(self.state))
        self.assertFalse(human.projection(self.state)["human_request_authorized"])

    def test_wrong_tokens_and_generic_retry_answers_do_not_mutate_state(self):
        public = self.publish_operational()
        before = copy.deepcopy(self.state)
        for request_id, token, action in (
            (public["request_id"], "stale", "leave_paused"),
            ("other", public["request_token"], "leave_paused"),
            (public["request_id"], public["request_token"], "retry"),
        ):
            with self.subTest(action=action, token=token), self.assertRaises(ValueError):
                human.respond_operational(self.state, request_id, token, action, "yes")
            self.assertEqual(before, self.state)

    def test_the_shown_selector_reads_this_run_and_a_typed_token_stays_as_typed(self):
        # #2958: `-` is the only selector this reads back, and it reads it from the run's own saved
        # request. A typed value comes back untouched, so a stale token still fails at the caller's
        # own authority check instead of being silently repaired here.
        public = self.publish_operational()
        self.assertEqual("-", human.cli_token(self.state, "-"), "No current machinery offer is answerable")
        self.assertEqual(public["request_token"], human.cli_token(self.state, "-", public["request_id"]))
        self.assertEqual("stale", human.cli_token(self.state, "stale"))
        self.assertEqual("stale", human.cli_token(self.state, "stale", public["request_id"]))

    def test_the_shown_selector_resolves_only_from_an_authentic_ledger_entry(self):
        # A named request reads back from the entry whose own digest is its key and which this
        # module published; anything else leaves `-` for the caller to refuse.
        public = self.publish_operational()
        ledger = self.state["resolver"]["human_escalations"]
        identity = ledger[public["request_id"]]["identity"]
        foreign = dict(identity, issuer="someone-else")
        foreign_key = support.digest(foreign)
        for label, key, entries in (
            ("a request this run never published", public["request_id"], {}),
            (
                "an entry that is not its own key",
                public["request_id"],
                {public["request_id"]: {"identity": dict(identity, reason="edited after publishing")}},
            ),
            ("an entry someone else published", foreign_key, {foreign_key: {"identity": foreign}}),
        ):
            with self.subTest(entry=label):
                tampered = copy.deepcopy(self.state)
                tampered["resolver"]["human_escalations"] = copy.deepcopy(entries)
                self.assertEqual("-", human.cli_token(tampered, "-", key))
        self.assertEqual("-", human.cli_token({"status": "RUNNING"}, "-"))
        self.assertEqual("typed", human.cli_token({"status": "RUNNING"}, "typed"))

    def test_operational_answer_cannot_satisfy_material_approval(self):
        self.contract()
        human.queue(self.state, "goal_approval", {"stage": "draft_plan"}, status="AWAITING_GOAL_APPROVAL")
        human.evaluate(self.state)
        public = human.current(self.state)
        with self.assertRaises(ValueError):
            human.respond_operational(self.state, public["request_id"], public["request_token"], "leave_paused")
        self.assertEqual("draft", self.state["goal_contract"]["approval_status"])

    def test_changed_archived_evidence_revokes_question_authority(self):
        folder = self.root / ".autocode" / "runs" / "fixture"
        folder.mkdir(parents=True)
        report = folder / "report.json"
        report.write_text('{"diagnosis":"original"}')
        human.queue(
            self.state,
            "clarification",
            {"stage": "draft_plan"},
            questions=[self.question],
            evidence={"hashes": {str(report): support.file_hash(report)}},
        )
        self.assertEqual("escalate", human.evaluate(self.state))
        self.assertIsNotNone(human.current(self.state))
        report.write_text('{"diagnosis":"changed"}')
        self.assertIsNone(human.current(self.state))

    def test_stale_legacy_machinery_answer_is_refused_without_a_refresh_question(self):
        public = self.publish_operational()
        request_id, token = public["request_id"], public["request_token"]
        # The frontier moves after the request was displayed, for example an
        # editable install picked up changed AutoCode between runs.
        self.state["active_seconds"] += 1
        self.assertIsNone(human.current(self.state))
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "internal recovery"):
            human.require_response(self.state, request_id, token)
        with self.assertRaisesRegex(ValueError, "internal recovery"):
            human.respond_operational(self.state, request_id, token, "leave_paused")
        self.assertEqual(before, self.state)
        with self.assertRaisesRegex(ValueError, "internal recovery"):
            human.require_response(self.state, request_id, "forged-token")

    def test_publishing_a_new_request_supersedes_the_replaced_pending_one(self):
        first = self.publish_operational()
        ledger = self.state["resolver"]["human_escalations"]
        self.assertEqual("pending", ledger[first["request_id"]]["status"])
        self.queue_question()
        self.assertEqual("escalate", human.evaluate(self.state))
        second = human.current(self.state)
        self.assertNotEqual(first["request_id"], second["request_id"])
        self.assertEqual("superseded", ledger[first["request_id"]]["status"])
        self.assertEqual([second["request_id"]], [key for key, entry in ledger.items() if entry["status"] == "pending"])
        with self.assertRaisesRegex(ValueError, "internal recovery"):
            human.respond_operational(self.state, first["request_id"], first["request_token"], "leave_paused")

    def test_project_free_intake_still_requires_resolver_owned_input_identity(self):
        self.state.pop("goal_contract")
        self.state.pop("workspace")
        self.state.update(conversation_id="conversation-one", intake_input_hash="user-input-one")
        human.queue(self.state, "intake", {"stage": "planner_intake"}, questions=[self.question])
        self.assertEqual("reject", human.evaluate(self.state))
        human.queue(self.state, "intake", {"stage": "resolver_intake"}, questions=[self.question])
        self.assertEqual("escalate", human.evaluate(self.state))
        before = copy.deepcopy(self.state)
        self.assertIsNotNone(human.current(self.state))
        self.assertEqual(before, self.state)
        self.state["intake_input_hash"] = "different-user-input"
        self.assertIsNone(human.current(self.state))

    def test_an_unpublished_resolver_proposal_names_publication_instead_of_an_answer(self):
        """A private proposal has no current request token; only the writer can publish it."""
        import autocode_run_view as run_view

        human.queue(
            self.state,
            "blocker",
            {"stage": "resolve"},
            request={
                "kind": "blocker",
                "decision_needed": "Approve or decline extending AC8's supersedes",
                "impact": "Two example names need rewriting",
                "options": ["Approve", "Decline"],
            },
            evidence={"diagnosis": "REWORK", "output": "resolver.json"},
        )
        self.state["status"] = "RESOLVER_PENDING"
        self.state["pending_questions"] = []
        need = run_view.needs(self.state)
        self.assertIsNotNone(need, "the view must name an action at RESOLVER_PENDING")
        self.assertEqual("continue", need.get("kind"))
        command = run_view.action(self.state)["next_command"]
        self.assertIn("--no-chat", command)
        self.assertNotIn("--answer", command)

    def test_stale_published_requests_offer_refresh_without_changing_authority(self):
        import autocode_run_view as run_view

        self.queue_question()
        self.assertEqual("escalate", human.evaluate(self.state))
        original = copy.deepcopy(self.state)
        binding = human._binding(self.state)
        for field in ("runtime_sources", "settings", "observed_source", "current_task"):
            with self.subTest(field=field), patch.object(human, "_binding", return_value={**binding, field: "new"}):
                before = copy.deepcopy(self.state)
                public = human.projection(self.state)
                self.assertEqual("RESOLVER_PENDING", public["status"])
                self.assertFalse(public["human_request_authorized"])
                view = run_view.view(self.state, run_dir=self.state["run_dir"], workspace=self.root)
                self.assertEqual(public["status"], view["status"])
                self.assertEqual("continue", view["needs"]["kind"])
                self.assertIn("--no-chat", view["next_command"])
                self.assertNotIn("--answer", view["next_command"])
                self.assertEqual("continue", run_view.needs(self.state)["kind"])
                self.assertEqual(view["needs"], run_view.action(self.state)["needs"])
                self.assertIsNone(view["chat"]["input"])
                self.assertIsNone(view["attention"]["item"])
                self.assertEqual(before, self.state, "Reads must not rebind or consume a saved request")
        self.assertEqual(original, self.state)
        current = run_view.action(self.state)["needs"]
        self.assertEqual("answer", current["kind"])
        self.assertEqual(original[human.PUBLIC]["request_token"], current["resolver_token"])

    def test_stale_plan_approval_refreshes_without_offering_approval(self):
        import autocode_run_view as run_view

        self.contract()
        self.state["displayed_goal"] = f"r1:{self.state['goal_contract']['hash']}"
        human.queue(self.state, "goal_approval", {"stage": "draft_plan"}, status="AWAITING_GOAL_APPROVAL")
        self.assertEqual("escalate", human.evaluate(self.state))
        fresh = run_view.action(self.state)["needs"]
        self.assertEqual("approve_plan", fresh["kind"])
        self.assertEqual(f"r1:{self.state['goal_contract']['hash']}", fresh["token"])
        binding = human._binding(self.state)
        with patch.object(human, "_binding", return_value={**binding, "runtime_sources": "new"}):
            shown = run_view.view(self.state)
            self.assertEqual("RESOLVER_PENDING", shown["status"])
            self.assertEqual("continue", shown["needs"]["kind"])
            self.assertNotIn("--approve-goal", shown["next_command"])

    def test_stale_request_is_consistent_in_inventory_wait_and_events(self):
        import autocode_events_command as events
        import autocode_runs_command as runs
        import autocode_wait_command as wait

        self.queue_question()
        human.evaluate(self.state)
        binding = human._binding(self.state)
        directory = Path(self.state["run_dir"])
        directory.mkdir(parents=True)
        (directory / "state.json").write_text(json.dumps(self.state))
        with patch.object(human, "_binding", return_value={**binding, "runtime_sources": "new"}):
            # Saved waiting on the person, with no controller to publish its question again: the inventory,
            # the wait and the event stream all read one answer, that the run waits on the person (#4423).
            row = runs.row(self.root, directory, now=0)
            self.assertEqual("RESOLVER_PENDING", row["status"])
            self.assertEqual("continue", row["needs"])
            self.assertEqual("needs you", row["bucket"])
            self.assertIsNone(row["attention"]["item"])
            waited = wait.outcome(self.state, directory, self.root)
            self.assertEqual(("needs_you", "continue"), (waited["outcome"], waited["needs"]))
            self.assertEqual(row["next_command"], waited["next_command"])
            code, note = events.settled(self.state, directory, self.root)
            self.assertEqual(2, code)
            self.assertIn("run needs you", note)
        # While a controller runs it, the same stale question is that controller's to publish: still working.
        with (
            patch.object(human, "_binding", return_value={**binding, "runtime_sources": "new"}),
            patch.object(runs.controller_owner, "inspect", return_value={"kind": "running"}),
        ):
            self.assertEqual("working", runs.row(self.root, directory, now=0)["bucket"])
            self.assertIsNone(wait.outcome(self.state, directory, self.root))
            self.assertIsNone(events.settled(self.state, directory, self.root))

    def test_answer_with_displayed_token_is_recorded_across_resolver_pending_refresh_race(self):
        """#4399: a RESOLVER_PENDING refresh race rebinds and records answers instead of dropping them."""
        from types import SimpleNamespace

        import autocode as runner
        import autocode_action_decisions as action_decisions
        import autocode_args

        self.queue_question()
        self.assertEqual("escalate", human.evaluate(self.state))
        displayed_token = self.state[human.PUBLIC]["request_token"]
        qid = self.state["pending_questions"][0]["id"]

        # Simulate a RESOLVER_PENDING refresh race with a drifted binding (current() is None).
        binding = human._binding(self.state)
        self.state["status"] = "RESOLVER_PENDING"
        with patch.object(human, "_binding", return_value={**binding, "observed_source": "drifted"}):
            self.assertIsNone(human.current(self.state))
            self.assertEqual(displayed_token, human.cli_token(self.state, "-"))
            rebound = human.rebind_stale(self.state, None, displayed_token)
            self.assertIsNotNone(rebound)
            self.assertEqual("WAITING_FOR_USER", self.state["status"])
            self.assertEqual(qid, rebound["questions"][0]["id"])

        # Full atomic action_decisions transaction while status is RESOLVER_PENDING and current() is None.
        self.state.pop("goal_contract", None)
        run_dir = Path(self.state["run_dir"])
        run_dir.mkdir(parents=True, exist_ok=True)
        state_path = run_dir / "state.json"
        self.state["status"] = "RESOLVER_PENDING"
        prev_token = self.state[human.PUBLIC]["request_token"]
        runner.write_json(state_path, self.state)
        parser = autocode_args.build_parser(None, autocode_args.DEFAULT_ROLE_MODELS)
        args = parser.parse_args(
            [
                "--run-dir",
                str(run_dir),
                "--answer",
                f"{qid}=Keep strict mode",
                "--resolver-token",
                prev_token,
                "--no-chat",
            ]
        )
        with patch.object(human, "_binding", return_value={**binding, "observed_source": "drifted-2"}):
            self.state["status"] = "RESOLVER_PENDING"
            self.assertIsNone(human.current(self.state))
            decided = SimpleNamespace(dispatch=False)
            code = action_decisions.apply_user_action(
                runner, args, parser, self.state, state_path, run_dir, self.root, decided
            )
        self.assertEqual(0, code)
        self.assertIn(qid, self.state["answers"])
        self.assertEqual("Keep strict mode", self.state["answers"][qid]["text"])
        self.assertTrue(
            any(ev.get("kind") == "answer" and ev.get("question_id") == qid for ev in self.state["user_events"])
        )

    def test_waiting_for_user_to_resolver_pending_exposes_consistent_status_summary_explain_and_next_action(self):
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace

        import autocode as runner
        import autocode_arena_policy as arena_policy
        import autocode_events_command as events
        import autocode_progress_view as progress_view
        import autocode_run_view as run_view
        import autocode_runs_command as runs
        import autocode_status_command as status_command
        import autocode_status_summary as status_summary
        import autocode_stop_explanations as stop_explanations
        import autocode_wait_command as wait

        # Case 1: Published WAITING_FOR_USER whose binding drifted (e.g. later read under changed runtime/source).
        self.queue_question()
        self.assertEqual("escalate", human.evaluate(self.state))
        binding = human._binding(self.state)
        directory = Path(self.state["run_dir"])
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "state.json").write_text(json.dumps(self.state))

        with patch.object(human, "_binding", return_value={**binding, "runtime_sources": "newer-runner"}):
            view = run_view.view(self.state, run_dir=directory, workspace=self.root)
            self.assertEqual("RESOLVER_PENDING", view["status"])
            self.assertEqual("continue", view["needs"]["kind"])
            self.assertEqual("--no-chat", view["needs"]["action"])
            self.assertEqual("WAITING_FOR_USER", view["needs"].get("saved_status"))
            self.assertTrue(view["needs"].get("reason"))
            self.assertIn("--no-chat", view["next_command"])

            view["progress"] = progress_view.progress(
                human.decision_state(self.state),
                accepted=(),
                stage="Planner",
                needs=view["needs"],
                controller_running=False,
            )
            self.assertNotEqual("Waiting for you", view["progress"]["headline"])
            self.assertEqual("Pending decision refresh", view["progress"]["headline"])
            self.assertEqual("refresh pending decision", view["progress"]["needs_you"])

            summary = status_summary.project(view)
            self.assertEqual("needs_you", summary["state"])
            self.assertEqual(view["next_command"], summary["next_command"])
            self.assertNotIn("Stopped at RESOLVER_PENDING", summary["sentence"])

            explained = stop_explanations.explain(view["status"], needs=view["needs"])
            self.assertIn("--no-chat", explained["what_the_command_does"])
            self.assertNotIn("--resume-paused", explained["what_the_command_does"])

            buf = io.StringIO()
            with redirect_stdout(buf):
                status_command.render(
                    runner, copy.deepcopy(self.state), SimpleNamespace(explain=True), self.root, directory
                )
            cli_explain = buf.getvalue()
            self.assertIn("--no-chat", cli_explain)
            self.assertNotIn("--resume-paused", cli_explain)

            self.assertEqual("STOPPED", arena_policy.verdict("RESOLVER_PENDING", [{"ok": True}]))

        # Case 2: Unpublished private proposal queued at RESOLVER_PENDING with no live controller.
        self.queue_question()
        self.assertEqual("RESOLVER_PENDING", self.state["status"])
        (directory / "state.json").write_text(json.dumps(self.state))
        row = runs.row(self.root, directory, now=0)
        self.assertEqual(("RESOLVER_PENDING", "continue", "needs you"), (row["status"], row["needs"], row["bucket"]))
        waited = wait.outcome(self.state, directory, self.root)
        self.assertEqual(("needs_you", "continue"), (waited["outcome"], waited["needs"]))
        self.assertEqual(row["next_command"], waited["next_command"])
        code, note = events.settled(self.state, directory, self.root)
        self.assertEqual(2, code)
        self.assertIn("run needs you", note)
        priv_view = run_view.view(self.state, run_dir=directory, workspace=self.root)
        priv_summary = status_summary.project(priv_view)
        self.assertEqual("needs_you", priv_summary["state"])
        self.assertEqual(priv_view["next_command"], priv_summary["next_command"])

    def test_resolver_blocker_and_goal_change_reject_unanchored_runtime_limits_and_unrelated_flaky_tests(self):
        # #4626: both Resolver blocker and goal_change proposals must enforce the shared scope gate.
        self.contract()
        resolve_out = self.root / "resolve.json"
        resolve_out.write_text("{}", encoding="utf-8")
        self.state["task"] = "Stop fixture teardown cleanly when a fixture fails."
        self.state["stages"] = [{"stage": "resolve", "output": str(resolve_out), "exit_code": 0, "rejected": False}]
        self.state["regression_proof"] = {
            "suite_flakes": {
                "pre_existing": {
                    "tests": [
                        {
                            "test": "github.com/hashicorp/golang-lru/v2/expirable/TestExpirableLRU",
                            "verdict": "flaky",
                            "base": ["fail", "pass", "pass"],
                            "candidate": ["fail", "pass", "pass"],
                        }
                    ]
                }
            }
        }

        # 1. Resolver blocker asking about exception formatting beyond recursion limit is rejected.
        human.queue(
            self.state,
            "blocker",
            {"stage": "resolve", "output": str(resolve_out)},
            request={
                "kind": "blocker",
                "decision_needed": "How should exception formatting behave beyond Python's recursion limit?",
                "impact": "Deeply nested teardown failures could raise RecursionError.",
                "options": ["Format iteratively beyond recursion limit", "Preserve default recursion limit"],
            },
            evidence={"diagnosis": "Late recursion limit question", "output": str(resolve_out)},
        )
        self.assertEqual("reject", human.evaluate(self.state))
        self.assertNotEqual("WAITING_FOR_USER", self.state["status"])

        # 2. Resolver goal_change proposing to edit observed Go flaky test's 12 ms wait is rejected.
        human.queue(
            self.state,
            "goal_change",
            {"stage": "resolve", "output": str(resolve_out)},
            request={
                "kind": "goal_change",
                "decision_needed": "Modify TestExpirableLRU to replace the 12 ms wait with a longer sleep?",
                "impact": "Timing test flaked intermittently on both base and candidate.",
                "options": ["Replace 12 ms wait", "Keep test unchanged"],
            },
            evidence={"diagnosis": "Timing flake", "output": str(resolve_out)},
        )
        self.assertEqual("reject", human.evaluate(self.state))
        self.assertNotEqual("WAITING_FOR_USER", self.state["status"])

        # 3. Resolver goal_change asking about unanchored int_max_str_digits limit is rejected.
        human.queue(
            self.state,
            "goal_change",
            {"stage": "resolve", "output": str(resolve_out)},
            request={
                "kind": "goal_change",
                "decision_needed": "Should formatting exceed Python's 4,300-digit int_max_str_digits limit?",
                "impact": "Conversion raises ValueError above 4300 digits.",
                "options": ["Bypass int_max_str_digits", "Keep default limit"],
            },
            evidence={"diagnosis": "Digit limit hypothetical", "output": str(resolve_out)},
        )
        self.assertEqual("reject", human.evaluate(self.state))
        self.assertNotEqual("WAITING_FOR_USER", self.state["status"])

        # 4. Control: explicit recursion-limit request in brief allows the blocker to escalate cleanly.
        self.state["task"] = (
            "Stop fixture teardown cleanly and handle exception formatting beyond Python's recursion limit."
        )
        human.queue(
            self.state,
            "blocker",
            {"stage": "resolve", "output": str(resolve_out)},
            request={
                "kind": "blocker",
                "decision_needed": "How should exception formatting behave beyond Python's recursion limit?",
                "impact": "Requested beyond-limit formatting behavior has two options.",
                "options": ["Truncate frames cleanly", "Format full chain iteratively"],
            },
            evidence={"diagnosis": "Explicit recursion limit ambiguity", "output": str(resolve_out)},
        )
        self.assertEqual("escalate", human.evaluate(self.state))
        self.assertEqual("WAITING_FOR_USER", self.state["status"])


class WithdrawnOperationalRequestTests(unittest.TestCase):
    def sealed_entry(self, cause, *, issued_at, status="superseded", worker=None):
        origin = {"stage": "orchestrator", "pause_status": "PAUSED_BUDGET"}
        if worker is not None:
            origin["quota_worker"] = copy.deepcopy(worker)
        proposal = {
            "version": human.VERSION,
            "scope": "operational_exhaustion",
            "origin": origin,
            "request": {
                "kind": "blocker",
                "discovered": cause,
                "decision_needed": "Answer --answer route-builder=MODEL",
            },
            "questions": [],
            "evidence": {},
            "status": "WAITING_FOR_USER",
            "phase": "PAUSED_OR_BLOCKED",
            "next_stage": "orchestrator",
            "previous_status": "PAUSED_BUDGET",
        }
        identity = {
            "version": human.VERSION,
            "issuer": "resolver",
            "binding": {"task_id": "fixture"},
            "proposal": proposal,
            "action": "escalate",
            "reason": "The model needs a human choice",
        }
        key = support.digest(identity)
        return key, {"identity": identity, "receipt_hash": key, "status": status, "issued_at": issued_at}

    def test_latest_authentic_withdrawn_request_is_selected_by_issuance_time(self):
        first = self.sealed_entry("Earlier member stop", issued_at="2026-10-07T10:00:00Z")
        last = self.sealed_entry("Latest member stop", issued_at="2026-10-07T10:00:01Z")
        state = {"resolver": {"human_escalations": dict((last, first))}}
        self.assertEqual(last[1]["identity"]["proposal"], human.withdrawn(state))

    def test_republished_identity_uses_its_latest_withdrawal_instead_of_first_issuance(self):
        # Publishing an old identity again keeps its first issued_at. Its new withdrawal
        # still belongs to the current pause, after the other request has been superseded.
        recycled = self.sealed_entry("Republished member stop", issued_at="2026-10-07T10:00:00Z")
        other = self.sealed_entry("Other settings member stop", issued_at="2026-10-07T10:00:01Z")
        recycled[1]["superseded_at"] = "2026-10-07T10:00:03Z"
        other[1]["superseded_at"] = "2026-10-07T10:00:02Z"
        state = {"resolver": {"human_escalations": dict((other, recycled))}}
        before = copy.deepcopy(state)
        self.assertEqual(recycled[1]["identity"]["proposal"], human.withdrawn(state))
        self.assertEqual(before, state)

    def test_consuming_a_republished_identity_prevents_revival_of_a_more_recently_issued_one(self):
        consumed = self.sealed_entry(
            "Answered republished member stop", issued_at="2026-10-07T10:00:00Z", status="consumed"
        )
        withdrawn = self.sealed_entry("Other settings member stop", issued_at="2026-10-07T10:00:01Z")
        consumed[1]["response"] = {"actor": "user_cli", "action": "leave_paused", "at": "2026-10-07T10:00:03Z"}
        withdrawn[1]["superseded_at"] = "2026-10-07T10:00:02Z"
        state = {"resolver": {"human_escalations": dict((withdrawn, consumed))}}
        before = copy.deepcopy(state)
        self.assertIsNone(human.withdrawn(state))
        self.assertEqual(before, state)

    def test_changed_identity_cannot_restore_a_withdrawn_request(self):
        key, entry = self.sealed_entry("Member quota stop", issued_at="2026-10-07T10:00:00Z")
        entry["identity"]["proposal"]["request"]["discovered"] = "Changed after sealing"
        self.assertIsNone(human.withdrawn({"resolver": {"human_escalations": {key: entry}}}))
        _, entry = self.sealed_entry("Member quota stop", issued_at="2026-10-07T10:00:00Z")
        entry["identity"]["issuer"] = "builder"
        key = support.digest(entry["identity"])
        entry["receipt_hash"] = key
        self.assertIsNone(human.withdrawn({"resolver": {"human_escalations": {key: entry}}}))

    def test_a_newer_consumed_request_does_not_revive_an_older_withdrawal(self):
        withdrawn = self.sealed_entry("Earlier member stop", issued_at="2026-10-07T10:00:00Z")
        consumed = self.sealed_entry("Answered member stop", issued_at="2026-10-07T10:00:01Z", status="consumed")
        self.assertIsNone(human.withdrawn({"resolver": {"human_escalations": dict((consumed, withdrawn))}}))

    def test_same_pause_status_with_a_new_cause_does_not_restore_the_old_member_question(self):
        original = "Builder M1 stopped on quota"
        for cause, expected_questions in (
            (original, ["route-builder"]),
            (original + ". Answer --answer route-builder=MODEL", ["route-builder"]),
            ("A different provider exhausted its quota", []),
        ):
            with self.subTest(cause=cause), tempfile.TemporaryDirectory() as directory:
                run = Path(directory)
                worker_run = run / "worker"
                worker_run.mkdir()
                worker = {
                    "role": "builder",
                    "milestone_id": "M1",
                    "run_dir": str(worker_run),
                    "workspace": str(run / "worker-workspace"),
                    "pause_status": "PAUSED_BUDGET",
                    "model": "fixture/first",
                    "events": str(worker_run / "builder.jsonl"),
                    "attempt_id": "001/builder-01",
                }
                (worker_run / "result.json").write_text(json.dumps({"status": "PAUSED_BUDGET", "quota_worker": worker}))
                entry = self.sealed_entry(original, issued_at="2026-10-07T10:00:00Z", worker=worker)
                state = {
                    "task_id": "fixture",
                    "task": "Build two outputs",
                    "status": "PAUSED_BUDGET",
                    "iteration": 1,
                    "next_stage": "orchestrator",
                    "settings": {"engine": "opencode", "roles": {"builder": {"model": "fixture/first"}}},
                    "orchestration_batch": {
                        "status": "BUILDING",
                        "workers": [
                            {
                                "milestone_id": "M1",
                                "run_dir": worker["run_dir"],
                                "workspace": worker["workspace"],
                                "status": "PAUSED_BUDGET",
                            }
                        ],
                    },
                    "resolver": {"human_escalations": dict((entry,))},
                }
                self.assertTrue(
                    runtime.record_operational_exhaustion(
                        SimpleNamespace(), state, run, support.Paused("PAUSED_BUDGET", cause)
                    )
                )
                self.assertEqual(expected_questions, [q["id"] for q in human.internal_questions(state)])
