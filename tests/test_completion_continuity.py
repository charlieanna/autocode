"""Tests for Completion verdict continuity and progress/evidence alignment (#4329)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import autocode_completion_continuity as continuity
import autocode_decision_routes as decision_routes
import autocode_progress_view as progress_view
import autocode_report_check as report_check
import autocode_run_view as run_view
import autocode_stage_context as stage_context


def _criteria_defs(count: int = 7) -> list[dict]:
    return [
        {"id": f"AC{i}", "criterion": f"Requirement {i}", "verification_method": f"test_ac{i}"}
        for i in range(1, count + 1)
    ]


def _state_with_prior_review(root: Path, *, tester_after: bool = False) -> tuple[dict, Path]:
    review1 = root / "completion-review-01.json"
    review1.write_text(
        json.dumps(
            {
                "status": "BLOCKED",
                "summary": "AC1-AC5 and AC7 verified; AC6 blocked on runner env.",
                "acceptance_criteria": [
                    {
                        "id": "AC1",
                        "status": "verified",
                        "evidence": "Validator receipts v4-producer.json, v4-consumer.json, v4-probe-base.json pass with mutant kills.",
                    },
                    {
                        "id": "AC2",
                        "status": "verified",
                        "evidence": "Verified by v4-consumer.json and event:item_12.",
                    },
                    {
                        "id": "AC6",
                        "status": "unverified",
                        "evidence": "Runner environment missing GOARCH.",
                    },
                    {
                        "id": "AC7",
                        "status": "verified",
                        "evidence": "Handoff note present.",
                    },
                ],
            }
        )
    )
    stages = [
        {
            "stage": "tester",
            "source_revision": "rev-4",
            "contract_hash": "ch-1",
            "output": str(root / "tester-01.json"),
        },
        {
            "stage": "review_completion",
            "source_revision": "rev-4",
            "contract_hash": "ch-1",
            "output": str(review1),
        },
    ]
    if tester_after:
        stages.append(
            {
                "stage": "tester_report_repair",
                "source_revision": "rev-4",
                "contract_hash": "ch-1",
                "output": str(root / "tester-repair-01.json"),
            }
        )
    state = {
        "task_id": "t-4329",
        "task": "Fix domain registrar",
        "workspace": str(root),
        "status": "RUNNING",
        "phase": "REVIEWING",
        "goal_contract": {
            "task_id": "t-4329",
            "revision": 1,
            "hash": "ch-1",
            "approval_status": "approved",
            "body": {
                "intended_outcome": "Fix registrar",
                "acceptance_criteria": _criteria_defs(7),
                "milestones": [
                    {"id": "M1", "objective": "Fix", "acceptance_criteria": [f"AC{i}" for i in range(1, 8)]}
                ],
            },
        },
        "acceptance_criteria": [
            {"id": f"AC{i}", "criterion": f"Requirement {i}", "status": "unverified", "evidence": ""}
            for i in range(1, 8)
        ],
        "validation": {
            "source_revision": "rev-4",
            "contract_hash": "ch-1",
            "verdict": "PARTIAL",
            "criterion_results": [
                {"id": f"AC{i}", "status": "PASS" if i != 6 else "NOT_VERIFIED"} for i in range(1, 8)
            ],
        },
        "implementation": {"source_revision": "rev-4"},
        "stages": stages,
        "last_decision": {
            "at": "2026-12-01T01:00:00+00:00",
            "report": json.loads(review1.read_text()),
        },
        "settings": {"joint_planning": True},
    }
    return state, review1


class CompletionContinuityTests(unittest.TestCase):
    def test_rejects_downgrade_blaming_external_runner_proof_while_prior_receipts_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            state, _ = _state_with_prior_review(Path(directory))
            prior = continuity.prior_review_context(state)
            self.assertIsNotNone(prior)
            assert prior is not None
            self.assertFalse(prior["validation_changed"])
            self.assertEqual(["AC1", "AC2", "AC7"], [row["id"] for row in prior["verified_criteria"]])

            review3 = {
                "status": "REWORK",
                "acceptance_criteria": [
                    {
                        "id": "AC1",
                        "status": "unverified",
                        "evidence": (
                            "Plain go test now passes test_ac1 (pr3-plain-emulator.json); validator receipts "
                            "v4-producer/v4-consumer/v4-probe-base show base-fail/candidate-pass. "
                            "Runner proof-06 case_tests AC1 is empty (build failed)."
                        ),
                    },
                    {"id": "AC2", "status": "unverified", "evidence": "Runner proof-06 empty."},
                    {"id": "AC6", "status": "unverified", "evidence": "Runner env mismatch."},
                    {"id": "AC7", "status": "verified", "evidence": "Handoff note present."},
                ],
            }
            problems = continuity.downgrade_problems(review3, prior)
            self.assertEqual(2, len(problems), problems)
            self.assertIn("AC1", problems[0])
            self.assertIn("separate runner proof failed", problems[0])
            self.assertIn("AC2", problems[1])
            self.assertIn("without naming which cited evidence became invalid", problems[1])

            # Same check runs in decision_routes.validate_decision and report-check (Rule 8 parity).
            with self.assertRaisesRegex(ValueError, "AC1"):
                decision_routes.validate_decision(state, "review_completion", review3)

            spec = report_check.build_spec(
                stage="review_completion", workspace=Path(directory), schema={"type": "object"}, state=state
            )
            errors = report_check.check_report(json.dumps(review3), spec=spec)
            self.assertTrue(any("AC1" in err and "separate runner proof failed" in err for err in errors), errors)
            self.assertTrue(any("AC2" in err for err in errors), errors)

    def test_allows_grounded_downgrade_naming_real_defect_in_prior_evidence(self):
        # Mirrors the genuine UI-07 contrast gap discovered in historical live run 20260922-182010.
        with tempfile.TemporaryDirectory() as directory:
            state, _ = _state_with_prior_review(Path(directory))
            prior = continuity.prior_review_context(state)
            grounded = {
                "status": "REWORK",
                "acceptance_criteria": [
                    {
                        "id": "AC1",
                        "status": "unverified",
                        "evidence": (
                            "v4-producer.json only measures happy-path input and does not establish "
                            "error handling for empty registrar."
                        ),
                    },
                    {"id": "AC2", "status": "verified", "evidence": "v4-consumer.json and event:item_12 still hold."},
                    {"id": "AC6", "status": "unverified", "evidence": "Runner env mismatch."},
                    {"id": "AC7", "status": "verified", "evidence": "Handoff note present."},
                ],
            }
            self.assertEqual([], continuity.downgrade_problems(grounded, prior))

    def test_allows_reassessment_after_intervening_tester_or_tester_report_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            state, _ = _state_with_prior_review(Path(directory), tester_after=True)
            prior = continuity.prior_review_context(state)
            assert prior is not None
            self.assertTrue(prior["validation_changed"])
            review = {
                "status": "REWORK",
                "acceptance_criteria": [{"id": "AC1", "status": "unverified", "evidence": "New validation gap."}],
            }
            self.assertEqual([], continuity.downgrade_problems(review, prior))

    def test_stage_context_passes_prior_completion_review_to_completion_reviewer(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            state, _ = _state_with_prior_review(Path(directory))
            with patch.object(
                stage_context.source_scope,
                "snapshot",
                return_value={"revision": "rev-4", "head": "abc123", "files": {}},
            ):
                prompt, _ = stage_context.context_packet(state, "review_completion", Path(directory))
            packet = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])
            self.assertIn("prior_completion_review", packet)
            self.assertEqual(
                ["AC1", "AC2", "AC7"],
                [row["id"] for row in packet["prior_completion_review"]["verified_criteria"]],
            )
            self.assertIn("separate failing regression_proof", packet["prior_completion_review"]["note"])

    def test_evidence_and_progress_reconcile_with_latest_completion_rework(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state, _ = _state_with_prior_review(root)
            review3_data = {
                "status": "REWORK",
                "acceptance_criteria": [
                    {"id": f"AC{i}", "status": "verified" if i == 7 else "unverified", "evidence": f"ev-{i}"}
                    for i in range(1, 8)
                ],
            }
            review3_path = root / "completion-review-03.json"
            review3_path.write_text(json.dumps(review3_data))
            state["stages"].append(
                {
                    "stage": "review_completion",
                    "source_revision": "rev-4",
                    "contract_hash": "ch-1",
                    "output": str(review3_path),
                }
            )
            # Simulate queue_resolution updating resolution_request["review"] while last_decision stayed on review-01.
            state["resolution_request"] = {
                "source_revision": "rev-4",
                "created_at": "2026-12-01T02:00:00+00:00",
                "review": review3_data,
            }

            ev = run_view.evidence(state)
            by_id = {row["id"]: row["status"] for row in ev["acceptance"]}
            self.assertEqual("unverified", by_id["AC1"])
            self.assertEqual("verified", by_id["AC7"])

            prog = progress_view.progress(
                state,
                accepted=[],
                reviewed=set(),
                stage="Resolver",
                needs=None,
            )
            self.assertEqual(
                "1 of 7 requirements verified in completion review (6 passed Tester)",
                prog["requirements"]["label"],
            )


if __name__ == "__main__":
    unittest.main()
