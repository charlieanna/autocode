"""Model requests shared by units (the ModelRequest type is units/model_request); transport and persistence
belong to the runner."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..autocode_run_state import RunState

import copy

try:
    from .. import autocode_acceptance_test_repair as acceptance_test_repair
    from .. import autocode_acceptance_tests as acceptance_tests
    from .. import autocode_assignment as assignment
    from .. import autocode_check_replay as check_replay
    from .. import autocode_diff_review as diff_review
    from .. import autocode_goals as goals
    from .. import autocode_names as names
    from .. import autocode_prompt_layout as prompt_layout
    from .. import autocode_review_only as review_only
    from .. import autocode_stage_access as stage_access
    from .. import autocode_stage_context as stage_context
    from .. import autocode_support as support
    from .. import autocode_test_cases as test_cases
    from .. import autocode_test_examples as test_examples
    from .. import autocode_tool_handoff as tool_handoff
    from .. import autocode_util as util
    from .. import autocode_workflow as workflow
except ImportError:
    import autocode_acceptance_test_repair as acceptance_test_repair
    import autocode_acceptance_tests as acceptance_tests
    import autocode_assignment as assignment
    import autocode_check_replay as check_replay
    import autocode_diff_review as diff_review
    import autocode_goals as goals
    import autocode_names as names
    import autocode_prompt_layout as prompt_layout
    import autocode_review_only as review_only
    import autocode_stage_access as stage_access
    import autocode_stage_context as stage_context
    import autocode_support as support
    import autocode_test_cases as test_cases
    import autocode_test_examples as test_examples
    import autocode_tool_handoff as tool_handoff
    import autocode_util as util
    import autocode_workflow as workflow
from . import autoplanner
from .model_request import ModelRequest

# The ladder lives in autocode_util (the bottom helper layer); this re-export keeps
# every existing importer and capped_route on the one definition.
EFFORTS = util.EFFORTS


def launch_sandbox(stage, allow_write):
    """The OS sandbox for a stage launch; source integrity is checked after the stage.

    workspace-write for the Builder and write-enabled jobs; read-only for planning;
    workspace-write for judging stages that must write operational evidence under
    .autocode/ (their source contract stays enforced by the after-stage snapshot,
    not the sandbox)."""
    return "workspace-write" if allow_write or stage in stage_access.JUDGING_STAGES else "read-only"


def capped_route(route, cap="medium"):
    """A copy of ``route`` whose reasoning effort is at most ``cap`` (unset or unknown become ``cap``).

    Read-only job stages (the Design Reviewer) copy a planning route's model but not its
    highest efforts: at "high" a model twice spent its whole reasoning budget on a job
    report and returned nothing (2026-09-27)."""
    route = copy.deepcopy(route)
    effort = route.get("reasoning_effort")
    if effort not in EFFORTS or EFFORTS.index(effort) > EFFORTS.index(cap):
        route["reasoning_effort"] = cap
    return route


def execution_request(state: "RunState", stage, state_path, schema_dir, *, report_stage=None, schema_override=None):
    goals.execution_guard(state)
    state["phase"] = "EXECUTING"
    role = autoplanner.role_for(state, stage)
    schema = schema_override
    if schema is None:
        schema = goals.role_schema(
            support.read(
                schema_dir
                / "v2"
                / f"{names.file_stem(role)}-{'decision' if role == 'task_planner' else 'report'}.schema.json"
            ),
            role,
        )
        if stage == "review_checkpoint":
            schema = workflow.checkpoint_schema(schema_dir)
        elif stage == "builder" and workflow.final_only(state):
            schema = workflow.implementation_schema(schema_dir)
    # Match the runner's deterministic wire projection without changing the saved report schema.
    # Resolver jobs borrow review context but have a different final report shape/stage.
    target_stage = report_stage or stage
    covered_cases = acceptance_tests.covered(state)
    schema = acceptance_test_repair.extend_schema(schema, covered_cases, target_stage)
    response_schema = support.review_generation_schema(schema, state, target_stage)
    prompt, metrics = stage_context.context_packet(state, stage, state_path, response_schema=response_schema)
    if review_rule := review_only.instruction(state):  # every stage of a Review only run reads its one rule
        # What this review must leave as is: taken before each stage until the turn's first Builder, then fixed.
        review_only.capture_start(state, state["workspace"], builder=stage == "builder")
        prompt = tool_handoff.before_handoff(prompt, review_rule)
        metrics = prompt_layout.refresh_metrics(prompt, metrics)
    if stage == "builder":
        review_only.capture_start(state, state["workspace"], builder=True)  # fixed from here to the turn's end
        prompt = test_examples.builder_prompt(
            prompt,
            state["workspace"],
            state.get("current_task"),
            notes=test_cases.builder_note(state)
            + acceptance_tests.builder_note(state)
            + review_only.builder_note(state)
            + diff_review.builder_note(state)
            + assignment.BUILD_OUTPUT_NOTE,
        )
        metrics = prompt_layout.refresh_metrics(prompt, metrics)
    if stage == "tester":
        prompt = tool_handoff.before_handoff(prompt, check_replay.VALIDATOR_NOTE)
        metrics = prompt_layout.refresh_metrics(prompt, metrics)
    if target_stage in acceptance_test_repair.ALL_STAGES and covered_cases:
        prompt = tool_handoff.before_handoff(prompt, acceptance_test_repair.AUDIT_NOTE)
        metrics = prompt_layout.refresh_metrics(prompt, metrics)
    return ModelRequest(role, autoplanner.route_for(state, stage, role), prompt, metrics, schema, role == "builder")
