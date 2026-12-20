"""Golden renderings: every stage and conditional prompt family.

The fixed packets avoid filesystem/provider variability. Only the installation
path of autocode.py is normalized; all instruction and handoff bytes are hashed.
The initial hashes were captured before moving the strings; intentional prompt
changes refresh only their affected entries after the rendered differences are checked.
"""

import copy
import hashlib
import json
import sys
import unittest
from contextlib import ExitStack, suppress
from pathlib import Path
from unittest.mock import patch

import autocode as cli
import autocode_artifacts as artifacts
import autocode_catalog_context as catalog_context
import autocode_cmd_only_report as command_only
import autocode_component_runtime as component_runtime
import autocode_design_check_job as design_check
import autocode_design_intake as design_intake
import autocode_failures as failures
import autocode_figma as figma
import autocode_format_correction as correction
import autocode_goals as goals
import autocode_milestone_replan as replan
import autocode_milestones as milestones
import autocode_output_policy as output_policy
import autocode_progressive_state as progressive
import autocode_protected_oracles as protected_oracles
import autocode_provider_launch as provider_launch
import autocode_report_repair_context as repair
import autocode_report_source as report_source
import autocode_stage_access as access
import autocode_stage_context as stage_context
import autocode_stuck_job as stuck
import autocode_stuck_repair_context as stuck_repair
import autocode_support as support
import autocode_workflow as workflow
from providers import codex_sandbox, command, opencode
from units import autoplanner as planner
from units import autoresolver, autoreview, common

FIXTURES = Path(__file__).with_name("prompt_rendering_fixtures.json")
WORKSPACE = "/prompt-fixture/workspace"
STATE_PATH = Path("/prompt-fixture/run/state.json")
SNAPSHOT = {"head": "fixed-head", "revision": "fixed-revision", "files": {}}
TRANSITION_TASK = (
    "Fix tier selection across the transition: below 10 items use basic; above 10 use bulk. "
    "Keep the public JSON format."
)
TRANSITION_SOURCE = {"id": "feedback-1", "text": "Keep the basic and bulk names unchanged."}


