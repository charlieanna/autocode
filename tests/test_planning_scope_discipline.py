"""Every planning role receives the same limits on invented bug-fix scope."""

import copy
import json
import unittest
from unittest.mock import patch

import autocode_catalog_context as catalog_context
import ci_test_selection
from units import autoplanner as planner

from .test_prompt_rendering import STATE_PATH, fixed_state


class PlanningScopeDisciplineTests(unittest.TestCase):
    def test_reviewers_block_missing_observable_behavior_but_allow_implementation_details(self):
        for stage in ("review_plan", "finalize_plan", "plan_review", "plan_finalize"):
            for retained in (False, True):
                with self.subTest(stage=stage, retained=retained):
                    state = fixed_state()
                    state["phase"] = "PLANNING"
                    state["settings"]["adaptive_planning"] = True
                    if stage.startswith("plan_"):
                        state["settings"]["planning_flow"] = "v2"
                        state["settings"]["roles"]["planner"] = {"model": "fixed-model", "engine": "codex"}
                    if retained:
                        state["goal_contract"] = {
                            "revision": 1,
                            "hash": "saved-hash",
                            "body": {"acceptance_criteria": [{"id": "AC1", "criterion": "Preserve bytes."}]},
                        }
                    before = copy.deepcopy(state)
                    with (
                        patch.object(catalog_context, "context", return_value=None),
                        patch.object(planner, "workspace_inventory", return_value={"files": ["history.py"]}),
                        patch.object(planner.artifacts, "verify_predecessor", return_value=None),
                    ):
                        request = planner.prepare(state, stage, STATE_PATH, None)
                    instruction = " ".join(request.prompt.split("\nCURRENT HANDOFF DATA\n", 1)[0].split())
                    for rule in (
                        "OBSERVABLE PLAN COHERENCE",
                        "existing source or an explicit planned change",
                        "must invent an additional behavior",
                        "blocking concern",
                        "ordinary implementation details",
                        "Optional polish may remain non-blocking",
                    ):
                        self.assertTrue(rule in instruction, f"{stage} lacks {rule!r}")
                    self.assertEqual(before, state)

    def test_example_check_prompt_selects_its_rendered_request_regression(self):
        self.assertIn(
            "tests.test_planning_scope_discipline",
            ci_test_selection.dependencies("tools/prompts/fragments/autoplanner/example-check-rule.md"),
        )

    def test_scope_prompt_selects_its_rendered_request_regression(self):
        self.assertIn(
            "tests.test_planning_scope_discipline",
            ci_test_selection.dependencies("tools/prompts/fragments/goals/job-type-policy.md"),
        )

    def acceptance_stage_instructions(self):
        instructions = {}
        for stage in ("requirements_gather", "draft_plan", "revise_plan", "review_plan", "finalize_plan"):
            state = fixed_state()
            with (
                patch.object(catalog_context, "context", return_value=None),
                patch.object(planner, "workspace_inventory", return_value={"files": ["history.py"]}),
                patch.object(planner.artifacts, "verify_predecessor", return_value=None),
            ):
                prompt, _ = planner.context(state, stage, STATE_PATH)
            instructions[stage] = " ".join(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[0].split())
        return instructions

    def test_ac1_acceptance_stages_render_discriminating_policy(self):
        phrases = (
            "DISCRIMINATING CRITERIA",
            "what the original code does with the same input",
            "a check the original code fails, including on negative paths",
            "unknown command, usage error, missing function, ImportError",
            "removed while everything else stays",
            "run as installed, isolated from the source tree",
            "default discovery observed as the default collection",
            "the input boundary the parser applies",
            "call existing APIs as they work on the current code",
            "take each worked-example operand from the record the rule applies to",
            "reconcile the public contract with any broader helper the approach reuses",
            "a distinguishing example",
            "keep the confirmation summary consistent with the requirement rows",
            "do not prescribe a per-item pass over a whole collection for a bulk operation when one pass serves,"
            " unless the request requires it",
        )
        instructions = self.acceptance_stage_instructions()
        self.assertEqual(5, len(instructions))
        for stage, instruction in instructions.items():
            for phrase in phrases:
                with self.subTest(stage=stage, phrase=phrase):
                    self.assertIn(phrase, instruction)

    def test_ac2_plan_reviewer_blocks_criterion_a_baseline_passes(self):
        blocking = "raise a blocking concern naming the baseline or broken variant that passes it"
        operand = "taking each operand from the record the rule applies to"
        instructions = self.acceptance_stage_instructions()
        for stage, instruction in instructions.items():
            with self.subTest(stage=stage):
                if stage in ("review_plan", "finalize_plan"):
                    self.assertIn(blocking, instruction)
                    self.assertIn(operand, instruction)
                else:
                    self.assertNotIn(blocking, instruction)
                    self.assertNotIn(operand, instruction)
        self.assertIn(operand, " ".join(planner.EXAMPLE_CHECK_RULE.split()))

    def test_every_stage_that_asks_the_person_frames_questions_around_the_requested_behavior(self):
        """2026-11-24 live run: asked about "an order not yet delivered, or after the 30-day window",
        Requirements offered only "raise an error" or "return a rejection", though the request's
        intended answer was that an undelivered order has no window. Every stage that may ask the
        person reads one framing rule."""
        phrases = (
            "QUESTION FRAMING",
            "options that together include the behavior the request and the saved answers ask for",
            "never bundle two cases that could get different answers",
            "show it on one concrete input, so the person chooses between outcomes",
            "Ask every question you need in one report, not one round at a time",
        )
        for stage, instruction in self.acceptance_stage_instructions().items():
            for phrase in phrases:
                with self.subTest(stage=stage, phrase=phrase):
                    if stage == "review_plan":
                        self.assertNotIn(phrase, instruction)
                    else:
                        self.assertIn(phrase, instruction)

    def test_external_data_shapes_are_asked_not_guessed_into_the_plan(self):
        """2026-11-24 live run, "kibana should send a message/alert to a service which should analyze the logs
        and post to slack" in an empty repository: all 17 criteria were checked against mocks of Elasticsearch
        fields (service.name, log.level, error.stack_trace) and a Kibana body the Planner invented, and nobody
        was asked. An adaptive-engine plan left a real decision as "Flagged for the user to confirm at
        approval" inside its technical approach. Every stage that writes or checks criteria reads one rule;
        the Plan Reviewer blocks on it."""
        rule = (
            "EXTERNAL CONTRACTS",
            "the shape is the person's fact, not an engineering choice, even in an empty repository",
            "offering to take a pasted sample",
            "never writes a guessed field name, payload or response into the technical approach or a criterion",
            "proves agreement with the guess, not with the person's system",
            "never left as a note in the technical approach",
        )
        review = "raise a blocking concern when a criterion or the technical approach rests on the shape"
        for stage, instruction in self.acceptance_stage_instructions().items():
            for phrase in rule:
                with self.subTest(stage=stage, phrase=phrase):
                    self.assertIn(phrase, instruction)
            with self.subTest(stage=stage, review=True):
                if stage in ("review_plan", "finalize_plan"):
                    self.assertIn(review, instruction)
                else:
                    self.assertNotIn(review, instruction)

    def test_ac3_acceptance_policy_selects_rendered_prompt_regression(self):
        self.assertIn(
            "tests.test_planning_scope_discipline",
            ci_test_selection.dependencies("tools/autocode_acceptance_policy.py"),
        )

    def test_blocking_questions_require_a_connection_to_the_requested_defect(self):
        for stage in planner.PROMPTS:
            for adaptive in (False, True):
                with self.subTest(stage=stage, adaptive=adaptive):
                    state = fixed_state()
                    state["task"] = "A single-record lookup shows result code 0. Fix the history entry."
                    state["settings"]["adaptive_planning"] = adaptive
                    before = copy.deepcopy(state)
                    with (
                        patch.object(catalog_context, "context", return_value=None),
                        patch.object(planner, "workspace_inventory", return_value={"files": ["history.py"]}),
                        patch.object(planner.artifacts, "verify_predecessor", return_value=None),
                    ):
                        prompt, _ = planner.context(state, stage, STATE_PATH)
                    instruction, raw = prompt.split("\nCURRENT HANDOFF DATA\n", 1)
                    instruction = " ".join(instruction.split())
                    for rule in (
                        "Before adding a blocking question",
                        "connect the decision to the requested behavior",
                        "A nearby capability is not evidence",
                        "preserve its existing behavior",
                        "explicit user requirement",
                        "Missing incident evidence remains an uncertainty",
                    ):
                        self.assertTrue(rule in instruction, f"{stage} lacks {rule!r}")
                    self.assertEqual(before, state)
                    self.assertIn(before["task"], json.dumps(json.loads(raw)))

    def test_prompts_anchor_requirements_and_bound_runtime_limit_and_flake_questions(self):
        import autocode_acceptance_policy as acceptance_policy
        import autocode_plan_scope_replan as plan_scope_replan
        import autocode_prompts as prompts

        domain = " ".join(acceptance_policy.DOMAIN.split())
        self.assertIn("interpreter", domain.lower())
        self.assertIn("int_max_str_digits", domain)
        self.assertIn("recursion", domain.lower())
        self.assertIn("explicitly", domain.lower())

        instructions = self.acceptance_stage_instructions()
        for stage, instruction in instructions.items():
            with self.subTest(stage=stage):
                self.assertIn("interpreter", instruction.lower())
                self.assertIn("flaky", instruction.lower())
                self.assertIn("failing requirement", instruction.lower())

        for name, text in (
            ("plan_scope_replan", plan_scope_replan.REPLAN_PROMPT_RULE),
            ("stuck-investigation-02", prompts.get("stuck-investigation-02.md")),
            ("resolve-repair", prompts.get("resolve-repair.md")),
            ("prepare-02", prompts.get("fragments/autoresolver/prepare-02.md")),
        ):
            with self.subTest(prompt=name):
                self.assertIn("flaky", " ".join(text.split()).lower())

    def test_scripted_replay_refuses_unanchored_runtime_limit_hypotheticals_keeps_controls_and_ambiguity(self):
        import autocode_goal_lifecycle as lifecycle
        import autocode_goals as goals
        import autocode_resolver_human as human
        import autocode_run_view as run_view

        def make_state(task: str, *, answers=None) -> dict:
            return {
                "version": 3,
                "task_id": "t-4626",
                "task": task,
                "status": "RUNNING",
                "phase": "PLANNING",
                "next_stage": "draft_plan",
                "iteration": 1,
                "settings": {"joint_planning": True},
                "answers": dict(answers or {}),
                "user_events": [],
                "stages": [],
            }

        def make_draft(question: dict) -> dict:
            return {
                "intended_outcome": "Deliver the requested fix.",
                "intended_user": "Library user",
                "deliverables": ["Updated module and regression tests"],
                "required_behaviors": ["Fix the requested behavior."],
                "important_failure_cases": ["Preserve existing errors."],
                "scope_exclusions": [],
                "constraints": [],
                "permission_boundaries": ["Edit repository files only."],
                "accepted_assumptions": [],
                "delegated_decisions": [],
                "acceptance_criteria": [
                    {
                        "id": "C1",
                        "criterion": "Given the requested input; when invoked; then return the expected result.",
                        "verification_method": "test: test_requested_behavior",
                        "human_review": False,
                    }
                ],
                "open_blocking_questions": [question],
                "end_to_end_flow": [],
                "technical_approach": [],
                "milestones": [],
                "initial_task": {
                    "objective": "",
                    "affected_paths": [],
                    "kind": "none",
                    "milestone_id": "",
                    "requirements": [],
                    "acceptance_criteria": [],
                    "validation_plan": [],
                },
            }

        # 1a. Out-of-scope hypothetical: 401-digit example must not expand to Python's 4300-digit int_max_str_digits limit.
        digit_q = {
            "id": "q-digit-limit",
            "question": "Should intcomma support integers exceeding Python's 4300-digit int_max_str_digits conversion limit?",
            "why": "Decimal string conversion raises ValueError above 4300 digits.",
            "options": [
                "Bypass Python's int_max_str_digits limit for arbitrary digit counts",
                "Keep Python's default 4300-digit int_max_str_digits limit",
            ],
            "proposed_default": "Keep Python's default 4300-digit int_max_str_digits limit",
            "kind": "decision",
            "category": "behavior",
            "delegable": False,
        }
        brief_401 = "Fix intcomma so a 401-digit integer example such as 10**400 formats cleanly with commas."
        with self.assertRaisesRegex(ValueError, "interpreter|runtime|limit"):
            lifecycle.install_draft(make_state(brief_401), make_draft(digit_q), origin="planner_draft")

        # Same hypothetical in Requirements handoff is also refused.
        handoff_401 = {
            "requirements": [{"id": "R1", "text": "Format 401-digit integers.", "source_quote": brief_401}],
            "open_questions": [digit_q],
            "proposed_reframes": [],
            "proposed_assumptions": [],
            "ignored_statements": [],
        }
        with self.assertRaisesRegex(ValueError, "interpreter|runtime|limit"):
            goals.check_requirement_handoff(make_state(brief_401), handoff_401)

        # 1b. Out-of-scope hypothetical: fixture teardown bug must not expand to exception formatting beyond recursion limit.
        recursion_q = {
            "id": "q-recursion-limit",
            "question": "How should exception formatting behave beyond Python's recursion limit?",
            "why": "Deeply nested teardown failures could hit RecursionError.",
            "options": [
                "Format exceptions iteratively beyond Python's recursion limit",
                "Preserve Python's default recursion limit behavior",
            ],
            "proposed_default": "Preserve Python's default recursion limit behavior",
            "kind": "decision",
            "category": "behavior",
            "delegable": False,
        }
        brief_teardown = "Stop fixture teardown cleanly when a fixture setup or teardown error occurs."
        with self.assertRaisesRegex(ValueError, "interpreter|runtime|limit"):
            lifecycle.install_draft(make_state(brief_teardown), make_draft(recursion_q), origin="finalize_plan")

        # 1c. Control: when beyond-limit support IS explicitly requested, it MUST stay in scope!
        explicit_digit_brief = (
            "Fix intcomma and support integers exceeding Python's 4300-digit int_max_str_digits conversion limit "
            "(for example 10**5000)."
        )
        digit_control_state = make_state(explicit_digit_brief)
        lifecycle.install_draft(digit_control_state, make_draft(digit_q), origin="planner_draft")
        self.assertEqual("escalate", human.evaluate(digit_control_state))
        self.assertEqual("WAITING_FOR_USER", digit_control_state["status"])
        self.assertEqual(["q-digit-limit"], [q["id"] for q in digit_control_state["pending_questions"]])

        explicit_recursion_brief = (
            "Stop fixture teardown cleanly and handle exception formatting beyond Python's recursion limit."
        )
        recursion_control_state = make_state(explicit_recursion_brief)
        lifecycle.install_draft(recursion_control_state, make_draft(recursion_q), origin="finalize_plan")
        self.assertEqual("escalate", human.evaluate(recursion_control_state))
        self.assertEqual("WAITING_FOR_USER", recursion_control_state["status"])
        self.assertEqual(["q-recursion-limit"], [q["id"] for q in recursion_control_state["pending_questions"]])

        # 3. Genuine product ambiguity with two different requested outcomes MUST STILL reach the user.
        ambiguity_q = {
            "id": "q-empty-cart",
            "question": "When checkout is called on an empty cart, what should the caller receive?",
            "why": "The request leaves empty-cart checkout behavior unspecified.",
            "options": [
                "Return total 0.00 with an empty receipt",
                "Raise ValueError('cart is empty')",
            ],
            "proposed_default": "Return total 0.00 with an empty receipt",
            "kind": "decision",
            "category": "requested_outcome",
            "delegable": False,
        }
        ambiguity_state = make_state("Add checkout total calculation for shopping carts.")
        lifecycle.install_draft(ambiguity_state, make_draft(ambiguity_q), origin="planner_draft")
        self.assertEqual("escalate", human.evaluate(ambiguity_state))
        shown = run_view.view(ambiguity_state)
        self.assertEqual("WAITING_FOR_USER", shown["status"])
        self.assertEqual("answer", shown["needs"]["kind"])
        self.assertEqual(["q-empty-cart"], [q["id"] for q in shown["needs"]["questions"]])
        self.assertEqual(2, len(shown["needs"]["questions"][0]["options"]))

        # Anchoring / non-erasure: shrinking a handoff cannot drop a real requested requirement without user basis.
        brief_two = "Format 401-digit integers with commas. Reject NaN inputs with ValueError."
        anchored_state = make_state(brief_two)
        anchored_state["requirements_handoff"] = {
            "report": {
                "requirements": [
                    {
                        "id": "R1",
                        "text": "Format 401-digit integers.",
                        "source_quote": "Format 401-digit integers with commas.",
                    },
                    {"id": "R2", "text": "Reject NaN inputs.", "source_quote": "Reject NaN inputs with ValueError."},
                ]
            }
        }
        shrunk_handoff = {
            "requirements": [
                {
                    "id": "R1",
                    "text": "Format 401-digit integers.",
                    "source_quote": "Format 401-digit integers with commas.",
                }
            ],
            "open_questions": [],
            "proposed_reframes": [],
            "proposed_assumptions": [],
            "ignored_statements": [],
        }
        with self.assertRaisesRegex(ValueError, "dropped requirement R2"):
            goals.check_requirement_handoff(anchored_state, shrunk_handoff)

    def test_decimal_limit_question_requires_a_matching_operation_and_unit(self):
        import autocode_plan_defects as plan_defects

        question = {
            "id": "q",
            "question": "Should we exceed the default decimal conversion limit?",
            "options": ["Yes", "No"],
            "proposed_default": "No",
        }
        body = {"open_blocking_questions": [question]}
        for brief in (
            "Import 4200 CSV rows.",
            "Add CSV support for 4300 rows.",
            "Format 4,300 CSV rows.",
            "Format integers in issue #4300.",
            "Count 5000 digits in a text file.",
            "Format the report. Count 5000 digits in a text file.",
            "Raise the video conversion limit.",
            "Raise the string limit to 5000 bytes.",
            "Raise the integer limit to 10000.",
            "Format integers up to four thousand digits.",
            "Format integers up to 4299 digits.",
        ):
            with self.subTest(unrelated=brief):
                self.assertIn("decimal/integer", plan_defects.question_refusal(body, source_texts=[brief]) or "")
        for brief in (
            "Format integers up to five thousand digits.",
            "Parse a seven-thousand-digit integer.",
            "Support integers with 5 thousand digits.",
            "Format integers up to 5,000 digits.",
            "Format 4,300-digit integers.",
            "Convert numbers with 5_000 decimal digits to strings.",
            "Format 10**5000.",
            "Raise Python's decimal conversion limit.",
        ):
            with self.subTest(requested=brief):
                self.assertIsNone(plan_defects.question_refusal(body, source_texts=[brief]))

    def test_scope_question_refusal_edge_cases_for_controls_bypasses_product_choices_and_go_test_ids(self):
        import autocode_plan_defects as plan_defects

        digit_q = {
            "id": "q-digit",
            "question": "Should intcomma support values exceeding Python's 4300-digit int_max_str_digits limit?",
            "why": "Decimal string conversion limit.",
            "options": ["Exceed limit", "Keep default limit"],
            "proposed_default": "Keep default limit",
            "kind": "decision",
            "category": "behavior",
        }
        recursion_q = {
            "id": "q-rec",
            "question": "How should exception formatting behave beyond Python's recursion limit?",
            "why": "Deeply nested exceptions hit RecursionError.",
            "options": ["Format iteratively beyond recursion limit", "Keep default recursion limit"],
            "proposed_default": "Keep default recursion limit",
            "kind": "decision",
            "category": "behavior",
        }

        # Explicit beyond-limit controls MUST remain in scope (no false refusals).
        for explicit_brief in (
            "Support integers exceeding sys.get_int_max_str_digits().",
            "Raise sys.set_int_max_str_digits() or avoid conversion failure.",
            "Handle integers with 5000+ digits.",
            "Support formatting 5000 digits cleanly.",
            "Format numbers up to 6000 digits.",
            "Support integers with 100,000 digits.",
            "Support integers exceeding Python's sys.get_int_max_str_digits().",
        ):
            with self.subTest(explicit_digit_brief=explicit_brief):
                self.assertIsNone(plan_defects.unanchored_runtime_limit_refusal(digit_q, [explicit_brief]))

        # Finite examples below Python's 4300-digit limit MUST still refuse unanchored 4300-digit hypotheticals.
        for sub_limit_brief in (
            "Fix intcomma for a 1000-digit integer.",
            "Support formatting 2500 digits cleanly.",
            "Format numbers with 4,000 digits.",
        ):
            with self.subTest(sub_limit_brief=sub_limit_brief):
                self.assertIsNotNone(plan_defects.unanchored_runtime_limit_refusal(digit_q, [sub_limit_brief]))

        self.assertIsNone(
            plan_defects.unanchored_runtime_limit_refusal(
                recursion_q, ["Format arbitrarily nested exceptions without stack overflow."]
            )
        )

        # Comma-formatted and decimal-string-limit phrasings MUST be refused when brief only gives 401 digits.
        brief_401 = ["Fix intcomma for a 401-digit integer such as 10**400."]
        for phrasing in (
            "Should intcomma exceed Python's 4,300-digit limit?",
            "Should intcomma exceed Python's decimal string limit?",
        ):
            with self.subTest(bypass_phrasing=phrasing):
                q = {**digit_q, "question": phrasing, "why": "Large integers."}
                self.assertIsNotNone(plan_defects.unanchored_runtime_limit_refusal(q, brief_401))

        # Genuine product choices mentioning an existing test expectation MUST NOT be falsely refused.
        timeout_q = {
            "id": "q-timeout",
            "question": "An existing test expects a 30s default; should we change the default timeout to 10s or preserve 30s?",
            "why": "The brief asks for configurable timeout without specifying the default.",
            "options": ["Change the default timeout to 10s", "Preserve the 30s default timeout"],
            "proposed_default": "Preserve the 30s default timeout",
            "kind": "decision",
            "category": "behavior",
        }
        self.assertIsNone(
            plan_defects.unrelated_flaky_test_refusal(
                timeout_q, ["Make the HTTP client request timeout configurable via client options."], flaky_tests=()
            )
        )
        retry_q = {
            "id": "q-retry",
            "question": "An existing test checks retry behavior; should we adjust the default retry delay from 1s to 5s or keep 1s?",
            "why": "Default backoff delay is unspecified.",
            "options": ["Adjust default retry delay to 5s", "Keep 1s default retry delay"],
            "proposed_default": "Keep 1s default retry delay",
            "kind": "decision",
            "category": "behavior",
        }
        self.assertIsNone(
            plan_defects.unrelated_flaky_test_refusal(
                retry_q, ["Add configurable retry backoff to the webhook worker."], flaky_tests=()
            )
        )
        # Non-test product questions with "intermittently" + "wait" MUST NOT be falsely refused.
        for product_brief, product_question in (
            (
                "Add upstream HTTP retry handling.",
                "When upstream requests fail intermittently with 503, should we increase the wait between retries exponentially or use fixed backoff?",
            ),
            (
                "Handle connection pool exhaustion during checkout.",
                "When connections are intermittently exhausted, should we adjust the checkout wait behavior to fail fast or block?",
            ),
        ):
            with self.subTest(product_question=product_question):
                q = {
                    "id": "q-product-wait",
                    "question": product_question,
                    "why": "Product behavior is unspecified.",
                    "options": ["Option A", "Option B"],
                    "proposed_default": "Option A",
                }
                self.assertIsNone(plan_defects.unrelated_flaky_test_refusal(q, [product_brief], flaky_tests=()))

        # Explicit flaky-test fix brief without naming the exact test symbol MUST be allowed.
        flaky_symbol_q = {
            "id": "q-flaky-control",
            "question": "Should we replace the 12 ms wait in test_12ms?",
            "why": "Timing test fails intermittently.",
            "options": ["Replace wait", "Keep wait"],
            "proposed_default": "Replace wait",
        }
        self.assertIsNone(
            plan_defects.unrelated_flaky_test_refusal(
                flaky_symbol_q,
                ["Fix the pre-existing flaky test in the suite."],
                flaky_tests=("tests.test_clock.ClockTests.test_12ms",),
            )
        )

        # Go '/'-delimited observed flaky test ID MUST be refused when unanchored in the brief.
        go_flaky_q = {
            "id": "q-go-flake",
            "question": "Should we replace the 12 ms wait in TestExpirableLRU?",
            "why": "Observed failing once in 50 trials on both base and candidate.",
            "options": ["Replace the 12 ms wait in TestExpirableLRU", "Keep TestExpirableLRU unchanged"],
            "proposed_default": "Keep TestExpirableLRU unchanged",
        }
        self.assertIsNotNone(
            plan_defects.unrelated_flaky_test_refusal(
                go_flaky_q,
                ["Add expirable package support for golang-lru."],
                flaky_tests=("github.com/hashicorp/golang-lru/v2/expirable/TestExpirableLRU",),
            )
        )


if __name__ == "__main__":
    unittest.main()
