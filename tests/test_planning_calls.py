"""The cap on planning's model calls (owner decision 2026-11-12): what counts, what renews it, when it stops."""

from __future__ import annotations

import argparse
import unittest

import autocode_command_inputs as command_inputs
import autocode_configure as configure
import autocode_pause_category as pause_category
import autocode_pause_codes as pause_codes
import autocode_planning_calls as planning_calls
import autocode_stop_explanations as stop_explanations


def row(stage, at, **extra):
    return {"stage": stage, "started_at": at, **extra}


def at(minute):
    return f"2026-11-12T10:{minute:02d}:00+00:00"


def state(stages=(), events=(), investigations=(), cap=20, next_stage="review_plan", **extra):
    limits = {} if cap is None else {"planning_calls": cap}
    return {
        "settings": {"limits": limits},
        "stages": list(stages),
        "user_events": list(events),
        "stuck_investigations": list(investigations),
        "next_stage": next_stage,
        **extra,
    }


class CountTests(unittest.TestCase):
    def test_every_planning_attempt_counts_including_repairs_timeouts_rejections_and_saved_names(self):
        saved = state(
            [
                row("requirements_gather", at(1)),
                row("draft_plan", at(2), timed_out=True),
                row("draft_plan_report_repair", at(3), original_stage="draft_plan", report_only=True),
                row("review_plan", at(4), rejected=True),
                row("astra_challenge", at(5)),  # a saved run's code name for the Plan Reviewer
                row("plan_review", at(6)),  # planning v2
            ]
        )
        self.assertEqual(6, planning_calls.used(saved))

    def test_the_runner_building_and_task_planning_do_not_count(self):
        saved = state(
            [
                row("review_plan", at(1), runner_owned=True),
                row("builder", at(2)),
                row("tester", at(3)),
                row("plan_task", at(4)),  # a milestone's task Planner during building
                row("draft_plan", at(5), dry_run=True),
            ]
        )
        self.assertEqual(0, planning_calls.used(saved))

    def test_an_investigator_call_about_a_planning_stage_counts_and_one_about_the_builder_does_not(self):
        saved = state(
            investigations=[
                {"stage": "glm_revise", "model": "glm-5.3", "requested_at": at(1)},
                {"stage": "builder", "model": "glm-5.3", "requested_at": at(2)},
                {"stage": "review_plan", "requested_at": at(3)},  # settled without a model
            ]
        )
        self.assertEqual(1, planning_calls.used(saved))

    def test_only_the_persons_own_new_input_starts_the_count_again(self):
        stages = [row("draft_plan", at(1)), row("review_plan", at(2)), row("revise_plan", at(4))]
        machinery = [
            {"kind": "goal_approval", "actor": "user_cli", "at": at(3)},
            {"kind": "limit_change", "actor": "user_cli", "at": at(3)},
            {"kind": "resolver_resume_epoch", "actor": "user_cli", "at": at(3)},
            {"kind": "answer", "actor": "runner", "at": at(3)},
        ]
        self.assertEqual(3, planning_calls.used(state(stages, machinery)))
        self.assertIsNone(planning_calls.renewed_at(state(stages, machinery)))
        for kind, actor in (
            ("answer", "user_cli"),
            ("brief_feedback", "user_cli"),
            ("plan_message", "user_intervention"),
        ):
            with self.subTest(kind=kind):
                events = [*machinery, {"kind": kind, "actor": actor, "at": at(3)}]
                self.assertEqual(1, planning_calls.used(state(stages, events)))
                self.assertEqual(at(3), planning_calls.renewed_at(state(stages, events)))

    def test_person_delegated_answers_renew_the_cap_while_skip_requirements_and_runner_records_do_not(self):
        import autocode_goals as goals

        stages = [row("requirements_gather", at(minute)) for minute in range(1, 21)] + [
            row("requirements_gather", at(25))
        ]
        non_renewing = [
            {"kind": "delegated", "actor": "user_cli", "source": "skip_requirements", "round": 1, "at": at(22)},
            {"kind": "delegated", "actor": "runner", "at": at(22)},
            {"kind": "delegated", "actor": "autocode", "at": at(22)},
            {"kind": "technical_decision", "actor": "autocode", "at": at(22)},
        ]
        self.assertEqual(21, planning_calls.used(state(stages, non_renewing)))
        self.assertIsNone(planning_calls.renewed_at(state(stages, non_renewing)))
        self.assertEqual((21, 20), planning_calls.reached(state(stages, non_renewing)))
        for actor in ("user_cli", "user_intervention"):
            with self.subTest(actor=actor):
                events = [*non_renewing, {"kind": "delegated", "actor": actor, "question_id": "Q1", "at": at(23)}]
                self.assertEqual(1, planning_calls.used(state(stages, events)))
                self.assertEqual(at(23), planning_calls.renewed_at(state(stages, events)))
                self.assertIsNone(planning_calls.reached(state(stages, events)))

        question = {
            "id": "Q1",
            "question": "Which output format?",
            "why": "The request leaves it open.",
            "options": ["JSON", "Plain text"],
            "proposed_default": "JSON",
            "kind": "decision",
            "category": "ux_and_output_contract",
            "delegable": True,
        }
        prior_twenty = [row("requirements_gather", "2020-01-01T00:00:00+00:00") for _ in range(20)]
        unattended = state(prior_twenty, pending_questions=[dict(question)], answers={})
        goals.answer(unattended, "Q1", "accept default", delegated=True, source="skip_requirements", round=1)
        self.assertIsNone(planning_calls.renewed_at(unattended))
        self.assertEqual((20, 20), planning_calls.reached(unattended))

        person_delegated = state(prior_twenty, pending_questions=[dict(question)], answers={})
        goals.answer(person_delegated, "Q1", "accept default", delegated=True)
        self.assertIsNotNone(planning_calls.renewed_at(person_delegated))
        self.assertEqual(0, planning_calls.used(person_delegated))
        self.assertIsNone(planning_calls.reached(person_delegated))

    def test_a_record_without_a_readable_time_still_counts(self):
        events = [{"kind": "answer", "actor": "user_cli", "at": at(3)}]
        saved = state([row("draft_plan", None), row("review_plan", "yesterday")], events)
        self.assertEqual(2, planning_calls.used(saved))

    def test_a_damaged_saved_record_list_counts_nothing_and_keeps_the_view_readable(self):
        for damaged in (True, 7, "none", {"stage": "draft_plan"}):
            with self.subTest(damaged=damaged):
                state = {"stages": damaged, "stuck_investigations": damaged, "user_events": damaged}
                self.assertEqual(0, planning_calls.used(state))
                self.assertIsNone(planning_calls.renewed_at(state))