def fixed_state():
    return {
        "version": 3,
        "task_id": "task-fixture",
        "task": "Build a greeting CLI. It must preserve TestGreeting and print Hello.",
        "workspace": WORKSPACE,
        "status": "RUNNING",
        "stages": [],
        "answers": {"Q1": "Hello"},
        "user_events": [],
        "acceptance_criteria": [],
        "current_task": {"id": "task-1", "kind": "implement", "affected_paths": ["greeting.py"]},
        "settings": {
            "joint_planning": True,
            "context_soft_tokens": 10000,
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
        "stuck_investigation": {
            "stage": "builder",
            "status": "PAUSED_TEST",
            "reason": "a fixed failure",
            "identity": "incident-1",
        },
        "design_intake": {"references": ["https://figma.com/design/fixed-key/fixture"]},
        "resolution_request": {"source_revision": "fixed-revision", "reason": "a fixed failure"},
        "diagnosis_request": {"repeated_count": 2, "reason": "a fixed failure"},
    }


def fixed_host(stack):
    """Hold host-dependent inputs fixed so only instruction bytes vary."""
    stack.enter_context(patch.object(sys, "executable", "/prompt-fixture/python"))
    # The shared source catalog is host state, not instruction text: a catalog
    # configured on this machine must not change the reviewed prompt bytes.
    stack.enter_context(patch.object(catalog_context, "context", return_value=None))
    stack.enter_context(patch.object(stage_context.source_scope, "snapshot", return_value=SNAPSHOT))
    stack.enter_context(patch.object(planner, "workspace_inventory", return_value={"files": ["greeting.py"]}))
    stack.enter_context(patch.object(planner.artifacts, "verify_predecessor", return_value=None))
    stack.enter_context(patch.object(goals, "execution_guard"))
    stack.enter_context(patch.object(autoresolver, "guard"))
    stack.enter_context(patch.object(autoresolver, "diagnosis_guard"))


def repair_prompt(stage):
    """The full report-repair prompt for ``stage``, saved with that stage's own report schema."""

    class Captured(Exception):
        pass

    prompts = []

    def capture(**kwargs):
        prompts.append(kwargs["prompt"])
        raise Captured

    state = fixed_state()
    state["next_stage"] = stage
    schema = planner.schema_for(state, stage) if stage in planner.STAGES else {}
    original = {
        "role": "task_planner",
        "stage": stage,
        "schema": "/prompt-fixture/schema.json",
        "source_revision": "fixed-revision",
        "events": "/prompt-fixture/events.jsonl",
    }
    state["pending_report_repair"] = {
        "original": original,
        "attempts": 0,
        "pins": {},
        "contract_hash": None,
        "error": "$: missing summary",
    }
    source = {
        "path": "/prompt-fixture/report.json",
        "sha256": "fixed-report",
        "content": {"summary": "fixed draft"},
    }
    with ExitStack() as stack:
        fixed_host(stack)
        stack.enter_context(patch.object(cli.report_repair_queue, "repair_limit", return_value=5))
        stack.enter_context(patch.object(cli, "stale_report_repair", return_value=False))
        stack.enter_context(patch.object(cli.resolver_runtime, "boundary"))
        stack.enter_context(patch.object(cli.format_correction, "execute", return_value=False))
        stack.enter_context(patch.object(cli, "repair_report_source", return_value=source))
        stack.enter_context(patch.object(cli.support, "read", return_value=schema))
        stack.enter_context(patch.object(cli.support, "events", return_value=[]))
        stack.enter_context(patch.object(cli, "write_json"))
        stack.enter_context(patch.object(cli, "run_role", side_effect=capture))
        with suppress(Captured):
            cli.execute_report_repair(state, STATE_PATH.parent, Path(WORKSPACE))
    (prompt,) = prompts
    return prompt


def rendered_cases():
    cases = {}
    schema_dir = Path(support.__file__).parent / "autocode-schemas"

    def add(name, result):
        text = result[0] if isinstance(result, tuple) else result
        # This path is installation-dependent data, not instruction text.
        text = text.replace(str(Path(stage_context.__file__).with_name("autocode.py")), "/prompt-fixture/autocode.py")
        text = text.replace(
            str(Path(design_intake.__file__).with_name("figma_inventory_page.js")),
            "/prompt-fixture/figma_inventory_page.js",
        )
        cases[name] = text

    with ExitStack() as stack:
        fixed_host(stack)
        for stage in support.STABLE:
            for version in (2, 3):
                state = fixed_state()
                state["version"] = version
                add(f"execution/{stage}/v{version}", stage_context.context_packet(state, stage, STATE_PATH))
        add("execution/draft_plan/v3", stage_context.context_packet(fixed_state(), "draft_plan", STATE_PATH))
        for stage in planner.PROMPTS:
            for variant in ("ordinary", "figma", "investigation", "design", "adaptive"):
                state = fixed_state()
                if variant == "figma":
                    state["settings"]["figma_file"] = "https://figma.com/design/fixed-key/fixture"
                elif variant == "investigation":
                    state["investigation_request"] = {"stage": stage, "question": "Q1"}
                elif variant == "design":
                    state["design_constraint"] = {"constraints": ["Preserve the greeting interface"]}
                elif variant == "adaptive":
                    state["settings"]["adaptive_planning"] = True
                add(f"planning/{stage}/{variant}", planner.context(state, stage, STATE_PATH))
        for conversational in (False, True):
            state = fixed_state()
            state["task"] = TRANSITION_TASK
            state["answers"] = {}
            state["user_events"] = [TRANSITION_SOURCE]
            state["settings"]["spec_first"] = conversational
            for role in state["settings"]["roles"].values():
                role["engine"] = "opencode"
            request = planner.prepare(state, "requirements_gather", STATE_PATH, schema_dir)
            add(
                f"requirements-final/{'conversational' if conversational else 'batch'}",
                opencode.prompt_for_schema(request.prompt, request.schema, STATE_PATH.with_name("events.jsonl")),
            )
        for job in (design_check, design_intake):
            for engine in ("codex", "opencode"):
                add(
                    f"job/{job.__name__}/{engine}", job.prompt(fixed_state(), {"files": ["greeting.py"]}, engine=engine)
                )
        for stage in ("builder", "tester", "review_completion", "review_checkpoint"):
            add(f"unit/{stage}", common.execution_request(fixed_state(), stage, STATE_PATH, schema_dir).prompt)
        for stage in ("tester", "review_completion", "review_checkpoint"):
            add(f"review/{stage}", autoreview.prepare(fixed_state(), stage, STATE_PATH, schema_dir).prompt)
        for stage in ("resolve", "diagnose"):
            add(f"resolver/{stage}", autoresolver.prepare(fixed_state(), stage, STATE_PATH, schema_dir).prompt)
        schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
        prompt = "Instruction\nCURRENT HANDOFF DATA\n" + json.dumps({"workspace": WORKSPACE})
        add(
            "provider/opencode-output-contract",
            opencode.prompt_for_schema(prompt, schema, Path("/prompt-fixture/run/events.jsonl")),
        )
        for adapter in (None, codex_sandbox.ADAPTER):
            config = {"name": "fixture", "roles": {}, "output": "report_file", "sandbox_adapter": adapter}
            provider = command.CommandProvider(config, Path("/prompt-fixture/provider.toml"))
            add(
                f"provider/command-output-contract/{adapter}",
                provider.prompt_for_schema(prompt, schema, Path("/prompt-fixture/run/events.jsonl")),
            )
        add(
            "context/component-runtime",
            json.dumps(
                component_runtime.architecture_contract("Deliver components.json with runtime and smoke.json"),
                sort_keys=True,
            ),
        )
        add("context/output-policy", json.dumps(output_policy.context({}), sort_keys=True))
        record = {
            "files": {"tests/test_greeting.py": "fixed-hash"},
            "binding_hash": "fixed-binding",
            "root": WORKSPACE,
            "inventory_path": "/prompt-fixture/inventory.json",
            "command": "python3 -m unittest",
        }
        with patch.object(protected_oracles, "verify_binding"):
            add(
                "context/protected-tests",
                json.dumps(protected_oracles.context({"protected_tests": record}, ["tests/"]), sort_keys=True),
            )
        # A package run's Builder is told its write scope (#711).
        state = fixed_state()
        state["settings"]["package"] = "packages/greeting"
        add("package/terra", stage_context.context_packet(state, "builder", STATE_PATH))
        add("repair/command-only-correction", correction.prompt(command_only.ERROR))
        add("repair/command-only-source", report_source.repair_report_instruction({"error": command_only.ERROR}))
        add("stuck/ordinary", stuck.prompt(fixed_state(), STATE_PATH))
        state = fixed_state()
        state["stuck_investigation"].update(
            mode="builder_failure", failure_evidence={"failure_id": "F1", "evidence_refs": ["run/failure.json"]}
        )
        add("stuck/builder-failure", stuck.prompt(state, STATE_PATH))
        for stage in (
            "requirements_gather",
            "draft_plan",
            "revise_plan",
            "review_plan",
            "finalize_plan",
            "builder",
            "tester",
            "investigate_stuck",
        ):
            add(f"repair/clarification/{stage}", repair.instruction(stage))
            add(f"repair/baseline/{stage}", repair.baseline_instruction(stage))
            add(f"repair/evidence/{stage}", stuck_repair.evidence_instruction(stage))
        for variant, pending in (
            ("ordinary", {}),
            ("truncated", {"original": {"truncated_output": True}}),
            ("command-only", {"error": "$: missing summary; final response is only a shell command"}),
        ):
            add(f"repair/source/{variant}", report_source.repair_report_instruction(pending))
        add("repair/correction", correction.prompt("$: missing summary"))
        proof = {"verdict": "PASS", "source_revision": "fixed-revision"}
        for stage in ("builder", "tester", "review_completion", "review_checkpoint"):
            for current in (False, True):
                prompt = "Instruction\nCURRENT HANDOFF DATA\n" + json.dumps({"regression_proof": proof})
                add(
                    f"containment/{stage}/{current}",
                    provider_launch.containment_prompt(
                        prompt,
                        {"tool_containment": {"scratch": "/prompt-fixture/scratch"}},
                        stage=stage,
                        regression_proof_current=current,
                        regression_handoff=proof,
                    ),
                )
        for stage in ("builder", "tester", "review_completion", "review_checkpoint"):
            state = fixed_state()
            with patch.object(
                progressive,
                "context",
                return_value={
                    "active_slice": {"id": "S1"},
                    "required_checks": [{"id": "K1", "method": "python3 -m unittest"}],
                    "checkpoint_checks": [{"id": "K1", "method": "python3 -m unittest"}],
                },
            ):
                add(f"progressive/{stage}", stage_context.context_packet(state, stage, STATE_PATH))
            for batch in (False, True):
                state = fixed_state()
                if batch:
                    state["current_task"]["milestone_ids"] = ["M1", "M2"]
                checkpoint = {
                    "current": {"id": "M1", "status": "PENDING"},
                    "limits": {"max_replans": 1, "stalled_reviews": 2},
                }
                with (
                    patch.object(milestones, "enabled", return_value=True),
                    patch.object(milestones, "summary", return_value=checkpoint),
                    patch.object(milestones, "scope", return_value={"members": []}),
                    patch.object(milestones, "evidence_ready", return_value=False),
                ):
                    add(f"milestones/{stage}/{batch}", stage_context.context_packet(state, stage, STATE_PATH))
        for stage in ("tester", "review_checkpoint"):
            for final in (False, True):
                with (
                    patch.object(workflow, "enabled", return_value=True),
                    patch.object(workflow, "guard"),
                    patch.object(workflow, "final_only", return_value=final),
                ):
                    state = fixed_state()
                    state["settings"]["workflow"] = {"mode": "glm_first_v1"}
                    add(f"workflow/{stage}/{final}", stage_context.context_packet(state, stage, STATE_PATH))
        for stage in (
            "requirements_gather",
            "draft_plan",
            "review_plan",
            "revise_plan",
            "finalize_plan",
            "builder",
            "tester",
            "review_completion",
            "investigate_stuck",
        ):
            add(f"full-repair/{stage}", repair_prompt(stage))
        for stage in artifacts.FILE_SLUGS:
            add(f"scratch/{stage}", access.scratch_rule(stage))
        for review in ("automatic", "human"):
            for stage in (None, "builder", "tester"):
                add(
                    f"figma/{review}/{stage}",
                    figma.instructions(
                        {"figma_file": "https://figma.com/design/fixed-key/fixture", "figma_review": review},
                        stage=stage,
                        current_task={"id": "task-1"},
                    ),
                )
        for count in (0, 2):
            for spent in (0, 1):
                for batch in (False, True):
                    row = {"id": "M1", "reviews_without_progress": count, "replans": spent}
                    if batch:
                        row["milestone_ids"] = ["M1", "M2"]
                    add(
                        f"milestone/constraint/{count}/{spent}/{batch}",
                        replan.constraint(row, {"max_replans": 1, "stalled_reviews": 2}),
                    )
    return cases


class RenderedPromptTests(unittest.TestCase):
    def test_tool_activity_diagnostics_do_not_change_stage_prompt_bytes(self):
        state = fixed_state()
        record = {"stage": "builder", "iteration": 1, "metrics": {"request_context": {"accounting": {}}}}
        state["stages"] = [record]
        observed = copy.deepcopy(state)
        observed["stages"][0]["metrics"]["request_context"]["accounting"]["tool_activity"] = {
            "version": 2,
            "basis": "native_events",
            "search_arguments": {
                "with_instruction_name": 7,
                "without_instruction_name": 5,
                "unknown": 2,
                "complete": False,
            },
            "observed_calls": 401,
            "exact_argument_repeats": 200,
            "comparable_calls": 400,
            "outcomes": {"succeeded": 399, "failed": 1, "unknown": 1},
            "complete": False,
            "issues": ["arguments_unavailable"],
        }
        with (
            patch.object(catalog_context, "context", return_value=None),
            patch.object(stage_context.source_scope, "snapshot", return_value=SNAPSHOT),
            patch.object(planner, "workspace_inventory", return_value={"files": ["greeting.py"]}),
            patch.object(planner.artifacts, "verify_predecessor", return_value=None),
        ):
            for stage in (*support.STABLE, "draft_plan"):
                with self.subTest(stage=stage):
                    before = stage_context.context_packet(state, stage, STATE_PATH)
                    after = stage_context.context_packet(observed, stage, STATE_PATH)
                    self.assertEqual(before, after)
                    self.assertNotIn("tool_activity", after[0])
            for stage in planner.PROMPTS:
                with self.subTest(stage=stage):
                    self.assertEqual(
                        planner.context(state, stage, STATE_PATH), planner.context(observed, stage, STATE_PATH)
                    )

    def test_reviewers_receive_clear_progress_guidance(self):
        reviewers = {"review_plan", "finalize_plan", "plan_review", "plan_finalize"}
        cases = {name: text for name, text in rendered_cases().items() if name.startswith("planning/")}
        self.assertTrue(reviewers.issubset({name.split("/")[1] for name in cases}))
        for name, prompt in cases.items():
            with self.subTest(case=name):
                if name.split("/")[1] not in reviewers:
                    self.assertNotIn("REVIEW PROGRESS", prompt)
                    continue
                self.assertIn("REVIEW PROGRESS", prompt)
                self.assertIn("brief public progress message", prompt)
                self.assertIn("what you are checking and why it matters", prompt)
                self.assertIn("Do not narrate every tool call", prompt)
                self.assertIn("Do not expose private reasoning", prompt)
                self.assertIn("Never invent progress", prompt)
                self.assertIn("final report must still follow its exact schema", prompt)

    def test_simplification_happens_before_the_tests_and_completion_checks_only_bloat(self):
        """Owner decision 2026-12-03: planning and the Builder keep a change small; the read-only
        completion review sends work back only for three objective kinds of bloat."""
        # Stage prompts proper; containment, scratch and report-repair prompts carry no stage policy.
        stage_prompts = ("execution", "milestones", "progressive", "review", "unit", "workflow")
        builder = review = planning = 0
        for name, prompt in rendered_cases().items():
            family, stage = (name.split("/") + [""])[:2]
            with self.subTest(case=name):
                if name == "package/terra" or (family in stage_prompts and stage == "builder"):
                    builder += 1
                    self.assertIn(support.SIMPLICITY, prompt)
                    self.assertIn("read your own diff", prompt)
                    self.assertIn("Then rerun the relevant checks", prompt)
                    self.assertNotIn(support.BLOAT_CHECKS, prompt)
                elif family in stage_prompts and stage in ("review_completion", "review_checkpoint"):
                    review += 1
                    self.assertIn(support.BLOAT_CHECKS, prompt)
                    self.assertIn("You never edit code.", prompt)
                    self.assertNotIn(support.SIMPLICITY, prompt)
                elif family == "planning" and stage in planner.SIMPLE_PLAN_STAGES:
                    planning += 1
                    self.assertIn(support.SIMPLICITY + planner.SIMPLE_PLAN_RULE, prompt)
                elif family != "resolver":  # the Resolver reuses the completion review's rules
                    self.assertNotIn(support.BLOAT_CHECKS, prompt)
                    self.assertNotIn(support.SIMPLICITY, prompt)
        self.assertEqual((7, 14, 40), (builder, review, planning))
        self.assertIn("scope_exclusions", planner.SIMPLE_PLAN_RULE)
        self.assertIn("never demands new features, flags, probes, digests or criteria", planner.SIMPLE_PLAN_RULE)
        for stage, needle in (
            ("review_plan", "the concern is to cut that addition, never to supersede the test"),
            ("revise_plan", "cut unrequested additions\nthat conflict with existing tests"),
            (
                "finalize_plan",
                'Use kind="decision" only when the brief, saved user events and repository leave the choice open',
            ),
        ):
            self.assertIn(needle, rendered_cases()[f"planning/{stage}/ordinary"])
        bloat = support.BLOAT_CHECKS
        for trigger in ("nothing uses or can reach", "outside the approved plan", "duplicates an existing"):
            self.assertIn(trigger, bloat)
        self.assertIn("could be simpler, shorter or cleaner is otherwise never a blocking finding", bloat)

    def test_compact_final_review_keeps_progress_guidance_and_saved_contract(self):
        state = fixed_state()
        state["goal_contract"] = {
            "revision": 1,
            "hash": "saved-hash",
            "body": {"acceptance_criteria": [{"id": "AC1", "criterion": "Preserve bytes."}]},
        }
        before = copy.deepcopy(state)
        with (
            patch.object(planner, "workspace_inventory", return_value={"files": ["greeting.py"]}),
            patch.object(planner.artifacts, "verify_predecessor", return_value=None),
        ):
            prompt, _ = planner.context(state, "finalize_plan", STATE_PATH)
        self.assertTrue(prompt.startswith(planner.retention.FINAL_PROMPT))
        self.assertIn("REVIEW PROGRESS", prompt)
        self.assertIn("brief public progress message", prompt)
        self.assertIn("final report must still follow its exact schema", prompt)
        self.assertIn("Retention is not user approval.", prompt)
        self.assertEqual(before, state)

    def test_planning_prompts_trace_the_exact_human_source(self):
        cases = {
            name: text
            for name, text in rendered_cases().items()
            if (name.startswith("planning/") and not name.startswith("planning/requirements_gather/"))
            or name == "execution/draft_plan/v3"
        }
        self.assertTrue(cases)
        task = fixed_state()["task"]
        expected = [{"id": "task:0", "kind": "task", "text": task}]
        for name, text in cases.items():
            with self.subTest(case=name):
                instruction, raw = text.split("\nCURRENT HANDOFF DATA\n", 1)
                handoff = json.loads(raw)
                self.assertEqual(expected, handoff["source_inventory"])
                # Full brief once in source_inventory; instruction lists ids only (#1337).
                self.assertEqual(1, text.count(task))
                self.assertEqual("see source_inventory id task:0", handoff["task"])
                self.assertIn("[task:0] kind=task", instruction)
                self.assertNotIn(f"[task:0] {task}", instruction)
                self.assertIn("SOURCE TRACE. Every acceptance criterion must name what it traces to", instruction)
                self.assertIn('"sources": [{"source_id": ..., "quote": ...}]', instruction)
                self.assertIn("the criteria must quote every sentence of every source", instruction)
                self.assertIn("negation_waivers", instruction)
                self.assertIn("out_of_scope is an exclusion list, not a coverage ledger", instruction)
                self.assertIn("A sentence cited by any criterion must never also be out_of_scope", instruction)
                self.assertIn("required_behaviors and constraints do not replace criterion sources", instruction)
                self.assertIn("review_source_sentences", instruction)
                self.assertIn("criterion_ids", instruction)

    def test_per_run_citation_lists_sit_after_the_static_policy(self):
        # #2136: the per-run source-id list moved after the static policy and before the
        # transport block on both paths that emit it, so prompts share the longest
        # static prefix a provider can cache.
        transport = "The runner's state.json is authoritative"
        planning = {
            name: text
            for name, text in rendered_cases().items()
            if name.startswith("planning/") and not name.startswith("planning/requirements_gather/")
        }
        self.assertTrue(planning)
        for name, text in planning.items():
            with self.subTest(case=name):
                self.assertIn("[task:0] kind=task", text)
                self.assertLess(text.index("REGRESSION REFERENCE:"), text.index("[task:0] kind=task"), name)
                self.assertLess(text.index("[task:0] kind=task"), text.index(transport), name)
        discovery = rendered_cases()["execution/draft_plan/v3"]
        self.assertIn("[task:0] kind=task", discovery)
        self.assertLess(discovery.index("MILESTONE HANDOFF POLICY v1"), discovery.index("[task:0] kind=task"))
        self.assertLess(discovery.index("[task:0] kind=task"), discovery.index(transport))

    def test_planning_reports_follow_the_provider_output_contract(self):
        cases = {name: text for name, text in rendered_cases().items() if name.startswith("planning/")}
        self.assertTrue(cases)
        for name, text in cases.items():
            with self.subTest(case=name):
                self.assertIn("Follow the provider output contract for reporting.", text)
                self.assertNotIn("return the report, the runner saves it", text)

    def test_final_review_trace_instructions_allow_exact_retention(self):
        state = fixed_state()
        contract = {"acceptance_criteria": [{"id": "AC1", "criterion": "Preserve bytes."}]}
        state["goal_contract"] = {"revision": 1, "hash": "saved-hash", "body": contract}
        state["planning"] = {
            "reports": {
                "revise_plan": {
                    "report": {
                        "contract": contract,
                        "requirement_trace": [{"requirement_id": "R1", "disposition": "covered", "evidence": "AC1"}],
                    }
                }
            }
        }
        state["requirements_handoff"] = {
            "report": {"requirements": [{"id": "R1", "text": "Preserve bytes.", "source_quote": "Preserve bytes."}]}
        }
        with (
            patch.object(planner, "workspace_inventory", return_value={"files": ["greeting.py"]}),
            patch.object(planner.artifacts, "verify_predecessor", return_value=None),
        ):
            prompt, _ = planner.context(state, "finalize_plan", STATE_PATH)
        instruction, raw = prompt.split("\nCURRENT HANDOFF DATA\n", 1)
        self.assertEqual("R1", json.loads(raw)["requirement_trace_rows"][0]["requirement_id"])
        self.assertIn("use requirement_trace=[] to inherit that trace", instruction)
        self.assertIn("Adding contract.initial_task does not require a new trace", instruction)
        self.assertIn("Otherwise, requirement_trace must contain exactly one row", instruction)
        self.assertIn("the independent reviewer still supplies source_trace and concern decisions", instruction)

    def test_a_resumed_revision_is_told_the_rejection_it_resumes_from(self):
        state = fixed_state()
        error = "Changing a protected contract item 'AC9' needs a saved user answer or feedback event"
        for attempt in (1, 2):
            record = {
                "stage": "revise_plan",
                "source_revision": "fixed-revision",
                "iteration": 1,
                "output": f"/run/revise-{attempt}.json",
            }
            failures.record(state, record, ValueError(error), f"2026-10-21T00:00:0{attempt}Z")
            state["stages"].append(record)
        with (
            patch.object(planner, "workspace_inventory", return_value={"files": ["greeting.py"]}),
            patch.object(planner.artifacts, "verify_predecessor", return_value=None),
        ):
            prompt, _ = planner.context(state, "revise_plan", STATE_PATH)
            instruction, raw = prompt.split("\nCURRENT HANDOFF DATA\n", 1)
            self.assertEqual({"attempts": 2, "last_error": error}, json.loads(raw)["prior_rejection"])
            self.assertIn("PRIOR REJECTION", instruction)
            state["stages"].append({"stage": "revise_plan", "iteration": 1, "output": "/run/revise.json"})
            later, _ = planner.context(state, "revise_plan", STATE_PATH)
            self.assertNotIn("PRIOR REJECTION", later)
            self.assertNotIn("prior_rejection", json.loads(later.split("\nCURRENT HANDOFF DATA\n", 1)[1]))

    def test_joint_planning_handoff_is_compact_and_preserves_exact_task_values(self):
        state = fixed_state()
        literal = 'Say "hello" to 世界.\nKeep the second line and \t tab.'
        command_text = 'python3 -m unittest "tests.test_queue.Empty Case"'
        state["task"] = literal
        state["answers"] = {"Q1": {"text": literal, "nested": [None, False, 1, {"command": command_text}]}}
        state["brief_feedback"] = [{"id": "feedback-1", "text": literal}]
        state["user_events"] = copy.deepcopy(state["brief_feedback"])
        before = copy.deepcopy(state)
        for stage in (
            "requirements_gather",
            "draft_plan",
            "review_plan",
            "finalize_plan",
            "plan",
            "plan_review",
        ):
            with (
                self.subTest(stage=stage),
                patch.object(planner, "workspace_inventory", return_value={"files": ["queue.py"]}),
                patch.object(planner.artifacts, "verify_predecessor", return_value=None),
            ):
                prompt, metrics = planner.context(state, stage, STATE_PATH)
                instruction, raw = prompt.split("\nCURRENT HANDOFF DATA\n", 1)
                packet = json.loads(raw)
                self.assertEqual(before["answers"], packet["saved_answers"])
                self.assertEqual(before["brief_feedback"], packet["brief_feedback"])
                # The event is an exact copy of the brief_feedback record: said once, by reference.
                self.assertEqual([{"id": "feedback-1", "same_as": "brief_feedback"}], packet["user_events"])
                self.assertLess(len(raw.encode()), len(json.dumps(packet, indent=2).encode()))
                self.assertNotIn("\n", raw)  # literal newlines stay escaped data
                self.assertEqual((len(prompt.encode()) + 3) // 4, metrics["estimated_prompt_tokens"])
                for name, render in (
                    ("opencode", opencode.prompt_for_schema),
                    (
                        "command",
                        command.CommandProvider(
                            {"name": "fixture", "roles": {}, "output": "report_file"}, Path("unused.toml")
                        ).prompt_for_schema,
                    ),
                ):
                    rendered = render(prompt, planner.schema_for(state, stage), Path("/run/events.jsonl"))
                    after = json.loads(rendered.split("\nCURRENT HANDOFF DATA\n", 1)[1])
                    self.assertEqual(packet, {key: after[key] for key in packet}, name)
                    if name == "opencode" and stage == "requirements_gather":
                        self.assertNotIn("capture_command", after)
                    else:
                        self.assertIn("capture_command", after)
                    self.assertTrue(rendered.startswith(instruction), name)
                self.assertEqual(before, state, "rendering must not change authority or saved context")

    def test_requirements_confirms_its_summary_once_not_again_as_a_question(self):
        """The #2066 live run asked "Is that correct?" as an open question, then AutoCode asked for
        the same confirmation of the summary: two confirmations and a second paid Requirements pass."""
        for name, text in rendered_cases().items():
            if name.startswith("planning/requirements_gather/"):
                with self.subTest(case=name):
                    self.assertIn('Never also put that confirmation ("Is that correct?") in\nopen_questions', text)

    def test_ac13_repair_prompts_without_contract_omit_authoring_rules(self):
        """#3881: a Requirements (or concern-only Plan Reviewer) repair must not ask for contract fields."""
        self.assertTrue(goals.DECISION_PROVENANCE.startswith("Decision provenance is mandatory for every contract"))
        self.assertTrue(goals.CONTRACT_REFERENCES.startswith("Contract reference rules:"))
        for stage in ("requirements_gather", "review_plan"):
            with self.subTest(stage=stage):
                self.assertNotIn("contract", planner.schema_for(fixed_state(), stage)["properties"])
                prompt = repair_prompt(stage)
                self.assertNotIn(goals.DECISION_PROVENANCE, prompt)
                self.assertNotIn(goals.CONTRACT_REFERENCES, prompt)

    def test_ac14_plan_authoring_repair_prompts_keep_contract_rules(self):
        for stage in ("draft_plan", "revise_plan", "finalize_plan"):
            with self.subTest(stage=stage):
                self.assertIn("contract", planner.schema_for(fixed_state(), stage)["properties"])
                prompt = repair_prompt(stage)
                self.assertIn(goals.DECISION_PROVENANCE, prompt)
                self.assertIn(goals.CONTRACT_REFERENCES, prompt)

    def test_planning_and_review_distinguish_guard_examples_from_reproductions(self):
        cases = rendered_cases()
        for stage in ("draft_plan", "review_plan", "revise_plan", "finalize_plan"):
            with self.subTest(stage=stage):
                prompt = cases[f"planning/{stage}/ordinary"]
                if stage == "review_plan":
                    prompt = json.loads(prompt.split("\nCURRENT HANDOFF DATA\n", 1)[1])["contract_author_rules"][
                        "example_criteria"
                    ]
                text = " ".join(prompt.split())
                self.assertIn("a passing example may bypass the operation under test", text)
                self.assertIn('give any reproduced failure its own "test:" criterion', text)

    def test_every_fixed_stage_rendering_matches_its_reviewed_bytes(self):
        expected = json.loads(FIXTURES.read_text())
        actual = rendered_cases()
        self.assertEqual(set(expected), set(actual))
        for name, text in actual.items():
            with self.subTest(case=name):
                if name.startswith("planning/"):
                    self.assertNotIn("Do not run a separate Builder pre-fix capture solely to", text)
                if name.startswith("requirements-final/"):
                    packet = json.loads(text.split("\nCURRENT HANDOFF DATA\n", 1)[1])
                    self.assertEqual(TRANSITION_TASK, packet["task"])
                    self.assertEqual([TRANSITION_SOURCE], packet["user_events"])
                self.assertEqual(
                    expected[name],
                    {"bytes": len(text.encode("utf-8")), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()},
                )


if __name__ == "__main__":
    unittest.main()
