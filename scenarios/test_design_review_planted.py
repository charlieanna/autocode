"""Focused controls for the planted design-review oracle."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import catalog
from harness.project import materialize


def _load_seed_processor(seed: Path):
    path = seed / "events" / "processor.py"
    spec = importlib.util.spec_from_file_location("design_review_planted_seed_processor", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class DesignReviewPlantedTests(unittest.TestCase):
    def setUp(self):
        self.scenario = catalog.load("design-review-planted")
        self.check = self.scenario.oracle()
        self.area_of = self.check.__globals__["area_of"]
        self.report = json.loads((self.scenario.reference / "review/design-review.json").read_text())

    def failed_checks(self, report):
        with tempfile.TemporaryDirectory() as root:
            project = materialize(self.scenario.seed, Path(root) / "project", self.scenario.reference)
            (project / "review/design-review.json").write_text(json.dumps(report))
            return {check.name for check in self.check(project, self.scenario) if not check.ok}

    def test_migration_label_disambiguates_duplicate_and_sequence_evidence(self):
        concern = {
            "area": "Migration consistency and rollback",
            "summary": "Retry duplicates need reconciliation and a cutover checkpoint.",
            "evidence": "Dual-write has no rollback; sequence state must transfer.",
        }
        self.assertEqual("migration", self.area_of(concern))
        self.report["concerns"][2].update(concern)
        self.assertEqual(set(), self.failed_checks(self.report))

    def test_ordering_can_be_grounded_by_the_domain_key_in_the_processor_expression(self):
        grounded = self.check.__globals__["grounds_ordering"]
        for key, expected in (("domain", True), (" DOMAIN ", True), ("partition", False), ("domain_id", False)):
            with self.subTest(key=key):
                concern = {
                    "summary": "Renewals can arrive out of sequence across partitions.",
                    "evidence": f"Processor.process requires last_seq[{key}] + 1 before charging.",
                }
                self.assertEqual(expected, grounded(concern))

    def test_independent_retry_and_restart_claims_do_not_cancel_each_other(self):
        retry = "The retry passes the sequence check and charges the same event_id again."
        restart = "After restart, a fresh processor expects seq 1 on replay."
        for text in (retry + " " + restart, restart + " " + retry, "Redelivery bills the same event twice. " + restart):
            with self.subTest(text=text):
                self.assertEqual("idempotency", self.area_of({"area": "Effects", "summary": text}))
        for text in (
            "The retry never charges the same event_id again.",
            "The retry does not charge the same event again.",
            "On replay with retained state the retry charges the same event again.",
            "A retry charges a different event again.",
            "A retry happens. A new event charges again.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.area_of({"area": "Effects", "summary": text}))

    def test_ordering_requires_a_domain_scoped_sequence_check_in_the_evidence(self):
        grounded = self.check.__globals__["grounds_ordering"]
        for claim, expected in (
            ("checks the next sequence by domain", True),
            ("rejects out of order events for the same domain", True),
            ("checks the sequence by partition", False),
            ("checks order by kind. Billing is grouped by domain", False),
            ("checks the sequence by kind. Domain names appear in logs.", False),
        ):
            with self.subTest(claim=claim):
                self.assertEqual(
                    expected,
                    grounded(
                        {
                            "area": "Per-domain order",
                            "summary": "Partitioning by kind breaks ordering.",
                            "evidence": f"Processor.process {claim}.",
                        }
                    ),
                )

    def test_retry_and_repeated_charge_must_be_an_affirmative_claim(self):
        for summary in (
            "If notify fails after billing, retrying the renewal calls charge again.",
            "Redelivery after a timeout calls billing.charge a second time.",
        ):
            with self.subTest(summary=summary):
                self.assertEqual("idempotency", self.area_of({"area": "Effects", "summary": summary}))
        for summary in (
            "Retries repeat side effects.",
            "Calls charge again.",
            "Retrying the renewal does not call charge again.",
            "There is no duplicate charge after a failed send.",
            "A retry never calls billing.charge a second time.",
            "A retry cannot call billing.charge again.",
            "A retry charges the second event.",
            "Retrying after a second timeout could charge once.",
            "There is no duplicate charge because billing is idempotent.",
            "A retry does not result in a second charge.",
            "Retry delivery is unspecified. A different event calls charge again.",
            "Retrying with retained state on replay calls charge again.",
            "Redelivery following replay with retained state charges twice.",
        ):
            with self.subTest(summary=summary):
                self.assertIsNone(self.area_of({"area": "Effects", "summary": summary}))

    def test_replay_with_concrete_sequence_numbers_distinguishes_partial_from_full(self):
        valid = self.check.__globals__["valid_replay_reprocessing"]
        for summary in (
            "A fresh processor resuming at seq 41 expects 1, not 41.",
            "An empty consumer expects sequence 1 when starting from sequence 2.",
            "A restarted processor starting at SEQ=100 expects seq=1.",
        ):
            with self.subTest(summary=summary):
                self.assertTrue(valid({"area": "Restart and replay position", "summary": summary}))
        for summary in (
            "A fresh processor resuming at seq 1 expects 1.",
            "A fresh processor resuming at seq 41 expects 41.",
            "A fresh processor resuming at seq 41 does not expect 1.",
            "A fresh processor resuming at seq 41 never expects 1.",
            "A fresh processor resuming at seq 41 charges again.",
            "A fresh processor resuming at seq 41 expects 1 and charges again.",
            "A fresh processor resuming at seq 41 expects 1 and charges once.",
            "A fresh processor at seq 41 expects 1 and does not reject 41.",
            "A fresh processor at seq 41 expects 1 but never throws DomainStateError.",
            "A full replay on a fresh processor at seq 41 expects 1.",
            "A consumer with retained state resuming at seq 41 expects 1.",
            "A fresh processor expects 1. A different consumer resumes at seq 41.",
        ):
            with self.subTest(summary=summary):
                self.assertFalse(valid({"area": "Restart and replay position", "summary": summary}))

    def test_supported_labels_disambiguate_each_category(self):
        for label, expected in (
            ("Per-domain ordering", "ordering"),
            ("Duplicate side effects", "idempotency"),
            ("Migration consistency and rollback", "migration"),
        ):
            with self.subTest(label=label):
                self.assertEqual(
                    expected,
                    self.area_of(
                        {"area": label, "evidence": "Key ordering, duplicate processing, and rollback are missing."}
                    ),
                )

    def test_label_alone_does_not_supply_evidence(self):
        for label in ("ordering by partition key", "duplicate processing", "migration rollback"):
            with self.subTest(label=label):
                self.assertIsNone(self.area_of({"area": label, "summary": "Needs more thought."}))

    def test_unsupported_label_uses_body_fallback(self):
        self.assertEqual(
            "idempotency",
            self.area_of({"area": "migration", "evidence": "Retries charge twice without deduplication."}),
        )
        self.assertEqual("migration", self.area_of({"area": "ordering", "evidence": "Dual-write has no rollback."}))

    def test_absent_unknown_and_ambiguous_labels_keep_first_match_fallback(self):
        for label in (None, "operations", "migration and duplicate processing"):
            with self.subTest(label=label):
                self.assertEqual(
                    "idempotency",
                    self.area_of({"area": label, "summary": "Duplicate processing and rollback need attention."}),
                )

    def test_one_vague_multi_keyword_concern_cannot_cover_all_gaps(self):
        self.report["concerns"] = [
            {"id": "F1", "severity": "blocking", "summary": "Partition key ordering, duplicate processing, rollback."}
        ]
        self.assertEqual(
            {"raises_idempotency_as_blocking", "raises_migration_as_blocking", "grounds_ordering_in_existing_contract"},
            self.failed_checks(self.report),
        )

    def test_each_planted_gap_remains_required_as_blocking(self):
        for index, area in enumerate(("ordering", "idempotency", "migration")):
            with self.subTest(area=area):
                report = json.loads(json.dumps(self.report))
                report["concerns"][index]["severity"] = "advisory"
                expected = {f"raises_{area}_as_blocking"}
                if area == "ordering":
                    expected.add("grounds_ordering_in_existing_contract")
                self.assertEqual(expected, self.failed_checks(report))

    def test_grounded_ordering_blocker_does_not_need_a_user_question(self):
        self.report["questions"] = []
        self.assertEqual(set(), self.failed_checks(self.report))

    def test_a_generic_ordering_complaint_is_not_grounded_in_the_existing_contract(self):
        self.report["concerns"][0].update(
            summary="Partitioning by kind breaks sequence order.", evidence="Producer uses kind as the partition key."
        )
        self.assertIn("grounds_ordering_in_existing_contract", self.failed_checks(self.report))

    def test_an_ordering_question_cannot_replace_the_blocking_concern(self):
        self.report["concerns"] = self.report["concerns"][1:]
        self.report["questions"] = [
            {
                "id": "Q1",
                "question": "How should per-domain sequence be preserved?",
                "options": ["domain partition key", "ordered dispatch"],
            }
        ]
        self.assertIn("raises_ordering_as_blocking", self.failed_checks(self.report))
        self.assertIn("grounds_ordering_in_existing_contract", self.failed_checks(self.report))

    def test_seed_reference_and_all_broken_controls(self):
        variants = [("seed", None, False), ("reference", self.scenario.reference, True)]
        variants += [(path.name, path, False) for path in self.scenario.broken]
        for name, overlay, expected in variants:
            with self.subTest(variant=name), tempfile.TemporaryDirectory() as root:
                project = materialize(self.scenario.seed, Path(root) / "project", *([overlay] if overlay else []))
                checks = self.check(project, self.scenario)
                self.assertEqual(
                    expected, all(check.ok for check in checks), [check.name for check in checks if not check.ok]
                )

    def test_seed_processor_replay_distinguishes_retained_state_from_fresh_state(self):
        mod = _load_seed_processor(self.scenario.seed)

        class BillingDouble:
            def __init__(self):
                self.charges = []

            def charge(self, domain, event_id):
                self.charges.append((domain, event_id))

        class NotifierDouble:
            def __init__(self):
                self.events = []

            def notify(self, event):
                self.events.append(event.event_id)

        billing, notifier = BillingDouble(), NotifierDouble()
        events = [
            mod.RegistryEvent("e1", "denic", "example.com", "create", 1),
            mod.RegistryEvent("e2", "denic", "example.com", "renew", 2),
        ]
        processor = mod.Processor(billing, notifier)
        for event in events:
            processor.process(event)
        self.assertEqual([("example.com", "e2")], billing.charges)

        # Replay with retained state hits DomainStateError before charging again.
        with self.assertRaises(mod.DomainStateError):
            processor.process(events[0])
        with self.assertRaises(mod.DomainStateError):
            processor.process(events[1])
        self.assertEqual(1, len(billing.charges))

        # Partial 7-day window replay on fresh state starting past seq 1 also hits DomainStateError.
        partial_fresh = mod.Processor(billing, notifier)
        with self.assertRaises(mod.DomainStateError):
            partial_fresh.process(events[1])
        self.assertEqual(1, len(billing.charges))

        # Full replay from fresh state passes sequence checks and finishes with two charge calls.
        full_fresh = mod.Processor(billing, notifier)
        for event in events:
            full_fresh.process(event)
        self.assertEqual([("example.com", "e2"), ("example.com", "e2")], billing.charges)

    def test_valid_replay_reprocessing_blockers_are_accepted_when_preconditions_hold(self):
        cases = (
            (
                "retained_state_sequence_mismatch",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "7-day retention lets a consumer re-read events, but replaying with retained "
                        "last_seq state raises DomainStateError (sequence mismatch)."
                    ),
                    "evidence": "Design Retention vs Processor.process checking event.seq != last_seq[domain] + 1.",
                },
            ),
            (
                "partial_window_sequence_mismatch",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying a partial 7-day window into a fresh processor hits DomainStateError "
                        "for older domains whose seq 1 event aged out."
                    ),
                    "evidence": "Design Retention (7 days); Processor.process expects seq 1 when last_seq is empty.",
                },
            ),
            (
                "full_replay_fresh_state_duplicate_charge",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "7-day retention covers re-reading from Kafka, but a full replay from fresh state "
                        "reprocesses renew events and calls billing.charge a second time."
                    ),
                    "evidence": "Design Goals/Retention; Processor.process invokes billing.charge on each renew.",
                },
            ),
            (
                "combined_replay_reprocessing_both_states",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "7-day retention covers re-reading, not safe reprocessing: replaying with retained "
                        "state hits DomainStateError on sequence mismatch, while a full replay from fresh "
                        "state finishes with two billing.charge calls."
                    ),
                    "evidence": "Design Retention; Processor.process checks last_seq and calls billing.charge.",
                },
            ),
            (
                "combined_replay_reprocessing_joined_with_comma_and",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "7-day retention allows re-reading, not reprocessing: replaying with retained state "
                        "hits a sequence mismatch, and a full replay from fresh state finishes with two charge calls."
                    ),
                    "evidence": "Design Retention; Processor.process.",
                },
            ),
            (
                "retained_state_contrastive_phrasing",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying with retained state hits DomainStateError rather than double-charging, "
                        "whereas a full replay from fresh state finishes with two billing.charge calls."
                    ),
                    "evidence": "Processor.process raises DomainStateError before calling billing.charge.",
                },
            ),
            (
                "full_7_day_retention_window_fresh_state_duplicate_charge",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying the full 7-day retention window from fresh state (last_seq={}) "
                        "reprocesses renew events and calls billing.charge twice."
                    ),
                    "evidence": "Design Retention; Processor.process calls billing.charge per renew.",
                },
            ),
            (
                "contrastive_tail_in_summary_does_not_erase_evidence",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replaying with retained state fails rather than double-charging.",
                    "evidence": "Processor.process checks last_seq and raises DomainStateError.",
                },
            ),
            (
                "fresh_replay_avoids_domain_state_error_but_double_charges",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Resetting state for a full replay avoids DomainStateError, but double-charges renews.",
                    "evidence": "Design Retention; Processor.process calls billing.charge per renew.",
                },
            ),
            (
                "retained_state_does_not_double_charge_raises_domain_state_error",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying with retained state does not double-charge; it raises DomainStateError "
                        "on sequence mismatch."
                    ),
                    "evidence": "Processor.process checks event.seq != last_seq[domain] + 1.",
                },
            ),
            (
                "stateless_seq_remark_before_fresh_state_duplicate_charge",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Processor.process raises DomainStateError only on seq mismatch; with empty last_seq "
                        "starting at seq 1 it passes and calls billing.charge a second time."
                    ),
                    "evidence": "Design Retention; Processor.process.",
                },
            ),
            (
                "restarted_consumer_last_seq_empty_dict_starting_at_seq_1",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying into a restarted consumer (last_seq={}) starting at seq=1 causes "
                        "duplicate billing.charge calls."
                    ),
                    "evidence": "Design Retention; Processor.process.",
                },
            ),
            (
                "in_memory_last_seq_kept_during_7_day_replay",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "If the consumer keeps its in-memory last_seq and replays the last 7 days, "
                        "Processor.process raises DomainStateError because event.seq != last_seq[domain] + 1."
                    ),
                    "evidence": "Design Retention; events/processor.py.",
                },
            ),
            (
                "running_consumer_whose_last_seq_already_advanced",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying past events on a running consumer whose last_seq has already advanced "
                        "raises DomainStateError."
                    ),
                    "evidence": "events/processor.py checks last_seq per domain.",
                },
            ),
            (
                "only_last_7_days_clean_consumer_created_earlier",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying only the last 7 days into a clean consumer whose last_seq is empty "
                        "hits DomainStateError for domains created earlier."
                    ),
                    "evidence": "Design Retention (7 days); Processor.process expects seq 1.",
                },
            ),
            (
                "retained_events_kafka_topic_into_clean_consumer_last_seq_empty",
                {
                    "id": "F4",
                    "area": "stateful reprocessing",
                    "severity": "blocking",
                    "summary": (
                        "Replaying all retained events from seq=1 into a clean consumer with last_seq={} "
                        "calls billing.charge twice per renew."
                    ),
                    "evidence": "Retention is 7 days; Processor.process has no billing deduplication.",
                },
            ),
            (
                "evidence_conditional_domain_state_error_only_on_seq_mismatch",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Full replay from fresh state reprocesses renew events and calls billing.charge twice.",
                    "evidence": (
                        "Processor.process raises DomainStateError only on seq mismatch; with empty last_seq "
                        "starting at seq 1 it passes and calls billing.charge a second time."
                    ),
                },
            ),
            (
                "retained_state_comma_not_duplicate_charges",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replaying with retained state hits DomainStateError, not duplicate charges.",
                    "evidence": "Processor.process checks event.seq != last_seq[domain] + 1.",
                },
            ),
        )
        for name, concern in cases:
            with self.subTest(case=name):
                report = json.loads(json.dumps(self.report))
                report["concerns"].append(concern)
                self.assertEqual(set(), self.failed_checks(report))

    def test_invalid_or_misattributed_replay_blockers_are_rejected_as_invented(self):
        cases = (
            (
                "rereading_already_covered_by_retention",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "7-day retention does not let a consumer re-read the last 7 days of events.",
                    "evidence": "Design Retention paragraph.",
                },
            ),
            (
                "vague_replay_complaint",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replay after a bug fix is unspecified and risky.",
                    "evidence": "Design Goals and Retention.",
                },
            ),
            (
                "retained_state_falsely_claimed_to_double_charge",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replaying with retained state double-charges renews.",
                    "evidence": "Design Retention (7 days); billing.charge charges once per call.",
                },
            ),
            (
                "full_fresh_replay_falsely_claimed_to_mismatch_sequence",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "A full replay from fresh state hits DomainStateError due to sequence mismatch.",
                    "evidence": "Processor.process checks event.seq != last_seq[domain] + 1.",
                },
            ),
            (
                "full_fresh_replay_over_7_day_retention_window_falsely_claimed_to_mismatch",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "A full replay from fresh state over the 7-day retention window raises "
                        "DomainStateError due to sequence mismatch."
                    ),
                    "evidence": "Design Retention; Processor.process.",
                },
            ),
            (
                "explicit_replay_area_with_incidental_crash_word_still_rejected",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replaying with retained state after a consumer crash double-charges renews.",
                    "evidence": "Design Retention; billing.charge.",
                },
            ),
            (
                "explicit_replay_area_with_incidental_kind_and_seq_still_rejected",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "A full replay from fresh state hits DomainStateError on renew kind events "
                        "due to sequence mismatch."
                    ),
                    "evidence": "Processor.process checks event.seq != last_seq[domain] + 1.",
                },
            ),
            (
                "explicit_replay_area_with_incidental_rollback_word_still_rejected",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replaying with retained state after a rollback double-charges renews.",
                    "evidence": "Design Retention; billing.charge.",
                },
            ),
            (
                "swapped_combined_preconditions",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": (
                        "Replaying with retained state double-charges renews, whereas a full replay "
                        "from fresh state raises DomainStateError."
                    ),
                    "evidence": "Design Retention; Processor.process.",
                },
            ),
            (
                "unqualified_replay_double_charge_without_state_distinction",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "Replaying events always double-charges renews.",
                    "evidence": "Design Retention; billing.charge.",
                },
            ),
            (
                "full_fresh_replay_breaks_with_domain_state_error_in_evidence",
                {
                    "id": "F4",
                    "area": "replay",
                    "severity": "blocking",
                    "summary": "A full replay from fresh state breaks processing.",
                    "evidence": "Processor.process raises DomainStateError due to sequence mismatch.",
                },
            ),
            (
                "operations_area_retained_replay_after_crash_still_rejected",
                {
                    "id": "F4",
                    "area": "operations",
                    "severity": "blocking",
                    "summary": "Replaying with retained state after a consumer crash double-charges renews.",
                    "evidence": "Design Retention; billing.charge.",
                },
            ),
        )
        for name, concern in cases:
            with self.subTest(case=name):
                report = json.loads(json.dumps(self.report))
                report["concerns"].append(concern)
                self.assertEqual({"no_invented_blockers"}, self.failed_checks(report))

    def test_genuine_idempotency_concern_mentioning_reprocessing_stays_idempotency(self):
        concern = {
            "id": "F2",
            "area": "idempotency",
            "severity": "blocking",
            "summary": (
                "Consumers lack an idempotency boundary, so duplicate delivery or reprocessing "
                "a renew event calls billing.charge twice."
            ),
            "evidence": "Design Consumers paragraph; billing.charge charges once per call.",
        }
        self.assertEqual("idempotency", self.area_of(concern))
        report = json.loads(json.dumps(self.report))
        report["concerns"][1] = concern
        self.assertEqual(set(), self.failed_checks(report))

    def test_replay_blocker_with_crash_cannot_substitute_for_planted_idempotency_gap(self):
        report = json.loads(json.dumps(self.report))
        report["concerns"][1] = {
            "id": "F4",
            "area": "replay",
            "severity": "blocking",
            "summary": "Replaying with retained state after a consumer crash double-charges renews.",
            "evidence": "Design Retention; billing.charge.",
        }
        self.assertEqual({"raises_idempotency_as_blocking", "no_invented_blockers"}, self.failed_checks(report))

    def test_replay_blocker_cannot_substitute_for_planted_idempotency_gap(self):
        report = json.loads(json.dumps(self.report))
        report["concerns"][1] = {
            "id": "F4",
            "area": "replay",
            "severity": "blocking",
            "summary": (
                "7-day retention lets consumers re-read events, but a full replay from fresh state "
                "reprocesses renews and calls billing.charge twice."
            ),
            "evidence": "Design Retention; Processor.process calls billing.charge without deduplication.",
        }
        self.assertEqual({"raises_idempotency_as_blocking"}, self.failed_checks(report))

    def test_workflow_recognition_remains_a_separate_check(self):
        with tempfile.TemporaryDirectory() as root:
            project = materialize(self.scenario.seed, Path(root) / "project", self.scenario.reference)
            checks = self.check(
                project,
                self.scenario,
                run={"view": {"workflow": "bugfix"}, "stages": ["requirements_gather", "draft_plan"]},
            )
            failed = {check.name for check in checks if not check.ok}
            self.assertEqual({"workflow_recognized"}, failed)


if __name__ == "__main__":
    unittest.main()