class CapTests(unittest.TestCase):
    def full(self, **extra):
        return state([row("draft_plan", at(minute)) for minute in range(20)], **extra)

    def test_at_the_cap_the_next_planning_call_stops(self):
        self.assertEqual((20, 20), planning_calls.reached(self.full()))
        self.assertIsNone(planning_calls.reached(self.full(cap=21)))

    def test_the_cap_does_not_stop_the_builder_or_the_tester(self):
        for stage in ("builder", "tester", "plan_task", "review_completion"):
            with self.subTest(stage=stage):
                self.assertIsNone(planning_calls.reached(self.full(next_stage=stage)))

    def test_it_stops_the_investigator_about_a_planning_stage_only(self):
        about = lambda stage: self.full(next_stage="investigate_stuck", stuck_investigation={"stage": stage})  # noqa: E731
        self.assertEqual((20, 20), planning_calls.reached(about("revise_plan")))
        self.assertIsNone(planning_calls.reached(about("builder")))

    def test_zero_and_a_run_saved_before_the_cap_have_none(self):
        for cap in (0, None):
            with self.subTest(cap=cap):
                self.assertIsNone(planning_calls.reached(self.full(cap=cap)))
                self.assertIsNone(planning_calls.view(self.full(cap=cap))["cap"])

    def test_the_view_and_the_stop_name_the_count_the_cap_and_the_flag(self):
        self.assertEqual({"used": 20, "cap": 20, "renewed_at": None}, planning_calls.view(self.full()))
        reason = planning_calls.stop_reason(20, 20)
        self.assertIn("20 model calls", reason)
        self.assertIn("--max-planning-calls N", reason)


