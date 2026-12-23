"""4-role prompts, strict JSON schemas, and response parsers for clean-core AutoCode.

Roles:
1. ``Architect``     — Read-only repo scan -> canonical plan (or ambiguity questions).
2. ``Plan Reviewer`` — Read-only second-vendor review (hard-capped at 2 calls).
3. ``Builder``       — Zero-JSON sequential code/test editor (advisory ``affected_paths``).
4. ``Verifier/QA``   — Strictly read-only second-vendor reviewer fed diff, proof receipts,
                       and source-pinned ``SurvivingMutantMap``.

All JSON schemas are flat, strict (``additionalProperties: false``, every key in
``required``) so both Codex ``--output-schema`` and Antigravity ``--json-schema`` accept
them natively. Zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from autocode.proof.judgment import ProofVerdict
from autocode.worktree.receipt import GapWaiver
from autocode.worktree.tree_sha import DiffSummary

from .plan import (
    CanonicalPlan,
    ConcernSeverity,
    GuardSpec,
    PlanError,
    PlanMilestone,
    PlanReviewVerdict,
    RequirementsHandoff,
    ReviewConcern,
    SupersedesSpec,
)

_FENCED_RE = re.compile(r"\A```[A-Za-z0-9_-]*\s*\n(.*?)\n```\Z", re.DOTALL)

_MAX_PROMPT_TEST_IDS = 50
_MAX_PROMPT_PASS_TO_PASS_IDS = 25
_MAX_PROMPT_ITEM_CHARS = 240
_MAX_PROMPT_DETAIL_CHARS = 400
_MAX_PROMPT_DOC_FILES = 50
_MAX_PROMPT_NOTES = 25
_MAX_PROMPT_REPAIR_ITEMS = 40
_MAX_PROMPT_REPAIR_ITEM_CHARS = 800
_MAX_VERIFIER_DIFF_CHARS = 32_000


def _truncate_prompt_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 16:
        return text[:limit]
    return text[: limit - 15] + "... [truncated]"


def _bounded_prompt_list(items: Sequence[str], *, max_items: int, max_item_chars: int) -> list[str]:
    return [_truncate_prompt_text(item, max_item_chars) for item in items[:max_items]]


ARCHITECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["ready", "needs_input"]},
        "questions": {"type": "array", "items": {"type": "string"}},
        "plan": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "properties": {
                "summary": {"type": "string"},
                "guard_only": {"type": "boolean"},
                "allow_import_seam": {"type": "boolean"},
                "milestones": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string"},
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                            "advisory_paths": {"type": "array", "items": {"type": "string"}},
                            "guard_only": {"type": "boolean"},
                        },
                        "required": [
                            "id",
                            "title",
                            "description",
                            "acceptance_criteria",
                            "advisory_paths",
                            "guard_only",
                        ],
                    },
                },
                "guards": {
                    "type": "array",
                    "items": {
                        "anyOf": [
                            {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    field: {"type": "string", "minLength": 1},
                                    "criterion_id": {"type": "string"},
                                },
                                "required": [field, "criterion_id"],
                            }
                            for field in ("test_name", "command")
                        ],
                    },
                },
                "supersedes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "criterion_id": {"type": "string"},
                            "file": {"type": "string"},
                            "test": {"type": "string"},
                            "reason": {"type": "string"},
                        },
                        "required": ["criterion_id", "file", "test", "reason"],
                    },
                },
                "assumptions": {"type": "array", "items": {"type": "string"}},
                "constraints": {"type": "array", "items": {"type": "string"}},
                "exclusions": {"type": "array", "items": {"type": "string"}},
            },
            "required": [
                "summary",
                "guard_only",
                "allow_import_seam",
                "milestones",
                "guards",
                "supersedes",
                "assumptions",
                "constraints",
                "exclusions",
            ],
        },
    },
    "required": ["status", "questions", "plan"],
}

PLAN_REVIEWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "approved": {"type": "boolean"},
        "summary": {"type": "string"},
        "concerns": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "severity": {"type": "string", "enum": ["blocking", "advisory"]},
                    "summary": {"type": "string"},
                    "file_ref": {"type": "string"},
                    "requested_change": {"type": "string"},
                },
                "required": ["id", "severity", "summary", "file_ref", "requested_change"],
            },
        },
    },
    "required": ["approved", "summary", "concerns"],
}

VERIFIER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "approved": {"type": "boolean"},
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "severity": {"type": "string", "enum": ["blocking", "advisory"]},
                    "path": {"type": "string"},
                    "line": {"type": "integer"},
                    "detail": {"type": "string"},
                    "failing_input": {"type": "string"},
                },
                "required": ["id", "severity", "path", "line", "detail", "failing_input"],
            },
        },
        "gap_waivers": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "gap_id": {"type": "string"},
                    "blob_sha256": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["gap_id", "blob_sha256", "reason"],
            },
        },
    },
    "required": ["approved", "summary", "findings", "gap_waivers"],
}


@dataclass(frozen=True, slots=True)
class ArchitectOutcome:
    """Parsed output of one Architect planning call."""

    status: Literal["ready", "needs_input"]
    questions: tuple[str, ...]
    plan: CanonicalPlan | None


@dataclass(frozen=True, slots=True)
class VerifierFinding:
    """One concrete finding raised by the strictly read-only Verifier/QA."""

    id: str
    severity: ConcernSeverity
    path: str
    line: int
    detail: str
    failing_input: str = ""


@dataclass(frozen=True, slots=True)
class VerifierOutcome:
    """Parsed output of one read-only second-vendor Verifier/QA call."""

    approved: bool
    summary: str
    findings: tuple[VerifierFinding, ...] = ()
    gap_waivers: tuple[GapWaiver, ...] = ()
    verifier_backend: str = ""
    verifier_model: str = ""

    def blocking_findings(self) -> tuple[VerifierFinding, ...]:
        return tuple(f for f in self.findings if f.severity == "blocking")


class MalformedRoleJSON(PlanError):
    """The provider did not return a parseable JSON report."""


def extract_json_object(raw_text: str, role_label: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    m = _FENCED_RE.match(text)
    if m:
        text = m.group(1).strip()
    parsed: Any = None
    last_err: ValueError | None = None
    try:
        parsed = json.loads(text)
    except ValueError as error:
        last_err = error
        if role_label == "Architect" and isinstance(error, json.JSONDecodeError) and error.msg == "Extra data":
            # Some gateways emit the same whole report twice. Conflicting reports still need a repair.
            decoder = json.JSONDecoder()
            try:
                first, end = decoder.raw_decode(text)
                second = decoder.decode(text[end:].lstrip())
            except ValueError:
                pass
            else:
                if isinstance(first, dict) and json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True):
                    parsed, last_err = first, None
        # Fallback for gateway CLIs (opencode/kilo/gemini) that emit brief preamble around a fenced JSON object.
        fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.IGNORECASE | re.DOTALL)
        for candidate in reversed(fenced):
            try:
                parsed = json.loads(candidate.strip())
                last_err = None
                break
            except ValueError:
                continue
        if (
            last_err is not None
            and role_label == "Architect"
            and isinstance(error, json.JSONDecodeError)
            and error.pos == len(text)
            and text.startswith("{")
            and text.endswith("}")
        ):
            # Some providers stop after closing the complete inner plan. Recover only the outer
            # delimiter, and only when every required field is already present in the response.
            try:
                closed = json.loads(text + "}")
            except ValueError:
                pass
            else:
                inner = closed.get("plan")
                if (
                    set(closed) == set(ARCHITECT_SCHEMA["required"])
                    and isinstance(inner, dict)
                    and set(inner) == set(ARCHITECT_SCHEMA["properties"]["plan"]["required"])
                ):
                    parsed, last_err = closed, None
        if last_err is not None:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end > start:
                try:
                    parsed = json.loads(text[start : end + 1])
                    last_err = None
                except ValueError:
                    pass
    if last_err is not None:
        raise MalformedRoleJSON(f"{role_label} did not return valid JSON: {last_err}") from None
    if not isinstance(parsed, dict):
        raise MalformedRoleJSON(f"{role_label} response must be a JSON object")
    return parsed


_GUARD_GUIDANCE = (
    "Verify each existing test on the unchanged checkout. Do not prescribe new test names. Never use "
    "a proposed regression test as a pass-to-pass guard. For baseline probes check import roots, flags, "
    "whitespace and optional formatting against the source. Compare semantic values with the unchanged "
    "control under identical settings. Do not hard-code incidental output. Keep executable checks short. "
    "For a purely behavior-preserving refactor use guard_only=true on the plan and each milestone, "
    "with existing tests that pass before and after. Do not require a failing test for unchanged behavior. "
    "If the task replaces tests, supersedes needs one entry per replaced test with its exact title and file. "
    "Check that restoring original test files against the candidate still loads the suite. For package moves "
    "account for every test that needs replacement. Compare actual values rather than incidental output formatting. "
    "Check shell quoting and escape sequences. Every milestone check runs on the final combined changes. "
    "The proof runs command guards on the base and with all candidate changes staged against that base. "
    "A new file appears as added, never untracked. For a single allowed file, use git diff --exit-code HEAD "
    "-- . ':(exclude)path/to/file' with its actual path. A test_name must identify an individual test. "
    "For a suite or class use a command guard. The command field is raw shell without the check: run prefix. "
    "Executable criteria must start with 'check: run ' "
    "without a label or number before it. Any other prefix makes the criterion plain text."
)


def _task_context(task: str) -> str:
    # Empty design workspaces have no consumer code for the agents to inspect.
    if "architecture/components.json" in task and "runtime" in task.lower():
        return (
            task.strip()
            + "\n\nAutoCode component runtime contract for HTTP services (unless the task specifies another format): "
            "runtime contains kind='service', integer port, health path, and exactly one of start "
            "(shell command in python:3.12-slim) or dockerfile (relative path). Only two other keys are allowed: "
            "runtime_depends_on (array of component IDs, separate from build dependencies) and env "
            "(string map). PORT and dependency URLs such as MY_SERVICE_URL are injected. Never override them."
        )
    return task.strip()


def build_architect_prompt(
    task: str,
    *,
    requirements: RequirementsHandoff | None = None,
    answers: Sequence[str] = (),
    prior_plan: CanonicalPlan | None = None,
    review_concerns: Sequence[ReviewConcern] = (),
    revision: int = 1,
) -> str:
    """Build a focused, read-only Architect prompt producing one canonical plan."""
    parts = [
        "You are AutoCode's Architect (read-only). Do NOT create, edit, or delete any repository files.",
        "Plan the work below, do not perform the task. Only the Builder creates deliverables, including "
        "review reports and JSON files.",
        f"TASK FOR THE BUILDER:\n{_task_context(task)}",
    ]
    if requirements is not None:
        parts.append(
            "SETTLED REQUIREMENTS HANDOFF (from outer agent — do NOT re-ask settled questions; "
            "run a concise gap check only):\n"
            + json.dumps(
                {
                    "intended_outcome": requirements.intended_outcome,
                    "required_behaviors": list(requirements.required_behaviors),
                    "acceptance_tests": list(requirements.acceptance_tests),
                    "constraints": list(requirements.constraints),
                    "exclusions": list(requirements.exclusions),
                },
                indent=2,
            )
        )
    if answers:
        parts.append("USER ANSWERS TO PRIOR QUESTIONS:\n" + "\n".join(f"- {a}" for a in answers))
    if prior_plan is not None and review_concerns:
        parts.append(
            f"REVISE PRIOR PLAN (r{prior_plan.revision} -> r{revision}) TO RESOLVE ONLY THESE REVIEW CONCERNS:\n"
            + prior_plan.canonical_bytes().decode()
            + "\nCONCERNS:\n"
            + "\n".join(
                f"- [{c.id}] ({c.severity}) {c.summary}"
                + (f" ({c.file_ref})" if c.file_ref else "")
                + (f" -> {c.requested_change}" if c.requested_change else "")
                for c in review_concerns
            )
        )
    parts.append(
        "INSTRUCTIONS:\n"
        "- Target 600 words for a single deliverable. Keep the plan compact. Reference the task instead of copying it. Omit implementation code and "
        "long inline scripts. Use short, independent executable checks where possible. The proof already runs "
        "the suite. Avoid duplicating it.\n"
        "- For review deliverables, plan how to verify findings. Leave the verdict and findings open.\n"
        "- During REPORT REPAIR return JSON directly. Otherwise batch focused local reads. On revision "
        "reuse the prior plan and inspect only details needed to resolve concerns. Never fetch an upstream solution.\n"
        "- Return status='needs_input' with concise questions ONLY if genuine product ambiguity blocks planning.\n"
        '  Use plain strings, e.g. {"status":"needs_input","questions":["Which input?"],"plan":null}. '
        'For ready plans set "questions":[] and provide the complete plan object.\n'
        "  Never ask for tools, permissions, or files to be created. When the task asks for open questions in a "
        "deliverable, plan to include them there without requiring answers first.\n"
        "- Otherwise return status='ready' with one canonical plan: clear sequential milestones, concrete acceptance criteria,\n"
        "  advisory_paths (guidance only), pass-to-pass guards, and optional supersedes\n"
        "  (only if an existing test's behavior is intentionally replaced).\n"
        "- Each milestone starts a fresh Builder who inherits files but no previous reasoning. Use one milestone "
        "for a single deliverable, including its investigation, edits and validation. Split only at independently "
        "verifiable changes to the worktree. Never schedule reading or drafting alone as a milestone.\n"
        "- For report-only work that changes no runtime behavior, set guard_only=true, plan a pass-to-pass "
        "guard protecting the original sources and a candidate-only 'check: run COMMAND' validating the "
        "requested artifact against the brief. Defer the actual analysis and report to the Builder. "
        "For behavior changes or bug fixes set guard_only=false and require a regression test.\n"
        "- A guard must already pass on the base. Give criterion_id and exactly one of test_name or command. "
        "Use separate entries for separate checks, or an empty guards array if none apply.\n"
        "- Turn explicit file boundaries into pass-to-pass Git diff guards. Do not infer a hard boundary from advisory_paths.\n"
        f"- {_GUARD_GUIDANCE}\n"
        "- For explicit examples, edge cases and public entrypoints, add a milestone acceptance criterion of the form\n"
        "  'check: run COMMAND' when a short independent executable check is possible. The command runs on the candidate\n"
        "  in an isolated checkout and does not replace normal regression proof. Write plain shell syntax without\n"
        "  Markdown or trailing descriptions. Put expected output assertions inside the command. Embed expected values from the task or\n"
        "  read immutable reference data. Exercise the actual public interface and avoid using candidate-authored\n"
        "  expectations or fixtures for these checks. Do not edit tracked files from these commands.\n"
        "- Set allow_import_seam=true whenever the plan introduces new modules, classes, functions, or symbols\n"
        "  (including all greenfield and new-feature tasks whose tests import newly added code); set\n"
        "  allow_import_seam=false only for in-place fixes to existing symbols.\n"
        "- Return exactly one complete JSON object matching the schema. Escape quotes and line breaks in string "
        "values. End the response after the closing brace without a checkpoint, explanation or second object."
    )
    return "\n\n".join(parts) + "\n"


def build_plan_reviewer_prompt(
    task: str,
    plan: CanonicalPlan,
    *,
    round_number: int,
    prior_plan: CanonicalPlan | None = None,
    prior_concerns: Sequence[ReviewConcern] = (),
) -> str:
    """Build a read-only second-vendor Plan Reviewer prompt (Round 2 is diff-locked)."""
    parts = [
        f"You are AutoCode's independent Plan Reviewer (strictly read-only, review call {round_number} of 2).",
        "Do NOT create, edit, or delete any files.",
        _GUARD_GUIDANCE,
        f"TASK:\n{_task_context(task)}",
        f"CANONICAL PLAN (r{plan.revision}):\n{plan.canonical_bytes().decode()}",
    ]
    if round_number >= 2 and prior_plan is not None:
        parts.append(
            "ROUND-2 DIFF-LOCKED CHECK:\n"
            "Read only the affected excerpts needed to verify the revision.\n"
            "Verify ONLY whether the prior blocking concerns below were addressed cleanly and whether the revision\n"
            "introduced any new defect. Do NOT invent unrelated scope or churn on untouched criteria.\n"
            "PRIOR CONCERNS:\n"
            + "\n".join(f"- [{c.id}] ({c.severity}) {c.summary} -> {c.requested_change}" for c in prior_concerns)
        )
    else:
        parts.append(
            "Use one batch of focused local reads where possible. Leave implementation and exhaustive checks "
            "to the Builder. Never fetch an upstream solution. "
            "Verify the plan against the actual repository source and tests. Flag ONLY concrete correctness,\n"
            "containment, missing edge-case, or test-preservation defects as severity='blocking'. "
            "Require an executable guard for explicit path boundaries. Inspect whether acceptance commands check "
            "stated edge cases and the requested entrypoint with independent expected values. "
            "For review tasks flag checks that predetermine findings or a verdict without an explicit requirement. "
            "Each milestone runs a fresh Builder who inherits worktree files but no prior reasoning: flag "
            "reading- or analysis-only milestones with no verifiable worktree change as severity='blocking', "
            "and do not ask to split a single deliverable across separate investigation and editing milestones."
        )
    parts.append(
        "PROPORTIONALITY RULE:\n"
        "- Reserve severity='blocking' for concrete defects under the task's stated requirements and declared types.\n"
        "- Do NOT block on extreme IEEE-754/type-abuse edge cases outside the task contract (e.g., 1e308 overflow or\n"
        "  arbitrary-precision Fraction/2**53+1 arithmetic on standard float APIs, or non-standard JSON duplicate-key\n"
        "  parsers) or require rewriting pre-existing baseline architecture outside the task (such as cross-proxy\n"
        "  synchronization or internal-API subclass isolation not supported by baseline) unless the task explicitly\n"
        "  requires them; record optional hardening ideas as severity='advisory'."
    )
    parts.append("Return ONLY valid JSON matching the attached schema.")
    return "\n\n".join(parts) + "\n"


def build_builder_prompt(
    task: str,
    plan: CanonicalPlan,
    milestone: PlanMilestone,
    *,
    repair_feedback: Sequence[str] = (),
    all_milestones: Sequence[PlanMilestone] = (),
) -> str:
    """Build a zero-JSON Builder prompt (edits repo files directly, advisory paths only)."""
    parts = [
        "You are AutoCode's Builder. Implement the milestone directly in this isolated repository worktree.",
        "Do NOT run `git commit` or `git push`. Produce only the requested changes, including any required "
        "report files. Save deliverables on disk before summarizing. Run focused tests for your edits and inspect "
        "the diff. AutoCode runs the full suite and approved checks independently. Limit logs to relevant failures. "
        "Never skip a regression test when the required behavior is missing. No separate JSON self-report is required.",
        f"TASK:\n{_task_context(task)}",
        "For review deliverables, cross-check each concern against the source and any answers. "
        "Keep distinct issues separate. Cite a concrete failure or unmet requirement for each blocker. "
        "Treat unstated preferences as advisory. For every blocker give a counterexample using only "
        "documented inputs and transitions. If the failure requires an unspecified policy, label that "
        "uncertainty advisory or ask a question unless a decision is explicitly required before approval.",
        f"APPROVED PLAN SUMMARY:\n{plan.summary}",
    ]
    if plan.constraints:
        parts.append("APPROVED CONSTRAINTS:\n" + "\n".join(f"- {c}" for c in plan.constraints))
    if plan.exclusions:
        parts.append("OUT OF SCOPE:\n" + "\n".join(f"- {e}" for e in plan.exclusions))
    if plan.assumptions:
        parts.append("APPROVED ASSUMPTIONS:\n" + "\n".join(f"- {a}" for a in plan.assumptions))
    if repair_feedback and all_milestones:
        ms_lines: list[str] = []
        for ms in all_milestones:
            crit = "; ".join((ms.description, *ms.acceptance_criteria))
            ms_lines.append(f"- [{ms.id}] {ms.title}: {crit}")
        parts.append("APPROVED PLAN MILESTONES & ACCEPTANCE CRITERIA:\n" + "\n".join(ms_lines))
    else:
        parts.append(f"CURRENT MILESTONE [{milestone.id}]: {milestone.title}\n{milestone.description}")
        if milestone.acceptance_criteria:
            parts.append("ACCEPTANCE CRITERIA:\n" + "\n".join(f"- {c}" for c in milestone.acceptance_criteria))
        if milestone.advisory_paths:
            parts.append(
                "ADVISORY PATHS (guidance only — you may also update any related test/helper files as needed):\n"
                + "\n".join(f"- {p}" for p in milestone.advisory_paths)
            )
    if plan.guards:
        guard_lines = [
            f"- {f'[{g.criterion_id}] ' if g.criterion_id else ''}"
            + (f"test: {g.test_name}" if g.test_name else f"command: {g.command}")
            for g in plan.guards
            if g.test_name or g.command
        ]
        if guard_lines:
            parts.append("APPROVED PASS-TO-PASS GUARDS (must continue to pass):\n" + "\n".join(guard_lines))
    if plan.supersedes:
        parts.append(
            "APPROVED SUPERSEDED TESTS (only these original tests may be updated/replaced):\n"
            + "\n".join(f"- {s.file}::{s.test} ({s.reason})" for s in plan.supersedes)
        )
    if repair_feedback:
        if any("no changed files" in item for item in repair_feedback):
            parts.append(
                "No edits reached the worktree. After the minimum necessary reads, write the deliverable to the requested path now, in small sections. "
                "Check the saved file before continuing. Text in a chat response cannot be delivered."
            )
        shown_feedback = _bounded_prompt_list(
            repair_feedback,
            max_items=_MAX_PROMPT_REPAIR_ITEMS,
            max_item_chars=_MAX_PROMPT_REPAIR_ITEM_CHARS,
        )
        feedback_lines = [f"- {item}" for item in shown_feedback]
        if len(repair_feedback) > _MAX_PROMPT_REPAIR_ITEMS:
            feedback_lines.append(
                f"- ... ({len(repair_feedback) - _MAX_PROMPT_REPAIR_ITEMS} additional feedback items omitted)"
            )
        parts.append(
            "REPAIR FEEDBACK FROM DETERMINISTIC PROOF / INDEPENDENT VERIFIER (fix ALL items below):\n"
            + "\n".join(feedback_lines)
            + "\nKeep repairs minimal and scoped to the approved plan and the concrete items above; avoid introducing "
            "new stateful caching/synchronization frameworks or unrelated refactors unless strictly required."
        )
    parts.append("Summarize your edits and test run concisely when finished.")
    return "\n\n".join(parts) + "\n"


def build_verifier_prompt(
    task: str,
    plan: CanonicalPlan,
    diff_summary: DiffSummary,
    proof_verdict: ProofVerdict,
    *,
    coverage_status: str = "ok",
    mutation_status: str = "ok",
    repair_round: int = 0,
    prior_findings: Sequence[str] = (),
) -> str:
    """Build a strictly read-only second-vendor Verifier/QA prompt with Surviving Mutant Map.

    On repair re-verification passes (``repair_round > 0``), diff-locks the review to prior
    blocking findings, regressions introduced by the repair, and remaining gap-map entries so
    verification converges cleanly instead of moving goalposts.
    """
    gaps_payload = [
        {
            "gap_id": g.gap_id,
            "kind": g.kind,
            "path": g.path,
            "blob_sha256": g.blob_sha256,
            "line": g.line,
            "detail": _truncate_prompt_text(g.detail, _MAX_PROMPT_DETAIL_CHARS),
        }
        for g in proof_verdict.gap_map.gaps
    ]
    diff_excerpt = diff_summary.unified_diff
    if len(diff_excerpt) > _MAX_VERIFIER_DIFF_CHARS:
        diff_excerpt = (
            diff_excerpt[:_MAX_VERIFIER_DIFF_CHARS] + "\n... [diff truncated; inspect repository files directly] ...\n"
        )
    parts = [
        "You are AutoCode's independent Verifier/QA (STRICTLY READ-ONLY).",
        "Do NOT create, modify, or delete any repository files.",
        f"TASK:\n{_task_context(task)}",
        f"APPROVED PLAN (r{plan.revision}):\n{plan.canonical_bytes().decode()}",
        "DETERMINISTIC PROOF SUMMARY:\n"
        + json.dumps(
            {
                "status": proof_verdict.status,
                "diff_kind": proof_verdict.diff_kind,
                "coverage_status": coverage_status,
                "mutation_status": mutation_status,
                "fail_to_pass_count": len(proof_verdict.fail_to_pass),
                "fail_to_pass": _bounded_prompt_list(
                    proof_verdict.fail_to_pass,
                    max_items=_MAX_PROMPT_TEST_IDS,
                    max_item_chars=_MAX_PROMPT_ITEM_CHARS,
                ),
                "pass_to_pass_count": len(proof_verdict.pass_to_pass),
                "pass_to_pass": _bounded_prompt_list(
                    proof_verdict.pass_to_pass,
                    max_items=_MAX_PROMPT_PASS_TO_PASS_IDS,
                    max_item_chars=_MAX_PROMPT_ITEM_CHARS,
                ),
                "superseded_matched_count": len(proof_verdict.superseded_matched),
                "superseded_matched": _bounded_prompt_list(
                    proof_verdict.superseded_matched,
                    max_items=_MAX_PROMPT_TEST_IDS,
                    max_item_chars=_MAX_PROMPT_ITEM_CHARS,
                ),
                "mutants_killed": proof_verdict.gap_map.killed_count,
                "mutants_survived": proof_verdict.gap_map.survived_count,
                "doc_files_count": len(proof_verdict.doc_files),
                "doc_files": _bounded_prompt_list(
                    proof_verdict.doc_files,
                    max_items=_MAX_PROMPT_DOC_FILES,
                    max_item_chars=_MAX_PROMPT_ITEM_CHARS,
                ),
                "notes_count": len(proof_verdict.notes),
                "notes": _bounded_prompt_list(
                    proof_verdict.notes,
                    max_items=_MAX_PROMPT_NOTES,
                    max_item_chars=_MAX_PROMPT_DETAIL_CHARS,
                ),
            },
            indent=2,
        ),
        "SURVIVING MUTANT & UNCOVERED HUNK GAP MAP (every gap below must either be waived with its EXACT "
        "(gap_id, blob_sha256, reason) if equivalent/non-blocking, OR produce a blocking finding with a concrete "
        "failing_input so Builder adds a test):\n" + json.dumps(gaps_payload, indent=2),
        f"GIT DIFF:\n{diff_excerpt}",
    ]
    if repair_round > 0:
        bounded_prior = _bounded_prompt_list(
            prior_findings,
            max_items=_MAX_PROMPT_REPAIR_ITEMS,
            max_item_chars=_MAX_PROMPT_REPAIR_ITEM_CHARS,
        )
        prior_lines = [f"- {item}" for item in bounded_prior]
        if len(prior_findings) > _MAX_PROMPT_REPAIR_ITEMS:
            prior_lines.append(
                f"- ... ({len(prior_findings) - _MAX_PROMPT_REPAIR_ITEMS} additional prior findings omitted; "
                f"total={len(prior_findings)})"
            )
        prior_block = "\n".join(prior_lines) if prior_lines else "- (See earlier proof/repair edits in the diff above.)"
        parts.append(
            f"REPAIR RE-VERIFICATION (ROUND {repair_round}) — DIFF-LOCKED CHECK:\n"
            "Builder has already applied fixes for the prior round's blocking findings below.\n"
            "Focus strictly on:\n"
            "  1. Verifying that EVERY prior blocking finding below is resolved.\n"
            "  2. Checking whether the repair edits introduced a genuine regression — an input that PASSED on the\n"
            "     baseline (or passed before this repair) and now FAILS because of the repair edits.\n"
            "  3. Resolving every remaining entry in the gap map: WAIVE (with exact (gap_id, blob_sha256, reason))\n"
            "     any surviving mutant or uncovered defensive/fallback/corner-case hunk that was NOT part of the\n"
            "     prior blocking findings and does NOT represent a regression or core acceptance-criterion failure.\n"
            "Do NOT move the goalposts by opening brand-new blocking findings on newly sampled surviving mutants,\n"
            "pre-existing baseline limitations, synthetic private-API/custom-subclass stress cases outside the\n"
            "approved plan, defensive reflection/type-system/signaling-NaN corners, or untouched code that already\n"
            "satisfies the approved plan.\n"
            f"PRIOR BLOCKING FINDINGS ({len(prior_findings)} total):\n{prior_block}"
        )
    parts.append(
        "INSTRUCTIONS:\n"
        "- Inspect the diff and repository files to verify every acceptance criterion and check for real bugs.\n"
        "- You run inside a strictly read-only sandbox where compiled toolchains (e.g., `go test`, `cargo test`,\n"
        "  compilers, build caches) may be blocked from creating temporary build directories. The\n"
        "  `DETERMINISTIC PROOF SUMMARY` above was already executed and machine-verified by AutoCode outside the\n"
        "  read-only sandbox on this exact workspace tree; NEVER block approval solely because your read-only\n"
        "  sandbox prevents running a compiler or test runner — base blocking findings strictly on concrete code,\n"
        "  contract, security, or test-coverage defects.\n"
        "- Check machine-readable artifacts against the consuming contract, including reserved fields. "
        "Passing candidate-authored checks alone cannot establish compatibility.\n"
        "- For review deliverables trace each blocking claim to an explicit requirement or concrete failure. "
        "Check the original source and subsequent answers for resolutions. Try to refute each blocker with a "
        "permitted interpretation of unspecified behavior. Reject a report that treats a possible "
        "implementation choice as inevitable without evidence. Block invented requirements "
        "and findings contradicted by the evidence. Separate unresolved questions from proven defects.\n"
        "- Grade strictly against the task, approved plan and declared types: reserve severity='blocking' for\n"
        "  concrete correctness, contract, security, data-loss, or missing acceptance-criterion failures under realistic\n"
        "  typed inputs. WAIVE (with exact (gap_id, blob_sha256, reason)) surviving mutants or uncovered hunks that only\n"
        "  exercise defensive/unreachable fallbacks, reflection/unexported-field/signaling-vs-quiet NaN bit corners,\n"
        "  or adversarial type-system/IEEE-754 extremes outside the plan (e.g., Fraction(2**53+1, 1), 2**55/1e308\n"
        "  extremes on standard float APIs, signaling NaN boxed in unexported `any` fields, or custom duplicate-key JSON\n"
        "  parsers when stdlib json.loads satisfies the plan); record optional hardening suggestions as severity='advisory'.\n"
        "- Do NOT raise severity='blocking' for pre-existing codebase limitations outside the approved plan (for example,\n"
        "  holding two stale/aliased proxy snapshots across mutations when the baseline proxy class has no cross-proxy\n"
        "  synchronization, or synthetic custom subclasses invoking internal/private APIs or cloning internal context\n"
        "  objects in ways unsupported by baseline). If a candidate input already fails or is unsupported for analogous\n"
        "  baseline constructs and is NOT required by the approved plan's acceptance criteria, record it as\n"
        "  severity='advisory' (and waive any associated defensive coverage/mutant gap) rather than blocking.\n"
        "- For doc/RFC files, verify factual accuracy against repository code without demanding code tests.\n"
        "- Set approved=true ONLY when there are zero blocking findings and every gap in the gap map is waived with exact (gap_id, blob_sha256).\n"
        "- Return ONLY valid JSON matching the attached schema."
    )
    return "\n\n".join(parts) + "\n"


def _require_bool(raw: Any, *, field_name: str, default: bool | None = None) -> bool:
    if raw is None and default is not None:
        return default
    if type(raw) is not bool:
        raise PlanError(f"{field_name} must be a JSON boolean, got {type(raw).__name__}")
    return raw


def _require_str_list(raw: Any, *, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PlanError(f"{field_name} must be a JSON array, got {type(raw).__name__}")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise PlanError(f"{field_name} entries must be strings, got {type(item).__name__}")
        if item.strip():
            out.append(item.strip())
    return tuple(out)


def _require_dict_list(raw: Any, *, field_name: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlanError(f"{field_name} must be a JSON array, got {type(raw).__name__}")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise PlanError(f"{field_name} entries must be JSON objects, got {type(item).__name__}")
        out.append(item)
    return out


def parse_architect_output(raw_text: str, *, revision: int) -> ArchitectOutcome:
    data = extract_json_object(raw_text, "Architect")
    status_raw = data.get("status")
    if not isinstance(status_raw, str) or status_raw.strip().lower() not in ("ready", "needs_input"):
        raise PlanError(f"Architect returned invalid status: {status_raw!r}")
    status_norm = status_raw.strip().lower()
    raw_questions = data.get("questions")
    if status_norm == "needs_input" and isinstance(raw_questions, list):
        for i, item in enumerate(raw_questions):
            if not isinstance(item, dict) or item.keys() - {"question", "options", "id"}:
                continue
            title, options = item.get("question"), item.get("options", [])
            if not isinstance(title, str) or not title.strip() or not isinstance(options, list):
                continue
            if "id" in item and not isinstance(item["id"], str):
                continue
            choices = []
            for option in options:
                if isinstance(option, str) and option.strip():
                    choices.append(option.strip())
                elif (
                    isinstance(option, dict)
                    and option
                    and all(isinstance(value, str) and value.strip() for value in option.values())
                ):
                    choices.append(json.dumps(option, ensure_ascii=False))
                else:
                    raise PlanError("Invalid Architect.questions option")
            prefix = f"{item['id']}: " if item.get("id") else ""
            raw_questions[i] = prefix + title.strip() + "".join(f"\n- {choice}" for choice in choices)
    questions = _require_str_list(raw_questions, field_name="Architect.questions")
    if questions and status_norm == "ready":
        raise PlanError("A ready plan cannot have unanswered questions. Use needs_input for open requirements.")
    if status_norm == "needs_input":
        if not questions:
            raise PlanError("Architect returned status='needs_input' without any questions")
        return ArchitectOutcome(status="needs_input", questions=questions, plan=None)
    raw_plan = data.get("plan")
    if not isinstance(raw_plan, dict):
        raise PlanError("Architect returned status='ready' without a plan object")
    raw_milestones = _require_dict_list(raw_plan.get("milestones"), field_name="Architect.plan.milestones")
    milestones = tuple(
        PlanMilestone(
            id=str(m.get("id") or f"M{idx}").strip(),
            title=str(m.get("title") or "").strip(),
            description=str(m.get("description") or "").strip(),
            acceptance_criteria=_require_str_list(
                m.get("acceptance_criteria"), field_name=f"milestone[{idx}].acceptance_criteria"
            ),
            advisory_paths=_require_str_list(m.get("advisory_paths"), field_name=f"milestone[{idx}].advisory_paths"),
            guard_only=_require_bool(m.get("guard_only"), field_name=f"milestone[{idx}].guard_only", default=False),
        )
        for idx, m in enumerate(raw_milestones, start=1)
    )
    raw_guards = _require_dict_list(raw_plan.get("guards"), field_name="Architect.plan.guards")
    guards = tuple(
        GuardSpec(
            criterion_id=str(g.get("criterion_id") or "").strip(),
            test_name=str(g.get("test_name") or "").strip() or None,
            command=str(g.get("command") or "").strip() or None,
        )
        for g in raw_guards
    )
    raw_supersedes = _require_dict_list(raw_plan.get("supersedes"), field_name="Architect.plan.supersedes")
    supersedes = tuple(
        SupersedesSpec(
            criterion_id=str(s.get("criterion_id") or "").strip(),
            file=str(s.get("file") or "").strip(),
            test=str(s.get("test") or "").strip(),
            reason=str(s.get("reason") or "").strip(),
        )
        for s in raw_supersedes
        if str(s.get("file") or "").strip() and str(s.get("test") or "").strip()
    )
    plan = CanonicalPlan(
        revision=revision,
        summary=str(raw_plan.get("summary") or "").strip(),
        milestones=milestones,
        guards=guards,
        supersedes=supersedes,
        assumptions=_require_str_list(raw_plan.get("assumptions"), field_name="Architect.plan.assumptions"),
        constraints=_require_str_list(raw_plan.get("constraints"), field_name="Architect.plan.constraints"),
        exclusions=_require_str_list(raw_plan.get("exclusions"), field_name="Architect.plan.exclusions"),
        guard_only=_require_bool(raw_plan.get("guard_only"), field_name="Architect.plan.guard_only", default=False),
        allow_import_seam=_require_bool(
            raw_plan.get("allow_import_seam"), field_name="Architect.plan.allow_import_seam", default=True
        ),
    )
    plan.validate()
    for guard in plan.guards:
        if guard.command and guard.command.startswith("check: run "):
            raise PlanError("Guard command must be raw shell. Use the check: run prefix only in acceptance criteria.")
        if guard.test_name and re.match(r"cd\s+.+?\s*&&\s*\S", guard.test_name):
            raise PlanError(f"Put the shell command in guard {guard.criterion_id!r}'s command field, not test_name")
    for milestone in plan.milestones:
        for criterion in milestone.acceptance_criteria:
            if re.match(r"(?i)^(?:AC[- ]?)?\d+[.:)]\s*check: run\s", criterion):
                raise PlanError("Start executable criteria with 'check: run ' without a label")
    if any(command.startswith("`") for command in plan.acceptance_commands()):
        raise PlanError("Write check: run commands as plain shell without Markdown or trailing explanations")
    return ArchitectOutcome(status="ready", questions=(), plan=plan)


def parse_plan_review_output(
    raw_text: str,
    *,
    round_number: int,
    backend: str = "",
    model: str = "",
) -> PlanReviewVerdict:
    data = extract_json_object(raw_text, "Plan Reviewer")
    approved_raw = _require_bool(data.get("approved"), field_name="Plan Reviewer.approved")
    raw_concerns = _require_dict_list(data.get("concerns"), field_name="Plan Reviewer.concerns")
    concerns: list[ReviewConcern] = []
    for idx, item in enumerate(raw_concerns, start=1):
        sev_raw = str(item.get("severity") or "blocking").strip().lower()
        if sev_raw not in ("blocking", "advisory"):
            raise PlanError(f"Plan Reviewer concern[{idx}] has invalid severity {sev_raw!r}")
        sev: ConcernSeverity = "advisory" if sev_raw == "advisory" else "blocking"
        summary = str(item.get("summary") or "").strip()
        if not summary:
            raise PlanError(f"Plan Reviewer concern[{idx}] is missing summary")
        concerns.append(
            ReviewConcern(
                id=str(item.get("id") or f"C{idx}").strip(),
                severity=sev,
                summary=summary,
                file_ref=str(item.get("file_ref") or "").strip(),
                requested_change=str(item.get("requested_change") or "").strip(),
            )
        )
    has_blocking = any(c.severity == "blocking" for c in concerns)
    approved = approved_raw and not has_blocking
    return PlanReviewVerdict(
        round_number=round_number,
        approved=approved,
        summary=str(data.get("summary") or "").strip(),
        concerns=tuple(concerns),
        reviewer_backend=backend,
        reviewer_model=model,
    )


def parse_verifier_output(
    raw_text: str,
    *,
    backend: str = "",
    model: str = "",
) -> VerifierOutcome:
    data = extract_json_object(raw_text, "Verifier/QA")
    approved_raw = _require_bool(data.get("approved"), field_name="Verifier/QA.approved")
    raw_findings = _require_dict_list(data.get("findings"), field_name="Verifier/QA.findings")
    findings: list[VerifierFinding] = []
    for idx, item in enumerate(raw_findings, start=1):
        sev_raw = str(item.get("severity") or "blocking").strip().lower()
        if sev_raw not in ("blocking", "advisory"):
            raise PlanError(f"Verifier/QA finding[{idx}] has invalid severity {sev_raw!r}")
        sev: ConcernSeverity = "advisory" if sev_raw == "advisory" else "blocking"
        detail = str(item.get("detail") or "").strip()
        if not detail:
            raise PlanError(f"Verifier/QA finding[{idx}] is missing detail")
        raw_line = item.get("line")
        line_num = int(raw_line) if isinstance(raw_line, int) and type(raw_line) is not bool and raw_line >= 0 else 0
        findings.append(
            VerifierFinding(
                id=str(item.get("id") or f"F{idx}").strip(),
                severity=sev,
                path=str(item.get("path") or "").strip(),
                line=line_num,
                detail=detail,
                failing_input=str(item.get("failing_input") or "").strip(),
            )
        )
    raw_waivers = _require_dict_list(data.get("gap_waivers"), field_name="Verifier/QA.gap_waivers")
    waivers: list[GapWaiver] = []
    for idx, w in enumerate(raw_waivers, start=1):
        gid = str(w.get("gap_id") or "").strip()
        sha = str(w.get("blob_sha256") or "").strip().lower()
        reason = str(w.get("reason") or "").strip()
        if not gid or not reason:
            raise PlanError(f"Verifier/QA gap_waivers[{idx}] requires non-empty gap_id and reason")
        waivers.append(GapWaiver(gap_id=gid, blob_sha256=sha, reason=reason))
    has_blocking = any(f.severity == "blocking" for f in findings)
    approved = approved_raw and not has_blocking
    return VerifierOutcome(
        approved=approved,
        summary=str(data.get("summary") or "").strip(),
        findings=tuple(findings),
        gap_waivers=tuple(waivers),
        verifier_backend=backend,
        verifier_model=model,
    )
