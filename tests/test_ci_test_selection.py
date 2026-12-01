"""Focused selection covers dynamic resources and public fake consumers."""

import unittest
from pathlib import Path

import ci_test_selection as dependencies
import run_suite


class AccessTransportConsumerTests(unittest.TestCase):
    def test_risk_scripted_tests_keep_proof_and_pin_consumers(self):
        consumers = {
            "tests.test_risk_cli",
            "tests.test_risk_fixture_named_proof",
            "tests.test_scenario_changed_code_fixtures",
        }
        available = dict.fromkeys(consumers | {"tests.test_unrelated"}, "")
        for path in (
            "scenarios/harness/fake_changed_code.py",
            "scenarios/catalog/ladder-18-durable-lease-queue/reference/tests/test_behavior.py",
            "scenarios/catalog/ladder-18-durable-lease-queue/broken/non-atomic-claim/tests/test_behavior.py",
            "scenarios/catalog/ladder-18-durable-lease-queue/broken/process-local-tokens/tests/test_behavior.py",
            "scenarios/catalog/ladder-19-transactional-outbox/reference/tests/test_behavior.py",
            "scenarios/catalog/ladder-19-transactional-outbox/broken/ack-with-exception-rollback/tests/test_behavior.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(consumers, set(run_suite.select_tests([path], available)))

    def test_job_retry_admission_selects_public_route_and_status_consumers(self):
        consumers = {"tests.test_job_route", "tests.test_needs_execution_matrix", "tests.test_status_observation"}
        available = {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""}
        selected = run_suite.select_tests(["tools/autocode_job_retry_admission.py"], available)
        self.assertEqual(consumers, set(selected))

    def test_evidence_catalogue_keeps_its_mutation_consumer(self):
        consumer = "tests.test_catalogue_t14"
        selected = run_suite.select_tests(
            ["tests/test_catalogue_t06.py"],
            {"tests.test_catalogue_t06": "", consumer: "", "tests.test_unrelated": ""},
        )
        retained, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertIn(consumer, retained)

    def test_diagnostic_capture_keeps_bounded_ownership_consumers(self):
        available = {
            "tests.test_claim_evidence": "",
            "tests.test_captured_process": "",
            "tests.test_metadata_custody": "",
        }
        for path in (
            "tools/autocode_diagnostics_comparison.py",
            "tools/autocode_capture_command.py",
            "tools/autocode_captured_process.py",
        ):
            selected = run_suite.select_tests([path], available)
            self.assertIn("tests.test_claim_evidence", selected)
            if path.endswith("autocode_captured_process.py"):
                self.assertIn("tests.test_captured_process", selected)
            if not path.endswith("autocode_capture_command.py"):
                self.assertIn("tests.test_metadata_custody", selected)

    def test_scratch_source_identity_keeps_its_safety_tests(self):
        available = {"tests.test_scratch_copy_identity": "", "tests.test_scratch_link_binding": ""}
        selected = run_suite.select_tests(["tools/autocode_source_snapshot.py"], available)
        self.assertEqual(set(available), set(selected))
        selected = run_suite.select_tests(["tools/autocode_scratch_preparation.py"], available)
        self.assertIn("tests.test_scratch_copy_identity", selected)

    def test_shared_scratch_copy_changes_keep_indirect_proof_consumers(self):
        consumers = {
            "tests.test_autocode_protected_oracles",
            "tests.test_design_check_job",
            "tests.test_protected_test_links",
            "tests.test_review_mutation_runtime",
            "tests.test_review_proof",
            "tests.test_scratch_copy_identity",
            "tests.test_scratch_link_binding",
            "tests.test_source_reconciliation",
            "tests.test_verification_preparation",
        }
        available = {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""}
        for path in ("tools/autocode_scratch_preparation.py", "tools/autocode_source_snapshot.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], available)
                self.assertEqual(consumers, set(selected))

    def test_named_collection_changes_keep_observation_custody_tests(self):
        selected = run_suite.select_tests(
            ["tools/autocode_named_collection.py"],
            {"tests.test_requirements_observations": "", "tests.test_unrelated": ""},
        )
        self.assertIn("tests.test_requirements_observations", selected)

    def test_bounded_status_observation_keeps_retained_retry_consumers(self):
        consumers = {
            "tests.test_acceptance_retry_resume_cli",
            "tests.test_acceptance_verification_retry",
            "tests.test_recovery_history",
            "tests.test_status_observation",
            "tests.test_status_updates",
            "tests.test_status_command",
            "tests.test_report_repair_view",
            "tests.test_catalog_reconciliation",
            "tests.test_source_reconciliation",
            "tests.test_visual_runtime",
        }
        for source in ("tools/autocode_status_observation.py", "tools/autocode_status_observation_worker.py"):
            with self.subTest(source=source):
                selected = run_suite.select_tests(
                    [source], {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""}
                )
                self.assertTrue(consumers <= set(selected))

    def test_answer_ingresses_keep_the_requirements_lifecycle_consumers_when_slow(self):
        consumers = {
            "tests.test_chat_cli",
            "tests.test_command_flow",
            "tests.test_skip_requirements",
            "tests.test_requirements_review",
        }
        for source in (
            "tools/autocode.py",
            "tools/autocode_action_decisions.py",
            "tools/autocode_requirements_chat.py",
            "tools/autocode_skip_requirements.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], dict.fromkeys(consumers, ""))
                kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "slow"))
                self.assertEqual(consumers, set(kept))

    def test_report_check_keeps_each_wire_protocol_and_retained_plan_consumer_when_slow(self):
        consumers = {
            "tests.test_report_check",
            "tests.test_report_check_conversations",
            "tests.test_report_check_retention",
        }
        selected = run_suite.select_tests(
            ["tools/autocode_report_check.py"], {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "30s"))
        self.assertEqual(consumers, set(kept))

    def test_stage_activity_keeps_public_display_and_existing_cli_consumers_when_slow(self):
        consumers = {
            "tests.test_retained_attempt_display",
            "tests.test_stage_pipeline",
            "tests.test_stage_decisions",
            "tests.test_progress_view",
            "tests.test_liveness",
            "tests.test_run_stage_models",
            "tests.test_chat_view",
            "tests.test_chat_progress",
            "tests.test_json_contract",
            "tests.test_json_status_observer_cli",
            *dependencies.CORE_CONSUMERS,
            *dependencies.PUBLIC_FLOW_CONSUMERS,
        }
        selected = run_suite.select_tests(
            ["tools/autocode_stage_activity.py"], {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "30s"))
        self.assertEqual(consumers, set(kept))

    def test_nullable_public_observations_keep_each_client_and_protected_action_consumer_when_slow(self):
        consumers = {
            "tests.test_actionless_consumers",
            "tests.test_issue",
            "tests.test_multicomponent",
            "tests.test_demo",
            "tests.test_conformance_actionless",
            "tests.test_taskrun_no_action",
            "tests.test_taskrun_recovery",
        }
        for path in (
            "tools/autocode_issue.py",
            "tools/autocode_multicomponent.py",
            "tools/autocode_demo.py",
            "scenarios/harness/driver.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "30s"))
                self.assertEqual(consumers, set(kept))

    def test_conformance_harness_keeps_actionless_and_existing_allowance_contracts(self):
        consumers = {"tests.test_conformance_actionless", "tests.test_planning_allowance_cli"}
        selected = run_suite.select_tests(
            ["scenarios/harness/conformance.py"], {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "30s"))
        self.assertEqual(consumers, set(kept))

    def test_tested_source_capture_keeps_both_source_and_public_attribution_consumers_when_slow(self):
        consumers = {
            "tests.test_ci_tested_source",
            "tests.test_attribute_failure",
            "tests.test_attribute_failure_source",
        }
        selected = run_suite.select_tests(
            ["tools/ci_tested_source.py"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_operational_fact_helpers_keep_protected_and_machinery_consumers_when_slow(self):
        consumers = {
            "tests.test_operational_disposition",
            "tests.test_operational_exhaustion_public_contract",
            "tests.test_operational_information",
            "tests.test_operational_pause_authority",
            "tests.test_operational_reconsideration",
            "tests.test_operational_recovery",
            "tests.test_human_publication",
            "tests.test_resolver_human",
            "tests.test_resolver_runtime",
            "tests.test_startup_timeout_person_view",
            "tests.test_pause_authority",
            "tests.test_goals",
            "tests.test_operational_block",
            "tests.test_metadata_operational_block",
            "tests.test_model_listing_failure",
            "tests.test_model_listing_failure_cli",
            "tests.test_verification_preparation_failure",
            "tests.test_repaired_acceptance_no_progress",
            "tests.test_operational_hold",
            "tests.test_approval_provenance_cli",
            "tests.test_dispatch",
            "tests.test_planning",
            "tests.test_quota_worker",
            "tests.test_finalizer_timeouts",
            "tests.test_activity_runtime",
            "tests.test_autocode",
            "tests.test_member_stop_settings",
            "tests.test_subprocess",
            "tests.test_unlimited_iterations",
            "tests.test_completion_timeout_recovery",
            "tests.test_milestone_checkpoints",
            "tests.test_saved_run_replay_cli",
        }
        for path in (
            "tools/autocode_operational_disposition.py",
            "tools/autocode_operational_admission.py",
            "tools/autocode_operational_outcome.py",
            "tools/autocode_operational_receipt_identity.py",
            "tools/autocode_operational_hold.py",
            "tools/autocode_owned_operations.py",
            "tools/autocode_recovery_accounting.py",
            "tests/operational_fixtures.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests(
                    [path], {**{name: "" for name in consumers}, "tests.test_unrelated": ""}
                )
                kept, _ = run_suite.drop_slow(selected, {name: "30s" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_shared_action_inventory_retains_every_original_argument_consumer(self):
        original = dependencies.dependencies("tools/autocode_args.py")
        selected = dependencies.dependencies("tools/autocode_owned_operations.py")
        self.assertLessEqual(original, selected)
        self.assertLessEqual(set(dependencies.OPERATIONAL_CONSUMERS), selected)
        choices = run_suite.select_tests(["tools/autocode_owned_operations.py"], {name: "" for name in selected})
        kept, _ = run_suite.drop_slow(choices, {name: "30s" for name in selected})
        self.assertEqual(selected, set(kept))

    def test_digest_prefix_keeps_its_direct_no_process_consumer_when_slow(self):
        selected = run_suite.select_tests(
            ["tools/autocode_util.py"], {"tests.test_util_digest_prefix": "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {"tests.test_util_digest_prefix": "30s"})
        self.assertEqual({"tests.test_util_digest_prefix"}, set(kept))

    def test_codex_settings_facade_keeps_its_owned_metadata_consumers_when_slow(self):
        consumers = {
            "tests.test_autocode_support",
            "tests.test_catalogue_t09",
            "tests.test_catalogue_t11",
            "tests.test_metadata_preflight",
            "tests.test_metadata_startup",
            "tests.test_run_setup_boundary",
        }
        selected = run_suite.select_tests(
            ["tools/autocode_codex_settings.py"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_terminal_stop_views_keep_the_ladder_outcome_scenario_even_when_slow(self):
        consumer = "scenarios.test_escalation"
        for path in ("tools/autocode_run_view.py", "tools/autocode_recovery_view.py"):
            with self.subTest(path=path):
                selected, skipped = run_suite.scenario_selection([path], {consumer: "60s"})
                self.assertIn(consumer, selected)
                self.assertNotIn(consumer, skipped)
                self.assertNotIn("scenarios.test_adversarial_runner", selected)

    def test_acceptance_ordering_keeps_its_public_projection_consumers_when_slow(self):
        consumers = {"tests.test_acceptance_archive_order", "tests.test_replay_transport", "tests.test_usage"}
        selected = run_suite.select_tests(
            ["tools/autocode_acceptance_tests.py"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_attempt_ledger_keeps_its_planning_and_usage_consumers_when_slow(self):
        consumers = {
            "tests.test_attempt_ledger",
            "tests.test_planning_calls",
            "tests.test_usage",
            "tests.test_cost",
            "tests.test_cost_breakdown",
            "tests.test_escalation_view",
            "tests.test_efficiency",
            "tests.test_resolve_repair",
            "tests.test_retained_attempt_display",
        }
        selected = run_suite.select_tests(
            ["tools/autocode_attempt_ledger.py"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_mutation_checkpoint_keeps_its_public_cli_consumer_when_slow(self):
        consumer = "tests.test_mutation_continuation_cli"
        for path in (
            "tools/autocode_mutation_checkpoint.py",
            "tools/autocode_mutation_check.py",
            "tools/autocode_changed_code_continuation.py",
            "tools/autocode_changed_code_proof.py",
            "tools/autocode_completion_result.py",
            "tools/autocode_regression.py",
            "tests/test_changed_code_evidence_cli.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual({consumer}, set(kept))

    def test_approval_identity_keeps_indirect_cancellation_and_recovery_consumers_when_slow(self):
        consumers = {
            "tests.test_native_abandon_constructor",
            "tests.test_native_report_repair",
            "tests.test_verification_repair_retirement",
            "tests.test_changeset_barrier",
        }
        selected = run_suite.select_tests(
            ["tools/autocode_contract_identity.py"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_capture_helper_keeps_process_and_public_consumers_when_slow(self):
        consumers = {
            "tests.test_captured_process",
            "tests.test_capture_family",
            "tests.test_connection_processes",
            "tests.test_local_run",
            "tests.test_metadata_custody",
            "tests.test_metadata_preflight",
            "tests.test_metadata_recovery",
            "tests.test_metadata_parent_recovery",
            "tests.test_metadata_startup",
            "tests.test_process_without_psutil",
            "tests.test_taskrun",
            "tests.test_tool_containment_parallel",
        }
        for path in (
            "tools/autocode_capture_reaper.py",
            "tools/autocode_capture_family.py",
            "tools/autocode_captured_process.py",
            "tools/autocode_metadata_custody.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in (*consumers, "tests.test_unrelated")})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_native_metadata_fixture_keeps_both_recovery_consumers_when_slow(self):
        consumers = {"tests.test_metadata_recovery", "tests.test_metadata_parent_recovery"}
        selected = run_suite.select_tests(
            ["tests/metadata_capture_fixture.py"], {name: "" for name in (*consumers, "tests.test_unrelated")}
        )
        kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
        self.assertEqual(consumers, set(kept))

    def test_model_listing_failure_keeps_public_cli_and_policy_consumers_when_slow(self):
        consumers = {"tests.test_model_listing_failure", "tests.test_model_listing_failure_cli"}
        for path in (
            "tools/providers/command.py",
            "tools/autocode_model_listing_failure.py",
            "tools/autocode_model_listing_failure_recovery.py",
            "tools/autocode_run_actions.py",
            "tools/autocode_action_recovery.py",
            "tools/autocode_run_view.py",
            "tools/autocode_recovery_view.py",
            "tools/autocode_status_command.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests(
                    [path], {**{module: "" for module in consumers}, "tests.test_unrelated": ""}
                )
                kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_verification_preparation_keeps_diagnostic_and_no_person_cli_consumers_when_slow(self):
        consumers = {"tests.test_storage_errors", "tests.test_verification_preparation_failure"}
        for path in (
            "tools/autocode_storage_errors.py",
            "tools/autocode_verification_copy.py",
            "tools/autocode_verification_failure.py",
            "tools/autocode_verification_failure_recovery.py",
            "tools/autocode_provider_launch.py",
            "tools/autocode_recovery_dispatch.py",
            "tools/autocode_action_recovery.py",
            "tools/autocode_run_view.py",
            "tools/autocode_recovery_view.py",
            "tools/autocode_recovery_history.py",
            "tools/autocode_status_command.py",
            "tools/autocode_status_summary.py",
            "tools/autocode_stop_explanations.py",
            "tools/autocode_progress_view.py",
            "tools/autocode_chat_view.py",
            "tools/autocode_chat_client.py",
            "tools/autocode_build_loop.py",
            "scenarios/harness/driver.py",
            "docs/schemas/status-view.schema.json",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests(
                    [path], {**{module: "" for module in consumers}, "tests.test_unrelated": ""}
                )
                kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_python_self_suite_policy_keeps_its_public_counterexamples_when_slow(self):
        consumers = {
            "tests.test_python_self_suite",
            "tests.test_python_self_suite_cli",
            "tests.test_acceptance_self_suite_preflight",
        }
        for path in (
            "tools/autocode_python_self_suite.py",
            "tools/autocode_wrapped_runner.py",
            "tools/autocode_acceptance_tests_job.py",
            "tools/autocode_verify.py",
            "tools/autocode_scratch_suites.py",
            "tools/autocode_verification_preparation.py",
            "tools/autocode_verification_prepare_worker.py",
            "tools/autocode_action_authority.py",
            "tools/units/autoreview.py",
            "tools/prompts/acceptance-tests.md",
            "tools/prompts/fragments/test-cases/named-proof-note.md",
            "tools/prompts/fragments/autoplanner/example-criteria-rule.md",
            "tests/fixtures/python_self_suite.py.txt",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in (*consumers, "tests.test_unrelated")})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_contained_tester_hint_keeps_actual_packet_and_projection_controls(self):
        consumers = {"tests.test_tester_executed_proof", "tests.test_proof_projection"}
        for path in (
            "tools/autocode.py",
            "tools/autocode_context.py",
            "tools/autocode_role_launch.py",
            "tools/autocode_provider_launch.py",
            "tools/autocode_native_image.py",
            "tools/autocode_proof_projection.py",
            "tools/prompts/fragments/provider-launch/containment-prompt-06.md",
            "tools/prompts/fragments/provider-launch/containment-prompt-07.md",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in [*consumers, "tests.test_unrelated"]})
                self.assertTrue(consumers <= selected.keys())

    def test_plan_review_content_keeps_the_public_approval_regression_when_slow(self):
        consumer = "tests.test_plan_review_cli"
        for path in (
            "tools/autocode_plan_file.py",
            "tools/autocode_run_view.py",
            "docs/schemas/status-view.schema.json",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_plan_export_keeps_public_reapproval_checks_when_slow(self):
        consumer = "tests.test_acceptance_tests"
        for source in ("tools/autocode_plan_file.py", "tools/autocode_plan_command.py"):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_command_cancellation_keeps_the_public_stop_and_ownership_regressions_when_slow(self):
        consumers = {"tests.test_stop_now_runner_check_cli", "tests.test_runner_check_cancellation"}
        for path in (
            "tools/autocode_command_supervision.py",
            "tools/autocode_controller_owner.py",
            "tools/autocode_pause_offer.py",
            "tools/autocode_runner_check.py",
            "tools/autocode_run_setup.py",
            "tools/autocode_process.py",
            "tools/autocode_interventions.py",
            "tools/autocode_stop.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in (*consumers, "tests.test_unrelated")})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))
                self.assertNotIn("tests.test_unrelated", kept)

    def test_job_interruption_keeps_the_public_writer_and_source_custody_regressions(self):
        consumers = {"tests.test_job_person_stop", "tests.test_stop_now_job_cli"}
        for path in (
            "tools/autocode_job_failure.py",
            "tools/autocode_job_source.py",
            "tools/autocode_run_records.py",
            "tools/autocode_stop.py",
            "tools/autocode_interventions.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in (*consumers, "tests.test_unrelated")})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))
                self.assertNotIn("tests.test_unrelated", kept)

    def test_required_reliability_oracles_keep_their_process_outcome_counterexamples(self):
        consumer = "scenarios.test_reliability_oracle_outcomes"
        for scenario in (
            "greenfield-todo-cli",
            "feature-timesheet-by-project",
            "bugfix-iso-weeks",
            "bugfix-realrepo-docutils-number-lines",
        ):
            with self.subTest(scenario=scenario):
                selected, _ = run_suite.scenario_selection([f"scenarios/catalog/{scenario}/oracle.py"], {})
                self.assertIn(consumer, selected)

    def test_transport_changes_keep_the_public_startup_failure_regression_when_slow(self):
        consumer = "tests.test_model_preflight_budgets"
        selected = run_suite.select_tests(["tools/provider_conformance_transport.py"], {consumer: ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertIn(consumer, kept)

    def test_kilo_readiness_keeps_its_budget_and_selected_tool_consumer_when_slow(self):
        consumer = "tests.test_model_preflight_budgets"
        for source in (
            "tools/autocode_build_loop.py",
            "tools/autocode_tool_admission.py",
            "tools/autocode_tool_handoff.py",
            "tools/providers/kilocode.py",
            "tools/providers/kilocode_policy.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))


class DynamicDependenciesTests(unittest.TestCase):
    def test_stalled_review_changes_keep_the_public_retry_regression_when_slow(self):
        consumer = "tests.test_repeated_tester_timeout_cli"
        for source in ("tools/autocode_stage_stalls.py", "tools/autocode_stage_recovery.py"):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_kilo_tool_readiness_keeps_its_mixed_transport_cli_regression_when_slow(self):
        consumer = "tests.test_kilo_tool_readiness_cli"
        for source in (
            "tools/autocode_build_loop.py",
            "tools/autocode_tool_admission.py",
            "tools/autocode_tool_handoff.py",
            "tools/providers/kilocode.py",
            "tools/providers/kilocode_policy.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_named_action_transport_keeps_its_public_consumers_when_slow(self):
        consumers = {"tests.test_pause_status_cli", "tests.test_checkpoint_reconciliation", "tests.test_worker_flow"}
        for source in ("tools/autocode_pause_command.py", "tools/autocode_run_view.py"):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {name: "" for name in consumers})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_repository_pytest_policy_keeps_its_execution_consumer_when_slow(self):
        consumer = "tests.test_repository_pytest"
        selected = run_suite.select_tests(["pyproject.toml"], {consumer: "", "tests.test_unrelated": ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_retained_validation_limit_keeps_the_public_upgrade_consumer_when_slow(self):
        consumer = "tests.test_validation_recovery_cli"
        for source in (
            "tools/autocode_validation_exhaustion_recovery.py",
            "tools/autocode_validation_rounds.py",
            "tools/autocode_resolver_human.py",
            "tools/autocode_action_authority.py",
            "tools/autocode_run_view.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_requirements_and_report_optimizations_keep_their_cli_regressions_when_slow(self):
        for consumer, paths in (
            (
                "tests.test_requirements_triage",
                ("tools/autocode_configure.py", "tools/autocode_requirements_triage.py"),
            ),
            (
                "tests.test_component_design",
                ("tools/autocode_requirements_triage.py",),
            ),
            (
                "tests.test_report_syntax_cli",
                ("tools/autocode_report_source.py", "tools/autocode_report_syntax.py", "tools/providers/opencode.py"),
            ),
        ):
            for path in paths:
                with self.subTest(path=path):
                    selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                    kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                    self.assertEqual([consumer], list(kept))

    def test_requirements_prompt_resources_keep_the_render_and_existing_public_consumers_when_slow(self):
        consumers = {
            "tests.test_schema_prompt_formatting",
            "tests.test_requirements_chat",
            "tests.test_prompt_rendering",
            "tests.test_chat_cli",
            "tests.test_requirements_review",
            "tests.test_requirements_job_cli",
        }
        for source in (
            "tools/autocode_requirements_prompt.py",
            "tools/prompts/requirements-gather.md",
            "tools/prompts/fragments/autoplanner/requirements-conversation.md",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {name: "" for name in consumers})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_shared_language_policy_keeps_provider_and_native_launch_consumers(self):
        consumers = {
            "tests.test_response_language",
            "tests.test_role_launch",
            "tests.test_provider_launch",
            "tests.test_native_image",
            "tests.test_native_report_repair",
        }
        for source in ("tools/autocode_response_language.py", "tools/prompts/fragments/support/response-language.md"):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {name: "" for name in consumers})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_leaf_timing_keeps_the_public_cli_consumer_when_slow(self):
        consumer = "tests.test_phase_timing_cli"
        for source in (
            "tools/autocode_phase_timing.py",
            "tools/autocode_unit_request.py",
            "tools/autocode.py",
            "tools/autocode_regression.py",
            "tools/autocode_role_launch.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_scenario_requirements_provider_keeps_its_public_cli_consumer_when_slow(self):
        consumer = "tests.test_scenario_requirements_fixtures"
        selected = run_suite.select_tests(
            ["scenarios/harness/fake_codex.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_scripted_provider_keeps_event_identity_consumer_when_slow(self):
        consumer = "tests.test_fake_codex_event_identity"
        selected = run_suite.select_tests(
            ["scenarios/harness/fake_codex.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_agent_workflows_are_selected_for_changes_to_the_public_contract(self):
        consumers = {"tests.test_agent_step", "tests.test_mcp_server"}
        sources = dict.fromkeys((*consumers, "tests.test_unrelated"), "")
        for path in (
            ".github/workflows/tests.yml",
            ".claude-plugin/marketplace.json",
            "skills.sh.json",
            "examples/agent-step/mcp.json",
            "examples/agent-step/skills/autocode/SKILL.md",
            "tools/autocode_agent_background.py",
            "tools/autocode_agent_step.py",
            "tools/autocode_client_actions.py",
            "tools/autocode_mcp.py",
            "tools/autocode_run_view.py",
            "tools/autocode_taskrun.py",
            "tools/live_fixture_provider.py",
            "docs/schemas/status-view.schema.json",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], sources)
                self.assertEqual(consumers, set(selected))
                kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "slow"))
                self.assertEqual(consumers, set(kept))

    def test_public_status_contract_keeps_the_lifecycle_scenario_even_when_slow(self):
        consumer = "scenarios.test_conformance"
        for path in (
            ".github/workflows/tests.yml",
            "docs/schemas/status-view.schema.json",
            "tools/autocode_run_view.py",
        ):
            with self.subTest(path=path):
                selected, skipped = run_suite.scenario_selection([path], {consumer: "slow"})
                self.assertIn(consumer, selected)
                self.assertNotIn(consumer, skipped)

    def test_scripted_repair_source_keeps_its_lifecycle_cli_consumer_when_slow(self):
        consumer = "tests.test_risk_cli"
        selected = run_suite.select_tests(
            ["scenarios/harness/fake_codex.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_native_scenario_reasons_keep_their_exact_fixture_consumer_when_slow(self):
        consumer = "tests.test_native_scenario_fixture_reasons"
        selected = run_suite.select_tests(
            ["scenarios/harness/fake_changed_code.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_non_atomic_fixture_and_its_reasons_keep_the_risk_cli_when_slow(self):
        consumer = "tests.test_risk_cli"
        for source in (
            "scenarios/harness/fake_changed_code.py",
            "scenarios/catalog/ladder-18-durable-lease-queue/broken/non-atomic-claim/tests/test_behavior.py",
            "scenarios/catalog/ladder-18-durable-lease-queue/broken/process-local-tokens/tests/test_behavior.py",
            "scenarios/catalog/ladder-19-transactional-outbox/broken/ack-with-exception-rollback/tests/test_behavior.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_todo_fixture_bytes_and_reasons_keep_brief_cli_when_slow(self):
        consumer = "tests.test_brief_cli"
        for source in (
            "scenarios/harness/fake_changed_code.py",
            "scenarios/catalog/greenfield-todo-cli/reference/test_todo.py",
        ):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_ready_capture_batch_keeps_its_public_cli_consumer_when_slow(self):
        consumer = "tests.test_ready_capture_batch_cli"
        for source in ("tools/autocode_ready_capture_batch.py", "tools/autocode_stage_context.py"):
            with self.subTest(source=source):
                selected = run_suite.select_tests([source], {consumer: ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_planning_proof_policy_keeps_independent_bugfix_proof_when_slow(self):
        consumer = "tests.test_bugfix_workflow"
        selected = run_suite.select_tests(["tools/prompts/fragments/autoplanner/evidence-facts-02.md"], {consumer: ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_builder_proof_policy_keeps_both_prompt_paths_and_independent_bugfix_proof_when_slow(self):
        consumers = {"tests.test_test_cases", "tests.test_bugfix_workflow"}
        selected = run_suite.select_tests(
            ["tools/prompts/fragments/test-cases/builder-proof-note.md"], {name: "" for name in consumers}
        )
        kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
        self.assertEqual(consumers, set(kept))

    def test_replay_export_keeps_native_capture_refusal_cli_consumer(self):
        consumer = "tests.test_replay_native_capture_export_cli"
        selected = run_suite.select_tests(
            ["tools/autocode_replay_recording.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_claim_replay_keeps_its_named_result_tests(self):
        selected = run_suite.select_tests(
            ["tools/autocode_suite_claim_replay.py"],
            {"tests.test_requirements_observations": "", "tests.test_unrelated": ""},
        )
        self.assertIn("tests.test_requirements_observations", selected)

    def test_requirements_observations_keep_the_public_intake_to_planner_consumer(self):
        consumer = "tests.test_requirements_observations_cli"
        for path in (
            "tools/autocode_requirements_observations.py",
            "tools/autocode_report_edits.py",
            "tools/autocode_repaired_result.py",
            "tools/autocode_requirements_handoff.py",
            "tools/autocode_job_source.py",
            "tools/units/autoplanner.py",
            "tools/prompts/discovery.md",
            "tools/prompts/fragments/autoplanner/requirements-observation-reuse.md",
        ):
            selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
            kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
            self.assertIn(consumer, kept, path)

    def test_requirements_observation_guidance_keeps_its_authenticated_rendering_consumer(self):
        for path in (
            "tools/prompts/discovery.md",
            "tools/prompts/fragments/autoplanner/requirements-observation-reuse.md",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests(
                    [path], {"tests.test_requirements_observations": "", "tests.test_unrelated": ""}
                )
                self.assertEqual(["tests.test_requirements_observations"], list(selected))

    def test_scripted_changed_code_reasons_keep_the_protected_oracle_cli_regression(self):
        consumer = "tests.test_protected_oracles_cli"
        selected = run_suite.select_tests(["tools/goal_fixtures.py"], {consumer: "", "tests.test_unrelated": ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_legacy_guard_keeps_json_status_cli_regression(self):
        consumer = "tests.test_json_status_observer_cli"
        selected = run_suite.select_tests(
            ["tools/autocode_legacy_process.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
        self.assertEqual([consumer], list(kept))

    def test_source_recovery_keeps_its_no_provider_public_regression(self):
        self.assertIn(
            "tests.test_coordination_request_cli",
            dependencies.dependencies("tools/autocode_coordination_request_runtime.py"),
        )

    def test_coordinated_gate_keeps_its_public_cli_regression(self):
        for path in (
            "tools/autocode_coordination_gate.py",
            "tools/prompts/coordinated-plan-chat.md",
            "tools/autocode_chat_coordination.py",
            "tests/coordination_provider.py",
        ):
            self.assertIn("tests.test_coordination_gate_cli", dependencies.dependencies(path))

    def test_gate_interpretation_keeps_its_public_cli_regression(self):
        for path in ("tools/autocode_gate_chat.py", "tools/prompts/gate-chat.md", "tools/autocode_chat_client.py"):
            self.assertIn("tests.test_gate_chat_cli", dependencies.dependencies(path))

    def test_requirements_confirmation_keeps_the_public_chat_consumer(self):
        consumers = {"tests.test_chat_confirmation", "tests.test_chat_client"}
        selected = run_suite.select_tests(["tools/autocode_chat_confirmation.py"], {name: "" for name in consumers})
        kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
        self.assertEqual(consumers, set(kept))

    def test_coordination_provider_keeps_late_planner_scope_consumer(self):
        consumers = {
            "tests.test_coordination_tui_e2e",
            "tests.test_planning_scope_cli",
            "tests.test_coordination_gate_cli",
        }
        selected = run_suite.select_tests(
            ["tests/coordination_provider.py"],
            {**{name: "" for name in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
        self.assertEqual(consumers, set(kept))

    def test_workflow_policy_keeps_its_current_sequence_consumers(self):
        cases = {
            "tools/autocode_workflows.py": {"tests.test_requirements_first_cli", "tests.test_saved_run_replay_cli"},
        }
        for path, consumers in cases.items():
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in consumers})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_coordinated_composer_keeps_real_terminal_message_regression(self):
        consumer = "tests.test_chat_task_messages_cli"
        for path in (
            "tools/autocode_chat_task_messages.py",
            "tools/autocode_chat_messages.py",
            "tools/autocode_chat_coordination.py",
            "tools/autocode_chat_client.py",
            "tools/autocode_chat_tui.py",
            "tools/autocode_interventions.py",
            "tools/autocode_stop.py",
            "tools/autocode_coordination_conversation.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_coordinated_messages_keep_public_pause_answer_resume_regression(self):
        consumer = "tests.test_coordination_conversation_cli"
        for path in (
            "tools/autocode_coordination_conversation.py",
            "tools/autocode_coordination_conversation_runtime.py",
            "tools/autocode_coordination_message_watch.py",
            "tools/autocode_coordination_message_inbox.py",
            "tools/autocode_coordination_request.py",
            "tools/autocode_coordinate.py",
            "tools/autocode_taskrun.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_queued_feedback_keeps_public_revision_and_reopen_regression(self):
        consumer = "tests.test_intervention_plan_feedback_cli"
        for path in ("tools/autocode_goals.py", "tools/autocode_adaptive_planning.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_cancel_recovery_keeps_public_budget_reopen_regression(self):
        consumer = "tests.test_coordination_budget_cli"
        for path in ("tools/autocode_coordination_resume.py", "tools/autocode_coordination_store.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_ticket_title_trace_keeps_public_plan_and_reopen_consumer(self):
        consumer = "tests.test_ticket_title_cli"
        for path in ("tools/autocode_source_metadata.py", "tools/autocode_source_trace.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_coordinator_receipt_keeps_public_reopen_consumer(self):
        consumer = "tests.test_coordinate_receipt_cli"
        for path in ("tools/autocode_coordinate.py", "tools/autocode_chat_history.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_go_prerequisites_keep_public_execution_consumer(self):
        consumer = "tests.test_go_prerequisites_execution"
        for path in (
            "tools/autocode_go_test_prerequisites.py",
            "tools/autocode_acceptance_tests.py",
            "tools/autocode_acceptance_tests_job.py",
            "tools/autocode_verify.py",
            "tools/prompts/acceptance-tests.md",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_capability_startup_keeps_the_public_demo_consumer(self):
        consumers = {"tests.test_capability_startup", "tests.test_demo"}
        for path in ("tools/autocode_capability_startup.py", "tools/autocode_native_invocation.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in consumers})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_scripted_greeting_fixture_keeps_public_task_consumers(self):
        consumers = {
            "tests.test_live_fixture_changed_code",
            "tests.test_taskrun",
            "tests.test_agent_step",
            "tests.test_codex_capture_copy",
        }
        selected = run_suite.select_tests(["tools/live_fixture_provider.py"], {name: "" for name in consumers})
        kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
        self.assertEqual(consumers, set(kept))

    def test_execution_criteria_resources_keep_prepared_and_public_consumers(self):
        consumers = {"tests.test_execution_criteria_prompt", "tests.test_builder_criteria_cli"}
        for path in (
            "tools/autocode_execution_prompt.py",
            "tools/autocode_stage_context.py",
            "tools/autocode_report_schema.py",
            "tools/units/common.py",
            "tools/units/autoresolver.py",
            "tools/prompts/fragments/goals/execution-prompt.md",
            "tools/prompts/fragments/goals/criteria-definition-output.md",
            "tools/prompts/fragments/goals/criteria-id-output.md",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in consumers})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_empty_conflict_generation_keeps_the_public_request_consumer(self):
        consumer = "tests.test_conflict_generation_cli"
        for path in (
            "tools/autocode_trace_coverage.py",
            "tools/autocode_planning_report_policy.py",
            "tools/units/autoplanner.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_draft_failure_correction_keeps_its_public_admission_consumer(self):
        consumer = "tests.test_draft_failure_correction_cli"
        for path in (
            "tools/autocode_draft_failure_correction.py",
            "tools/autocode_report_repair_context.py",
            "tools/prompts/fragments/autoplanner/draft-failure-correction.md",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_provider_model_rules_keep_the_public_recovery_consumer(self):
        consumer = "tests.test_provider_route_recovery_cli"
        for path in (
            "tools/autocode_role_transport.py",
            "tools/autocode_quota_route.py",
            "tools/autocode_action_resolver.py",
            "tools/fake_command_tool.py",
            "tools/autocode_taskrun.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_the_quota_worker_keeps_its_dynamically_imported_fixture_consumer(self):
        consumer = "tests.test_quota_worker"
        selected = run_suite.select_tests(["tests/opencode_fixture_cli.py"], {consumer: "", "tests.test_unrelated": ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_builder_capture_guidance_keeps_its_public_capture_consumer(self):
        consumer = "tests.test_capture_event_contract"
        selected = run_suite.select_tests(
            ["tools/prompts/fragments/stage-context/context-packet-04.md"],
            {consumer: "", "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_scenario_map_inputs_keep_the_target_discovery_guard(self):
        consumer = "tests.test_run_suite"
        for path in (
            "tools/autocode_report_identity.py",
            "tools/autocode_planning_advice.py",
            "tools/autocode_stuck_job.py",
            "tools/autocode_regression.py",
            "tools/autocode_verify.py",
            "scenarios/test_adversarial_evidence.py",
            "scenarios/test_adversarial_planning.py",
            "scenarios/test_harness.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))
        self.assertNotIn(
            consumer,
            run_suite.select_tests(
                ["scenarios/test_unrelated.py"],
                {consumer: "", "tests.test_unrelated": ""},
            ),
        )

    def test_scripted_retry_fixtures_keep_their_slow_public_consumers(self):
        mappings = {
            "tools/blackbox_build_provider.py": {
                "tests.test_failure_routing_cli",
                "tests.test_builder_policy",
                "tests.test_build_recovery_blackbox",
                "tests.test_build_blackbox",
                "tests.test_build_graph_cli",
            },
            "tools/fake_command_tool.py": {"tests.test_command_flow", "tests.test_command_source_schema"},
        }
        for path, consumers in mappings.items():
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {module: "" for module in consumers})
                kept, _ = run_suite.drop_slow(selected, {module: "slow" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_native_identity_changes_keep_the_public_repair_consumer(self):
        public = "tests.test_native_event_identity_cli"
        metadata = "tests.test_validation_metadata"
        for path in (
            "tools/autocode_event_matching.py",
            "tools/providers/opencode_events.py",
            "tools/autocode_support.py",
            "tests/test_report_repair.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {public: "", metadata: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {public: "slow"})
                self.assertEqual({public} if path.startswith("tests/") else {public, metadata}, set(kept))

    def test_batch_scope_prompt_keeps_the_handoff_and_public_join_consumers(self):
        consumers = {"tests.test_milestone_checkpoints", "tests.test_build_graph_cli"}
        selected = run_suite.select_tests(
            ["tools/prompts/fragments/stage-context/context-packet-07.md"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "slow" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_graph_execution_changes_keep_the_slow_joined_graph_cli_consumer(self):
        consumer = "tests.test_build_graph_cli"
        for path in (
            "tools/autocode_dispatch.py",
            "tools/autocode_builder_worker.py",
            "tools/autocode_milestones.py",
            "tests/test_build_blackbox.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_launch_identity_keeps_the_public_http_and_evidence_consumers(self):
        consumers = {"tests.test_direct_connections_cli", "tests.test_route_execution_evidence"}
        for path in (
            "tools/autocode_route_evidence.py",
            "tools/autocode_provider_launch.py",
            "tools/autocode_usage.py",
            "tools/providers/direct.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {module: "" for module in consumers})
                kept, _ = run_suite.drop_slow(selected, {module: "slow" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_qualification_evidence_keeps_the_public_selection_consumer(self):
        consumers = {"tests.test_model_catalogue", "tests.test_route_evidence"}
        for path in ("tools/autocode_route_evidence.py", "tools/autocode_route_selector.py", "tools/qualify_routes.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {module: "" for module in consumers})
                kept, _ = run_suite.drop_slow(selected, {module: "slow" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_claim_reference_changes_keep_the_public_consumer(self):
        consumer = "tests.test_verification_claim_cli"
        for path in (
            "tools/autocode_handoff_dedup.py",
            "tools/autocode_context.py",
            "tools/autocode_stage_context.py",
            "tests/stage_repair_provider.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_validation_evidence_admission_keeps_its_public_repair_regression(self):
        consumer = "tests.test_validation_evidence_cli"
        for path in (
            "tools/autocode_check_refs.py",
            "tools/autocode_report_repair_queue.py",
            "tools/autocode_completion.py",
            "tools/autopilot.py",
            "tools/autocode_resolver.py",
            "tools/prompts/validator.md",
            "tools/prompts/completion-review.md",
            "tests/stage_repair_provider.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_planning_metadata_keeps_the_public_acceptance_consumer(self):
        consumer = "tests.test_acceptance_tests"
        selected = run_suite.select_tests(["tools/autocode_planning_metadata.py"], {consumer: ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_copied_recovery_providers_keep_their_public_consumers(self):
        for path, consumers in (
            ("tools/fake_codex.py", {"tests.test_subprocess"}),
            (
                "tests/failure_routing_provider.py",
                {"tests.test_failure_routing_cli", "tests.test_classification_recovery"},
            ),
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {module: "" for module in consumers})
                kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_regression_detection_keeps_the_workflow_provenance_consumer(self):
        consumer = "tests.test_bugfix_workflow"
        for path in ("tools/autocode_regression.py", "tools/autocode_verify.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_task_worktree_cleanup_keeps_the_json_refusal_consumer(self):
        consumer = "tests.test_json_output"
        for path in (
            "tools/autocode_native_invocation.py",
            "tools/autocode_run_setup.py",
            "tools/autocode_workspaces.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_launch_provenance_keeps_the_denied_admission_consumer(self):
        consumer = "tests.test_dashboard_integration"
        for path in (
            "tools/autocode_route_evidence.py",
            "tools/autocode_provider_launch.py",
            "tools/autocode_usage.py",
            "tools/providers/direct.py",
        ):
            selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
            kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
            self.assertEqual([consumer], list(kept))

    def test_review_handoffs_keep_the_public_followup_and_state_contract_consumers(self):
        consumers = {"tests.test_run_state", "tests.test_follow_up_acceptance_cli"}
        for path in (
            "tools/autocode_review_source.py",
            "tools/autocode_stage_context.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {module: "" for module in consumers})
                kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
                self.assertEqual(consumers, set(kept))

    def test_builder_source_guidance_keeps_its_rendered_behavior_consumer(self):
        consumer = "tests.test_review_source"
        selected = run_suite.select_tests(
            ["tools/prompts/fragments/stage-context/builder-source.md"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))

    def test_planning_provenance_helpers_keep_the_importless_run_state_scan(self):
        consumer = "tests.test_run_state"
        for path in ("tools/autocode_planning_review_usage.py", "tools/autocode_assumption_provenance.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                self.assertIn(consumer, selected)

    def test_proof_reference_prompt_keeps_planning_repair_and_public_follow_up_consumers(self):
        consumers = {
            "tests.test_planning_proof_reference",
            "tests.test_report_repair_context",
            "tests.test_requirements_job_cli",
        }
        selected = run_suite.select_tests(
            ["tools/prompts/fragments/autoplanner/proof-reference-rule.md"],
            {module: "" for module in consumers},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_attention_dynamic_cli_keeps_public_flow_and_real_terminal_consumers(self):
        consumers = {"tests.test_attention_flow", "tests.test_chat_attention", "tests.test_chat_attention_screen"}
        for path in (
            "tools/autocode_attention_cli.py",
            "tools/autocode_chat_attention.py",
            "tools/autocode_runs_command.py",
        ):
            selected = run_suite.select_tests([path], {module: "" for module in consumers})
            kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
            self.assertEqual(consumers, set(kept))

    def test_lifecycle_metadata_keeps_schema_and_read_only_worktree_consumers(self):
        consumers = {"tests.test_json_contract", "tests.test_worktrees"}
        for path in ("tools/autocode_run_view.py", "tools/autocode_status_command.py", "tools/autocode_worker_view.py"):
            selected = run_suite.select_tests([path], {module: "" for module in consumers})
            kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
            self.assertEqual(consumers, set(kept))
        self.assertIn("tests.test_json_contract", dependencies.dependencies("docs/schemas/status-view.schema.json"))

    def test_kilo_profile_keeps_its_native_effort_consumer(self):
        consumer = "tests.test_kilocode_effort"
        selected = run_suite.select_tests(["scenarios/harness/profiles.py"], {consumer: "", "tests.test_unrelated": ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
        self.assertEqual([consumer], list(kept))

    def test_clean_review_fixture_keeps_its_oracle_and_public_cli_consumers(self):
        consumers = {"tests.test_review_clean_fixture"}
        for path in (
            "scenarios/catalog/review-clean-pr/oracle.py",
            "scenarios/catalog/review-clean-pr/seed/pr-191.patch",
        ):
            selected = run_suite.select_tests([path], {module: "" for module in consumers})
            kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
            self.assertEqual(consumers, set(kept))

    def test_chat_projections_keep_their_public_terminal_and_view_consumers(self):
        consumers = {
            "tests.test_chat_cost",
            "tests.test_chat_verification",
            "tests.test_chat_panel",
            "tests.test_chat_tui",
            "tests.test_chat_client",
            "tests.test_chat_polling_cli",
            "tests.test_chat_inventory_cli",
        }
        for path in (
            "tools/autocode_chat_cost.py",
            "tools/autocode_chat_verification.py",
            "tools/autocode_chat_panel.py",
            "tools/autocode_chat_tui.py",
        ):
            selected = run_suite.select_tests([path], {module: "" for module in consumers})
            kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
            self.assertEqual(consumers, set(kept))

    def test_python_entrypoints_keep_the_real_toolchain_consumer_even_when_slow(self):
        consumer = "tests.test_toolchain"
        for path in ("tools/autocode_python_entrypoints.py", "tools/autocode_toolchain.py"):
            selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
            kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
            self.assertEqual([consumer], list(kept))

    def test_shared_test_binding_resources_keep_the_acceptance_consumer_even_when_slow(self):
        consumer = "tests.test_acceptance_tests"
        for path in (
            "tools/autocode_acceptance_tests.py",
            "tools/autocode_acceptance_tests_job.py",
            "tools/autocode_test_cases.py",
            "tools/prompts/acceptance-tests.md",
            "tools/prompts/fragments/test-cases/diagnosis-builder-note.md",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_python_collection_keeps_the_public_acceptance_consumer_even_when_slow(self):
        consumer = "tests.test_acceptance_tests"
        for path in ("tools/autocode_python_tests.py", "tools/autocode_verify.py"):
            selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
            kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
            self.assertEqual([consumer], list(kept))

    def test_resolver_fixture_keeps_its_cli_consumer_even_when_slow(self):
        consumer = "tests.test_resolver_recommendation_cli"
        selected = run_suite.select_tests(
            ["tests/resolver_recommendation_provider.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
        self.assertEqual([consumer], list(kept))

    def test_cost_aliases_and_attribution_keep_the_public_cap_consumer(self):
        consumer = "tests.test_cost_cap"
        for path in (
            "tools/autocode_prices.json",
            "tools/autocode_cost.py",
            "tools/autocode_cost_breakdown.py",
            "tools/autocode_usage.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_recovery_advice_keeps_the_public_boundary_pause_regression(self):
        consumer = "tests.test_investigator_pause_cli"
        for path in ("tools/autocode_stuck_job.py", "tools/autocode_planning_advice.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_checkpoint_projection_keeps_its_public_status_consumers(self):
        consumers = {"tests.test_liveness", "tests.test_usage"}
        selected = run_suite.select_tests(
            ["tools/autocode_code_checkpoints.py"],
            {**{module: "" for module in consumers}, "tests.test_unrelated": ""},
        )
        kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in consumers})
        self.assertEqual(consumers, set(kept))

    def test_planning_prompt_policies_keep_the_dispatch_and_domain_consumers(self):
        for name, domain_consumers in (
            ("obligation", {"tests.test_autoplanner_step3"}),
            ("obligation-planner", {"tests.test_autoplanner_step3"}),
            ("obligation-review", {"tests.test_autoplanner_step3"}),
            ("progressive", {"tests.test_progressive_plan_flow", "tests.test_progressive_rules"}),
            ("progressive-proposal", {"tests.test_progressive_plan_flow", "tests.test_progressive_rules"}),
            ("progressive-review", {"tests.test_progressive_plan_flow", "tests.test_progressive_rules"}),
        ):
            with self.subTest(name=name):
                path = f"tools/prompts/fragments/autoplanner/{name}-policy.md"
                expected = {"tests.test_planning", "tests.test_reviewer_effort_cli", *domain_consumers}
                selected = run_suite.select_tests([path], {module: "" for module in expected})
                kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in expected})
                self.assertEqual(expected, set(kept))

    def test_brief_review_ownership_keeps_its_public_cli_consumer_even_when_slow(self):
        consumer = "tests.test_brief_cli"
        for path in (
            "tools/autocode_brief_acceptance.py",
            "tools/autocode_brief_obligations.py",
            "tools/autocode_plan_retention.py",
            "tools/autocode_planning_cycle.py",
            "tools/autocode_follow_up.py",
            "tools/units/autoplanner.py",
            "scenarios/harness/fake_codex.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_reviewer_effort_producers_keep_the_public_dispatch_consumer(self):
        for path in ("tools/units/autoplanner.py", "tools/autocode_configure.py", "tools/autocode_role_route.py"):
            with self.subTest(path=path):
                consumer = "tests.test_reviewer_effort_cli"
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_planning_and_replay_keep_the_saved_run_cli_consumer_even_when_slow(self):
        consumer = "tests.test_saved_run_replay_cli"
        for path in (
            "tools/units/autoplanner.py",
            "tools/autocode_replay_recording.py",
            "tools/autocode_replay_transport.py",
            "tools/autocode_replay_view.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_question_and_replay_producers_select_gate_and_replay_consumers_even_when_slow(self):
        consumers = {
            "tests.test_gate_chat_cli",
            "tests.test_replay_recording",
            "tests.test_saved_run_replay_cli",
        }
        for path in (
            "tools/autocode_run_view.py",
            "tools/autocode_answer_options.py",
            "tools/autocode_replay_view.py",
            "tools/autocode_replay_recording.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests(
                    [path], {**{name: "" for name in consumers}, "tests.test_unrelated": ""}
                )
                kept, _ = run_suite.drop_slow(selected, {name: "30s" for name in consumers})
                self.assertEqual(consumers, set(kept))

    def test_kilo_launch_and_native_hook_keep_the_progress_consumer_even_when_slow(self):
        consumer = "tests.test_kilo_progress"
        for path in ("tools/providers/kilocode.py", "tools/providers/opencode_activity.mjs"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_kilo_defaults_keep_the_planning_consumer_even_when_slow(self):
        consumer = "tests.test_planning"
        selected = run_suite.select_tests(
            ["tools/providers/configs/kilocode.toml"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, _ = run_suite.drop_slow(selected, {consumer: "151s"})
        self.assertEqual([consumer], list(kept))

    def test_report_repair_context_keeps_its_public_cli_consumer_even_when_slow(self):
        consumers = ("tests.test_discovery_report_edits_cli", "tests.test_stage_repair_cli")
        for path in (
            "tools/autocode_report_repair_context.py",
            "tools/autocode_plan_retention.py",
            "tools/autocode_report_edits.py",
            "tests/stage_repair_provider.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {**dict.fromkeys(consumers, ""), "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, dict.fromkeys(consumers, "30s"))
                self.assertCountEqual(consumers, kept)

    def test_typed_planning_allowance_keeps_its_public_consumer_even_when_slow(self):
        consumer = "tests.test_planning_allowance_cli"
        for path in (
            "tools/autocode_command_inputs.py",
            "tools/autocode_recovery_view.py",
            "tools/autocode_recovery_accounting.py",
            "tools/autocode_recovery_grants.py",
            "tools/autocode_run_view.py",
            "tools/autocode_args.py",
            "tools/autocode_control_tokens.py",
            "tools/autocode_pause_command.py",
            "scenarios/harness/conformance.py",
        ):
            selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
            kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
            self.assertEqual([consumer], list(kept))

    def test_checkpoint_reconciliation_keeps_its_public_cli_consumer(self):
        consumer = "tests.test_checkpoint_reconciliation"
        for path in (
            "tools/autocode_checkpoint_reconciliation.py",
            "tools/autocode_action_recovery.py",
            "tools/autocode_native_invocation.py",
            "tools/autocode_run_setup.py",
            "tools/autocode_run_view.py",
            "tools/autocode_args.py",
            "tools/autocode_control_tokens.py",
        ):
            selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
            kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
            self.assertEqual([consumer], list(kept))

    def test_activity_policy_keeps_its_public_wrapper_idle_consumer_even_when_slow(self):
        consumer = "tests.test_kilo_wrapper_idle_cli"
        for path in ("tools/autocode_activity.py", "tools/autocode_process.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_checkpoint_normalization_keeps_its_public_pause_regression_even_when_slow(self):
        consumer = "tests.test_paused_approval_cli"
        selected = run_suite.select_tests(["tools/autocode_run_records.py"], {consumer: "", "tests.test_unrelated": ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
        self.assertIn(consumer, kept)
        self.assertNotIn("tests.test_unrelated", kept)
        self.assertLessEqual(
            {*dependencies.CORE_CONSUMERS, *dependencies.PUBLIC_FLOW_CONSUMERS},
            dependencies.dependencies("tools/autocode_run_records.py"),
        )

    def test_truncated_repair_timeout_keeps_its_public_cli_consumer_even_when_slow(self):
        consumer = "tests.test_truncated_review_recovery"
        for path in (
            "tools/autocode_stage_recovery.py",
            "tools/autocode_report_source.py",
            "tools/autocode_action_authority.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_auth_preflight_keeps_its_credential_cli_consumer_even_when_slow(self):
        consumer = "tests.test_provider_credentials"
        for path in ("tools/autocode_model_preflight.py", "tools/autocode_provider_auth.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))
        self.assertLessEqual(
            set(dependencies.REFUSAL_CONSUMERS),
            dependencies.dependencies("tools/autocode_model_preflight.py"),
        )

    def test_selected_tool_admission_keeps_both_fresh_entrypoint_flows_even_when_slow(self):
        consumer = "tests.test_tool_admission_cli"
        for path in (
            "tools/autocode_tool_admission.py",
            "tools/autocode_model_preflight.py",
            "tools/autocode_provider_launch.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
                self.assertEqual([consumer], list(kept))

    def test_preflight_relocation_keeps_its_public_consumer_even_when_slow(self):
        consumer = "tests.test_preflight_relocation_cli"
        for path in (
            "tools/autocode_access_identity.py",
            "tools/autocode_access_evidence.py",
            "tools/autocode_model_preflight.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "30s"})
                self.assertEqual([consumer], list(kept))

    def test_chat_projection_keeps_its_public_cli_consumer(self):
        for path in ("tools/autocode_chat_view.py", "tools/autocode_run_view.py"):
            self.assertIn("tests.test_chat_cli", dependencies.dependencies(path))

    def test_plan_chat_and_its_prompt_select_the_public_regression(self):
        for path in ("tools/autocode_plan_chat.py", "tools/prompts/plan-chat.md"):
            self.assertIn("tests.test_plan_chat_cli", dependencies.dependencies(path))

    def select(self, path):
        consumers = {
            *dependencies.PROMPT_CONSUMERS,
            *dependencies.SCHEMA_CONSUMERS,
            *dependencies.CORE_CONSUMERS,
            *dependencies.REFUSAL_CONSUMERS,
            "tests.test_architecture",
            "tests.test_milestone_policy",
            "tests.test_launch_state_cli",
            "tests.test_completion_status",
            "tests.test_subprocess",
            "tests.test_report_delivery_cli",
            "tests.test_unrelated",
        }
        return run_suite.select_tests([path], {module: "" for module in consumers})

    def test_milestone_fragment_selects_rendering_identity_schema_and_policy(self):
        selected = self.select("tools/prompts/fragments/milestones/policy.md")
        self.assertEqual(
            {*dependencies.PROMPT_CONSUMERS, "tests.test_architecture", "tests.test_milestone_policy"}, set(selected)
        )
        self.assertNotIn("tests.test_launch_state_cli", selected)

    def test_schema_is_loaded_dynamically_by_report_and_rendering_consumers(self):
        selected = self.select("tools/autocode-schemas/v2/sol-report.schema.json")
        self.assertEqual({*dependencies.SCHEMA_CONSUMERS, "tests.test_architecture"}, set(selected))

    def test_core_cli_dependency_survives_the_slow_list_without_selecting_everything(self):
        selected = self.select("tools/autocode.py")
        self.assertIn("tests.test_launch_state_cli", selected)
        self.assertNotIn("tests.test_unrelated", selected)
        kept, skipped = run_suite.drop_slow(selected, {"tests.test_launch_state_cli": "34s"})
        self.assertIn("tests.test_launch_state_cli", kept)
        self.assertEqual([], skipped)

    def test_orchestration_and_completion_have_actual_public_fake_flow_consumers(self):
        for path in (
            "tools/autocode_build_loop.py",
            "tools/autocode_run_setup.py",
            "tools/autocode_run_actions.py",
            "tools/autocode_completion.py",
            "tools/autocode_milestones.py",
            "tools/units/autoreview.py",
        ):
            with self.subTest(path=path):
                selected = self.select(path)
                self.assertIn("tests.test_completion_status", selected)
                if "completion" not in path and "autoreview" not in path:
                    self.assertIn("tests.test_subprocess", selected)
                kept, _ = run_suite.drop_slow(selected, {module: "30s" for module in selected})
                self.assertIn("tests.test_completion_status", kept)

    def test_parallel_batch_attribution_selects_its_orchestrated_cli_consumer_even_when_slow(self):
        for path in (
            "tools/autocode_dispatch.py",
            "tools/autocode_code_checkpoints.py",
            "tools/autocode_criterion_changes.py",
        ):
            with self.subTest(path=path):
                self.assertIn("tests.test_parallel_criterion_changes", dependencies.dependencies(path))
                selected = run_suite.select_tests(
                    [path], {"tests.test_parallel_criterion_changes": "", "tests.test_unrelated": ""}
                )
                kept, _ = run_suite.drop_slow(selected, {"tests.test_parallel_criterion_changes": "26s"})
                self.assertEqual(["tests.test_parallel_criterion_changes"], list(kept))

    def test_package_launch_wiring_selects_the_package_cli_consumer(self):
        # --package is checked at launch in autocode_run_setup.resolve, a change outside the package stops
        # the run at completion (autocode_package_writes, run by the regression proof before each review
        # dispatch from the build loop, which also takes a busy checkout's launch record), and
        # --accept-completion refuses it in its action step against the run's base (autocode_run_base); only
        # the slow CLI module drives them all (#711).
        for path in (
            "tools/autocode_package_scope.py",
            "tools/autocode_package_writes.py",
            "tools/autocode_run_setup.py",
            "tools/autocode_action_decisions.py",
            "tools/autocode_run_base.py",
            "tools/autocode_build_loop.py",
            "tools/autocode_regression.py",
        ):
            with self.subTest(path=path):
                self.assertIn("tests.test_package_scope_cli", dependencies.dependencies(path))
        self.assertNotIn(
            "tests.test_package_scope_cli", dependencies.dependencies("tools/autocode_regression_selection.py")
        )
        self.assertIn(
            "tests.test_package_writes", dependencies.dependencies("tools/prompts/fragments/package-scope/builder.md")
        )

    def test_unknown_runtime_and_repository_data_select_actual_fake_flows(self):
        for path in ("tools/new_runtime_rule.json", "new_runtime_rule.json", "tools/new_runtime_rule.py"):
            with self.subTest(path=path):
                selected = self.select(path)
                self.assertTrue(set(dependencies.PUBLIC_FLOW_CONSUMERS) <= selected.keys())
                self.assertNotIn("tests.test_unrelated", selected)
        self.assertEqual({"tests.test_architecture"}, set(self.select("docs/new_runtime_rule.md")))

    def test_provider_process_and_session_changes_cannot_skip_strict_refusal_consumers(self):
        for path in (
            "tools/autocode_session_boundary.py",
            "tools/autocode_process.py",
            "tools/providers/command.py",
            "tools/autocode_task_preflight.py",
        ):
            with self.subTest(path=path):
                selected = self.select(path)
                self.assertTrue(set(dependencies.REFUSAL_CONSUMERS) <= selected.keys())
                self.assertNotIn("tests.test_unrelated", selected)

    def test_component_fixture_selects_both_end_to_end_consumers_even_when_slow(self):
        consumers = {"tests.test_multicomponent", "tests.test_local_compose_scenario"}
        selected = run_suite.select_tests(
            ["tools/fixtures/multicomponent_fake.py"], {module: "" for module in consumers}
        )
        kept, skipped = run_suite.drop_slow(selected, {module: "120s" for module in consumers})
        self.assertTrue(consumers <= kept.keys())
        self.assertEqual([], skipped)

    def test_removed_prompt_resource_still_selects_its_dynamic_consumers(self):
        selected = self.select("tools/prompts/fragments/milestones/deleted-policy.md")
        self.assertIn("tests.test_milestone_policy", selected)
        self.assertTrue(set(dependencies.PROMPT_CONSUMERS) <= selected.keys())

    def test_native_javascript_resources_select_their_real_consumers_even_when_slow(self):
        for path, expected in (
            ("tools/autocode_capture_bootstrap.cjs", {"tests.test_native_capture_ipc", "tests.test_native_capture"}),
            ("tools/autocode_native_capture_linux.cjs", {"tests.test_native_capture_ipc", "tests.test_native_capture"}),
            ("tools/autocode_kilo_image_delivery.mjs", {"tests.test_kilo_image_delivery", "tests.test_native_image"}),
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in (*expected, "tests.test_unrelated")})
                self.assertTrue(expected <= selected.keys())
                kept, _ = run_suite.drop_slow(selected, {name: "30s" for name in expected})
                self.assertTrue(expected <= set(kept))
                self.assertNotIn("tests.test_unrelated", kept)

    def test_native_protection_changes_keep_same_owner_repair_even_when_slow(self):
        consumer = "tests.test_native_rework_transport"
        selected = run_suite.select_tests(
            ["tools/autocode_visual_protection.py"], {consumer: "", "tests.test_unrelated": ""}
        )
        kept, skipped = run_suite.drop_slow(selected, {consumer: "60 seconds"})
        self.assertIn(consumer, kept)
        self.assertNotIn(consumer, skipped)
        self.assertNotIn("tests.test_unrelated", kept)

    def test_explicit_registry_never_silently_refers_to_missing_test_modules(self):
        declared = {
            *dependencies.PROMPT_CONSUMERS,
            *dependencies.SCHEMA_CONSUMERS,
            *dependencies.CORE_CONSUMERS,
            *dependencies.REFUSAL_CONSUMERS,
            *dependencies.SUITE_CONSUMERS,
            *(module for _, modules in dependencies.RESOURCE_CONSUMERS for module in modules),
            *(module for _, modules in dependencies.CLI_CONSUMERS for module in modules),
        }
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(
            [],
            sorted(module for module in declared if not root.joinpath(*module.split(".")).with_suffix(".py").is_file()),
        )

    def test_job_retry_invocation_keeps_public_job_failure_consumers(self):
        consumers = {
            "tests.test_job_failure_recovery",
            "tests.test_output_length_route_cli",
            "tests.test_job_stage_limit",
            "tests.test_job_route",
            "tests.test_run_finder",
        }
        for path in ("tools/autocode_taskrun.py", "tools/autocode_job_args.py"):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {name: "" for name in (*consumers, "tests.test_unrelated")})
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in consumers})
                self.assertEqual(consumers, set(kept))
                self.assertNotIn("tests.test_unrelated", kept)

    def test_internal_question_wiring_selects_its_public_cli_regression(self):
        consumer = "tests.test_technical_questions_cli"
        for path in (
            "tools/autocode_technical_questions.py",
            "tools/autocode_goal_lifecycle.py",
            "tools/autocode_contract_revision.py",
            "tools/autocode_requirements_handoff.py",
            "tools/autopilot.py",
        ):
            with self.subTest(path=path):
                selected = run_suite.select_tests([path], {consumer: "", "tests.test_unrelated": ""})
                kept, _ = run_suite.drop_slow(selected, {consumer: "11 seconds"})
                self.assertIn(consumer, kept)
                self.assertNotIn("tests.test_unrelated", kept)

    def test_workflow_jobs_and_stall_interception_keep_access_and_pause_consumers(self):
        for path in (
            "tools/autocode_design_check_job.py",
            "tools/autocode_stuck_job.py",
            "tools/autocode_resolve_repair_job.py",
            "tools/autocode_design_intake.py",
            "tools/autocode_acceptance_tests_job.py",
        ):
            with self.subTest(job_path=path):
                selected = run_suite.select_tests([path], {"tests.test_stage_access": "", "tests.test_unrelated": ""})
                self.assertIn("tests.test_stage_access", selected)
                self.assertNotIn("tests.test_unrelated", selected)
        pause_consumers = ("tests.test_failure_retry", "tests.test_milestone_checkpoints")
        for path in ("tools/autocode_resolve_repair_job.py", "tools/autocode_stuck_job.py"):
            with self.subTest(stall_path=path):
                selected = run_suite.select_tests(
                    [path], {**{name: "" for name in pause_consumers}, "tests.test_unrelated": ""}
                )
                kept, _ = run_suite.drop_slow(selected, {name: "slow" for name in pause_consumers})
                self.assertEqual(set(pause_consumers), set(kept))
                self.assertNotIn("tests.test_unrelated", kept)


class PromptExitSelectionTests(unittest.TestCase):
    def test_tui_changes_keep_the_real_prompt_exit_regression(self):
        consumer = "tests.test_chat_prompt_exit_cli"
        selected = run_suite.select_tests(["tools/autocode_chat_tui.py"], {consumer: "", "tests.test_unrelated": ""})
        kept, _ = run_suite.drop_slow(selected, {consumer: "slow"})
        self.assertEqual([consumer], list(kept))