class PauseTests(unittest.TestCase):
    def test_the_pause_is_the_persons_budget_decision_with_an_explanation(self):
        self.assertEqual("budget", pause_codes.CODES[planning_calls.STATUS])
        self.assertEqual("your_decision", pause_category.category(planning_calls.STATUS))
        self.assertIn(planning_calls.STATUS, stop_explanations.TABLE)

    def test_the_pause_offers_a_typed_cap_above_the_count(self):
        paused = state(
            [row("draft_plan", at(minute)) for minute in range(20)],
            status=planning_calls.STATUS,
        )
        need = {"kind": "resume", "action": "--resume-paused --max-planning-calls N"}
        (offer,) = command_inputs.project(paused, need, None)
        self.assertEqual(("max_planning_calls", "--max-planning-calls"), (offer["id"], offer["flag"]))
        self.assertEqual((20, 20, 21), (offer["current"], offer["used"], offer["minimum"]))


class SettingTests(unittest.TestCase):
    def args(self, **values):
        defaults = {name: None for flags in configure.BUDGET_ARGUMENTS.values() for name in flags}
        defaults.update(
            unlimited_iterations=False,
            autoresolver_managed_limits=False,
            legacy_iteration_ceiling=None,
            max_iterations=None,
            no_progress_limit=None,
        )
        defaults.update(values)
        return argparse.Namespace(**defaults)

    def test_a_new_run_caps_planning_at_twenty_calls_unless_the_person_chose_otherwise(self):
        self.assertEqual(20, configure._new_run_limits(self.args(), {})["planning_calls"])
        self.assertEqual(0, configure._new_run_limits(self.args(max_planning_calls=0), {})["planning_calls"])
        self.assertEqual(35, configure._new_run_limits(self.args(max_planning_calls=35), {})["planning_calls"])

    def test_autoresolver_never_manages_the_cap_even_when_limits_are_delegated(self):
        origins = configure.budget_origins(self.args(autoresolver_managed_limits=True))
        self.assertEqual("runner_default", origins["planning_calls"])
        self.assertEqual("resolver_delegated", origins["max_seconds"])
        chosen = configure.budget_origins(self.args(autoresolver_managed_limits=True, max_planning_calls=5))
        self.assertEqual("user_explicit", chosen["planning_calls"])


class BudgetAccountingTests(unittest.TestCase):
    def test_distinguishes_legitimate_new_cycles_from_batch_confirmation_and_repetition(self):
        import autocode_planning_cycle as planning_cycle

        # 1. Two distinct genuine product ambiguities separated by planning work -> 2 legitimate renewals (3 cycles).
        legit_stages = [
            *[row("requirements_gather", at(m)) for m in range(1, 9)],  # 8 calls before Q1
            *[row("draft_plan", at(m)) for m in range(11, 17)],  # 6 calls before Q2
            *[row("review_plan", at(m)) for m in range(21, 25)],  # 4 calls after Q2
        ]
        legit_events = [
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(10),
                "question_id": "Q1",
                "question": {"id": "Q1", "question": "Which output format should be emitted?"},
                "text": "JSON",
            },
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(20),
                "question_id": "Q2",
                "question": {"id": "Q2", "question": "How should empty input behave?"},
                "text": "Return an empty list",
            },
        ]
        legit = state(legit_stages, legit_events, cap=20)
        acct = planning_calls.accounting(legit)
        self.assertEqual(4, acct["used"])
        self.assertEqual(18, acct["total_used"])
        self.assertEqual(3, acct["cycles"])
        self.assertEqual(at(20), acct["renewed_at"])
        self.assertEqual(
            [("renewed", "new_user_input", 8), ("renewed", "new_user_input", 6)],
            [(e["effect"], e["reason"], e["calls_before"]) for e in acct["answer_effects"]],
        )
        self.assertIsNone(planning_calls.reached(legit))
        shown = planning_calls.view(legit)
        self.assertEqual(18, shown["total_used"])
        self.assertEqual(3, shown["cycles"])
        self.assertEqual(2, len(shown["answer_effects"]))

        # 2. Same-pause batch (two answers with 0 planning calls between them) counts as ONE cycle renewal.
        batch_stages = [
            *[row("requirements_gather", at(m)) for m in range(1, 6)],
            row("draft_plan", at(12)),
        ]
        batch_events = [
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(10),
                "question_id": "Q1",
                "question": {"id": "Q1", "question": "Format?"},
                "text": "JSON",
            },
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(11),
                "question_id": "Q2",
                "question": {"id": "Q2", "question": "Delimiter?"},
                "text": "Comma",
            },
        ]
        batch_acct = planning_calls.accounting(state(batch_stages, batch_events))
        self.assertEqual(2, batch_acct["cycles"])
        self.assertEqual(
            [("renewed", "new_user_input"), ("same_cycle", "same_pause_batch")],
            [(e["effect"], e["reason"]) for e in batch_acct["answer_effects"]],
        )

        # 3. Plain confirmation ("plan") on requirements-review-<hash> does NOT reset the planning-call cap!
        confirm_stages = [
            *[row("requirements_gather", at(m)) for m in range(1, 16)],  # 15 calls
            *[row("draft_plan", at(m)) for m in range(21, 26)],  # 5 more calls -> hits cap of 20!
        ]
        confirm_event = {
            "kind": "answer",
            "actor": "user_cli",
            "at": at(20),
            "question_id": "requirements-review-abcdef0123456789",
            "question": {"id": "requirements-review-abcdef0123456789", "question": "Does this match what you want?"},
            "text": "plan",
        }
        confirmed = state(
            confirm_stages, [confirm_event], cap=20, answers={confirm_event["question_id"]: confirm_event}
        )
        confirm_acct = planning_calls.accounting(confirmed)
        self.assertIsNone(confirm_acct["renewed_at"])
        self.assertEqual(20, confirm_acct["used"])
        self.assertEqual(1, confirm_acct["cycles"])
        self.assertEqual(
            [("not_renewed", "confirmation_only")], [(e["effect"], e["reason"]) for e in confirm_acct["answer_effects"]]
        )
        self.assertEqual((20, 20), planning_calls.reached(confirmed))
        # v2 planning_cycle.planning_inputs agrees: plain confirmation does not look like a new cycle input.
        self.assertNotIn("answer:" + confirm_event["question_id"], planning_cycle.planning_inputs(confirmed))

        # Control: a substantive correction on requirements-review-<hash> DOES start a new cycle.
        correction_event = {**confirm_event, "text": "Use semicolon delimiter instead of comma"}
        corrected = state(
            confirm_stages, [correction_event], cap=20, answers={correction_event["question_id"]: correction_event}
        )
        self.assertEqual(at(20), planning_calls.renewed_at(corrected))
        self.assertEqual(5, planning_calls.used(corrected))
        self.assertIsNone(planning_calls.reached(corrected))
        self.assertIn("answer:" + correction_event["question_id"], planning_cycle.planning_inputs(corrected))

        # 4. Repetition (re-asking the same question under a fresh id) does NOT reset the cap!
        repeat_stages = [
            *[row("requirements_gather", at(m)) for m in range(1, 13)],  # 12 calls
            *[row("draft_plan", at(m)) for m in range(15, 27)],  # 12 calls after Q1
            *[row("review_plan", at(m)) for m in range(31, 39)],  # 8 more calls -> 20 since Q1!
        ]
        repeat_events = [
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(14),
                "question_id": "Q1",
                "question": {"id": "Q1", "question": "Which output format should be emitted?"},
                "text": "JSON",
            },
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(30),
                "question_id": "Q1-again",
                "question": {"id": "Q1-again", "question": "Which output format should be emitted?"},
                "text": "JSON",
            },
        ]
        repeated = state(repeat_stages, repeat_events, cap=20)
        repeat_acct = planning_calls.accounting(repeated)
        self.assertEqual(at(14), repeat_acct["renewed_at"])
        self.assertEqual(20, repeat_acct["used"])
        self.assertEqual(32, repeat_acct["total_used"])
        self.assertEqual(2, repeat_acct["cycles"])
        self.assertEqual(
            [("renewed", "new_user_input"), ("not_renewed", "repeated_answer")],
            [(e["effect"], e["reason"]) for e in repeat_acct["answer_effects"]],
        )
        self.assertEqual((20, 20), planning_calls.reached(repeated))

    def test_accounting_edge_cases_punctuation_repetition_duplicate_qid_and_pre_planning_event(self):
        import autocode_planning_cycle as planning_cycle

        # 1. Duplicate user_events row for a legitimately renewed Q1 must NOT drop Q1 from planning_inputs.
        dup_stages = [row("requirements_gather", at(1)), row("draft_plan", at(5))]
        q1_event = {
            "kind": "answer",
            "actor": "user_cli",
            "at": at(3),
            "question_id": "Q1",
            "question": {"id": "Q1", "question": "Which output format should be emitted?"},
            "text": "JSON",
        }
        q1_dup = {**q1_event, "at": at(6)}
        dup_state = state(dup_stages, [q1_event, q1_dup], answers={"Q1": q1_event})
        self.assertNotIn("Q1", planning_calls.non_renewing_answer_ids(dup_state))
        self.assertIn("answer:Q1", planning_cycle.planning_inputs(dup_state))

        # 2. Punctuation-only rephrasing under a fresh question ID is still repetition and does NOT reset the cap.
        punct_stages = [
            *[row("requirements_gather", at(m)) for m in range(1, 13)],  # 12 calls
            *[row("draft_plan", at(m)) for m in range(15, 27)],  # 12 calls after Q1
            *[row("review_plan", at(m)) for m in range(31, 39)],  # 8 more calls -> 20 since Q1!
        ]
        punct_events = [
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(14),
                "question_id": "Q1",
                "question": {"id": "Q1", "question": "Which output format should be emitted?"},
                "text": "JSON",
            },
            {
                "kind": "answer",
                "actor": "user_cli",
                "at": at(30),
                "question_id": "Q2",
                "question": {"id": "Q2", "question": "Which output format should be emitted"},
                "text": "JSON",
            },
        ]
        punct_state = state(punct_stages, punct_events, cap=20)
        punct_acct = planning_calls.accounting(punct_state)
        self.assertEqual(at(14), punct_acct["renewed_at"])
        self.assertEqual(20, punct_acct["used"])
        self.assertEqual(
            [("renewed", "new_user_input"), ("not_renewed", "repeated_answer")],
            [(e["effect"], e["reason"]) for e in punct_acct["answer_effects"]],
        )
        self.assertEqual((20, 20), planning_calls.reached(punct_state))

        # 3. Pre-planning user event before any planning call (calls_before == 0) must NOT increment cycles to 2.
        pre_stages = [row("requirements_gather", at(10))]
        pre_event = {
            "kind": "brief_feedback",
            "actor": "user_cli",
            "at": at(5),
            "id": "feedback-pre",
            "text": "Keep existing CLI flags.",
        }
        pre_acct = planning_calls.accounting(state(pre_stages, [pre_event]))
        self.assertEqual(1, pre_acct["cycles"])
        self.assertEqual(1, pre_acct["used"])
        self.assertEqual(
            [("same_cycle", "no_prior_planning_calls", 0, 1)],
            [(e["effect"], e["reason"], e["calls_before"], e["cycle"]) for e in pre_acct["answer_effects"]],
        )


if __name__ == "__main__":
    unittest.main()
