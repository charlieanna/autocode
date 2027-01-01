"""Read-only pre-submit report validation CLI (`autocode report-check`, #3344)."""

from __future__ import annotations

import argparse
import copy
import json
import re
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import (
        autocode_acceptance_test_repair as acceptance_test_repair,
    )
    from . import (
        autocode_acceptance_tests as acceptance_tests,
    )
    from . import autocode_adaptive_planning as adaptive
    from . import autocode_auto_lane as auto_lane
    from . import (
        autocode_brief_obligations as brief_obligations,
    )
    from . import autocode_changed_code_review as changed_code_review
    from . import (
        autocode_check_refs as check_refs,
    )
    from . import autocode_checkpoint_shape as checkpoint_shape
    from . import (
        autocode_claim_evidence as claim_evidence,
    )
    from . import (
        autocode_code_citations as code_citations,
    )
    from . import autocode_completion_continuity as completion_continuity
    from . import autocode_criteria_wording as criteria_wording
    from . import autocode_discussion_scope as discussion_scope
    from . import autocode_event_matching as event_matching
    from . import autocode_expected_exit_conflicts as expected_exit
    from . import autocode_fail_first as fail_first
    from . import autocode_fast_lane as fast_lane
    from . import autocode_git_delivery_policy as git_delivery_policy
    from . import autocode_plan_retention as retention
    from . import autocode_plan_revision_reference as revision_reference
    from . import (
        autocode_planning_faults as planning_faults,
    )
    from . import (
        autocode_planning_graph as planning_graph,
    )
    from . import autocode_progressive_plan as progressive_plan
    from . import autocode_progressive_state as progressive_state
    from . import autocode_receipt_auth as receipt_auth
    from . import (
        autocode_requirement_coverage as requirement_coverage,
    )
    from . import (
        autocode_requirement_cues as requirement_cues,
    )
    from . import (
        autocode_requirement_quotes as requirement_quotes,
    )
    from . import (
        autocode_requirements_faults as requirements_faults,
    )
    from . import (
        autocode_requirements_report as requirements_report,
    )
    from . import autocode_review_only as review_only
    from . import (
        autocode_source_scope as source_scope,
    )
    from . import (
        autocode_source_trace as source_trace,
    )
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_test_cases as test_cases
    from . import autocode_tester_probes as tester_probes
    from . import autocode_unverified as unverified
    from . import (
        autocode_util as util,
    )
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_acceptance_test_repair as acceptance_test_repair
    import autocode_acceptance_tests as acceptance_tests
    import autocode_adaptive_planning as adaptive
    import autocode_auto_lane as auto_lane
    import autocode_brief_obligations as brief_obligations
    import autocode_changed_code_review as changed_code_review
    import autocode_check_refs as check_refs
    import autocode_checkpoint_shape as checkpoint_shape
    import autocode_claim_evidence as claim_evidence
    import autocode_code_citations as code_citations
    import autocode_completion_continuity as completion_continuity
    import autocode_criteria_wording as criteria_wording
    import autocode_discussion_scope as discussion_scope
    import autocode_event_matching as event_matching
    import autocode_expected_exit_conflicts as expected_exit
    import autocode_fail_first as fail_first
    import autocode_fast_lane as fast_lane
    import autocode_git_delivery_policy as git_delivery_policy
    import autocode_plan_retention as retention
    import autocode_plan_revision_reference as revision_reference
    import autocode_planning_faults as planning_faults
    import autocode_planning_graph as planning_graph
    import autocode_progressive_plan as progressive_plan
    import autocode_progressive_state as progressive_state
    import autocode_receipt_auth as receipt_auth
    import autocode_requirement_coverage as requirement_coverage
    import autocode_requirement_cues as requirement_cues
    import autocode_requirement_quotes as requirement_quotes
    import autocode_requirements_faults as requirements_faults
    import autocode_requirements_report as requirements_report
    import autocode_review_only as review_only
    import autocode_source_scope as source_scope
    import autocode_source_trace as source_trace
    import autocode_superseded_tests as superseded_tests
    import autocode_test_cases as test_cases
    import autocode_tester_probes as tester_probes
    import autocode_unverified as unverified
    import autocode_util as util
    import autocode_verification_plan as verification_plan

SPEC_VERSION = 1
_PLANNING_STAGES = ("draft_plan", "revise_plan", "finalize_plan")
_VALIDATOR_STAGES = (
    "tester",
    "review_completion",
    "review_checkpoint",
    "judge_acceptance",
    "verify_build",
)
_CHECK_REF_RE = re.compile(r"\bcheck:(\d+)\b")
_EVIDENCE_JSON_RE = re.compile(r"(?<![A-Za-z0-9_./-])(?:\./)?(\.autocode/evidence/[A-Za-z0-9_./-]+\.json)\b")
_AUTOCODE_DIR_RE = re.compile(r"(?:^|[\s'\"=:/])\.autocode(?:/|$|[\s'\"])")


def _conversation_schema(schema: dict[str, Any]) -> bool:
    """A saved-message reply is a different report contract from its role's report.

    Read the actual identity-bound wire schema, including routed variants. A
    full Requirements report may also have assistant_reply; that alone does
    not make it a conversation. No provider-specific schema annotation is needed.
    """
    properties, required = schema.get("properties") or {}, schema.get("required") or []
    return (
        schema.get("type") == "object"
        and schema.get("additionalProperties") is False
        and all(key in properties and key in required for key in ("message_id", "intent", "assistant_reply"))
        and any(key in properties and key in required for key in ("gate_token", "contract_token"))
    )


def build_spec(
    *,
    stage: str,
    workspace: Path,
    schema: dict[str, Any],
    state: RunState | None = None,
    events_path: Path | None = None,
) -> dict[str, Any]:
    """Build a public, self-contained report-check specification from schema and public cues."""
    spec: dict[str, Any] = {
        "version": SPEC_VERSION,
        "stage": stage,
        "workspace": str(workspace),
        "schema": schema,
    }
    if state is None or _conversation_schema(schema):
        return spec
    if stage == "builder" and review_only.enabled(state) and (cases := review_only.evidence.expected(state)):
        spec["review_evidence"] = cases
    if stage in acceptance_test_repair.ALL_STAGES:
        spec["covered_acceptance_cases"] = sorted(acceptance_tests.covered(state))
    if stage in claim_evidence.CLAIM_STAGES:
        # The claim judge's inputs (#3904, #3947): admission reads the same context from the run.
        spec[claim_evidence.SPEC_KEY] = claim_evidence.context(
            state, workspace, record={"events": str(events_path)} if events_path else None
        )
    if stage in ("tester", "review_checkpoint"):
        # Design or visual evidence verifies citations besides checks and receipts (autocode_design_coverage).
        settings = state.get("settings") or {}
        spec["design_evidence"] = bool(settings.get("design_manifest") or settings.get("figma_file"))
        try:
            source_revision = source_scope.snapshot(workspace, state)["revision"]
        except (OSError, ValueError, RuntimeError, util.Paused):
            source_revision = (state.get("implementation") or {}).get("source_revision") or (
                state.get("source_snapshot") or {}
            ).get("revision")
        spec["current_proof_available"] = bool(
            changed_code_review.proof_path(state.get("regression_proof"), source_revision)
        )
        # The approved required commands, so a PASS criterion citing only them is refused here as the runner
        # refuses it (autocode_tester_probes), on either Tester route.
        try:
            context = progressive_state.context(state)
            spec["approved_commands"] = verification_plan.approved_commands(state, progressive_context=context)
        except ValueError:
            spec["approved_commands"] = []
        contract_criteria = ((state.get("goal_contract") or {}).get("body") or {}).get("acceptance_criteria") or []
        spec["validator_criterion_ids"] = [
            c["id"] for c in state.get("acceptance_criteria") or [] if isinstance(c, dict) and c.get("id")
        ]
        spec["human_criterion_ids"] = [
            c["id"] for c in contract_criteria if isinstance(c, dict) and c.get("human_review")
        ]
    if stage in criteria_wording.STAGES and state.get("acceptance_criteria"):
        # The approved wording each criterion a decision repeats must keep, as the runner requires.
        spec["approved_criteria"] = util.criteria_definition(state["acceptance_criteria"])
    if stage in (*_PLANNING_STAGES, *criteria_wording.STAGES):
        handoff_reqs = ((state.get("requirements_handoff") or {}).get("report") or {}).get("requirements") or []
        run_reqs = [
            {"id": str(row["id"]), "text": str(row["text"])}
            for row in [*handoff_reqs, *adaptive.feedback_requirements(state)]
            if isinstance(row, dict) and str(row.get("id") or "").strip() and str(row.get("text") or "").strip()
        ]
        if run_reqs:
            spec["run_requirements"] = run_reqs
    if stage in ("review_completion", "review_checkpoint"):
        continuity = completion_continuity.prior_review_context(state)
        if continuity:
            spec[completion_continuity.SPEC_KEY] = continuity
    if stage == "requirements_gather":
        spec["source_texts"] = requirement_cues.source_texts(state)
        spec["coverage_checklist"] = requirement_cues.coverage_checklist(state)
        spec[requirements_faults.SPEC_KEY] = requirements_faults.context(state)
    elif stage in _PLANNING_STAGES:
        spec["sources"] = brief_obligations.sources(state)
        # The run's coordination, which decides whether a bug fix's guard-only checkpoint is coverage (#3962).
        spec[fail_first.SPEC_KEY] = {"coordinated": fail_first.coordinated(state)}
        spec["read_only_discussion"] = discussion_scope.is_read_only_discussion(state)
        spec["workflow_kind"] = (state.get("workflow") or {}).get("kind")
        spec["review_only"] = review_only.enabled(state)
        if cases := review_only.evidence.required_cases(state):
            spec["review_cases"] = cases
        spec["workflow_mode"] = ((state.get("settings") or {}).get("workflow") or {}).get("mode")
        # Shared decidable planning admission checks projected before submit (#4308).
        spec[planning_faults.SPEC_KEY] = planning_faults.context(state, stage)
        spec["active_source_ids"] = [row["id"] for row in source_trace._turn_scoped(state, spec["sources"])]
        if stage == "draft_plan" and (fast_lane.enabled(state) or auto_lane.enabled(state)):
            spec["check_strict_source_trace"] = True
        if stage == "draft_plan" and adaptive.feedback_requirements(state):
            spec["feedback_revision"] = True
        spec["progressive_enabled"] = progressive_state.enabled(state)
        if candidate := progressive_state.view(state).get("candidate"):
            with_disc = progressive_plan.disclosure(
                candidate["proposal"], candidate["criteria"], limits=candidate["limits"]
            )
            spec["progressive_candidate_disclosure"] = with_disc
        contract = state.get("goal_contract")
        if isinstance(contract, dict):
            spec["retained_contract"] = copy.deepcopy(
                {key: contract[key] for key in ("task_id", "revision", "hash", "body") if key in contract}
            )
            spec["retained_requirement_trace"] = retention.validated_trace(state)
        if stage in ("revise_plan", "finalize_plan"):
            planning_state = state.get("planning") or {}
            review_report = ((planning_state.get("reports") or {}).get("review_plan") or {}).get("report") or {}
            concerns = review_report.get("concerns") or []
            spec["concern_ids"] = [
                str(row.get("id") or "")
                for row in concerns
                if isinstance(row, dict) and str(row.get("id") or "").strip()
            ]
    return spec


def _check_requirements_gather(data: dict[str, Any], spec: dict[str, Any], errors: list[str]) -> None:
    errors.extend(review_only.evidence.inventory_problems(data))
    sources = [str(text) for text in (spec.get("source_texts") or []) if str(text)]
    checklist = [str(item) for item in (spec.get("coverage_checklist") or [])]
    rows = data.get("requirements") or []
    if not isinstance(rows, list):
        return
    context = spec.get(requirements_faults.SPEC_KEY)
    if isinstance(context, dict):
        # Admission's own decisions (#3865): audit refs, cited files and lines, quotes. The workspace-only
        # citation check demands no read evidence, and a pinned catalog/... ref is left to admission.
        errors.extend(
            requirements_faults.faults(
                data,
                context,
                cite=lambda ref, field: code_citations.citation_problem(context.get("workspace") or "", ref, field),
                catalog_ok=lambda ref: True,
            )
        )
    elif sources:  # an older spec carries only the quote inputs
        errors.extend(requirement_quotes.problems(rows, sources, checklist, inherited=False))
    if not (sources and checklist):
        return
    verified_quotes, bad_rows = requirement_quotes.grounded(rows, sources, checklist)
    if not bad_rows:
        ignored = [str(item) for item in (data.get("ignored_statements") or [])]
        missing = requirement_coverage.missing_sentences(checklist, verified_quotes, ignored)
        if missing:
            preview = "; ".join(repr(str(item)[:80]) for item in missing[:5])
            errors.append(
                f"Coverage checklist still has {len(missing)} unaddressed item(s): {preview}. "
                "Quote each in requirements or list it in ignored_statements."
            )


def _check_revise_responses(data: dict[str, Any], concern_ids: list[str], errors: list[str]) -> None:
    rows = data.get("responses") or []
    if not isinstance(rows, list):
        return
    expected = set(concern_ids)
    seen: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("concern_id") or "")
        for key, val in row.items():
            if isinstance(val, str) and not val.strip():
                errors.append(f"Response field {key!r} for concern {cid or '?'} cannot be blank")
        if not [ref for ref in (row.get("evidence_refs") or []) if str(ref).strip()]:
            errors.append(f"Planner response for concern {cid or '?'} must cite investigated evidence in evidence_refs")
        if cid in expected:
            seen.append(cid)
    if expected and (len(seen) != len(set(seen)) or set(seen) != expected):
        missing = sorted(expected - set(seen))
        dupes = sorted({cid for cid in seen if seen.count(cid) > 1})
        parts = []
        if missing:
            parts.append(f"missing: {', '.join(missing)}")
        if dupes:
            parts.append(f"duplicate: {', '.join(dupes)}")
        errors.append("Plan revision responses must answer each review concern once (" + "; ".join(parts) + ")")


def _check_finalize_decisions(
    data: dict[str, Any], contract: dict[str, Any] | None, concern_ids: list[str], errors: list[str]
) -> None:
    rows = data.get("decisions")
    if not isinstance(rows, list):
        return
    expected = set(concern_ids)
    matched = [
        row for row in rows if isinstance(row, dict) and (not expected or str(row.get("concern_id") or "") in expected)
    ]
    seen: list[str] = []
    for row in matched:
        cid = str(row.get("concern_id") or "")
        for key, val in row.items():
            if isinstance(val, str) and not val.strip():
                errors.append(f"Decision field {key!r} for concern {cid or '?'} cannot be blank")
        if cid in expected:
            seen.append(cid)
    if expected and (len(seen) != len(set(seen)) or set(seen) != expected):
        errors.append("Every plan-review concern needs exactly one response/decision using its ID")
    unresolved = [row for row in matched if not row.get("resolved")]
    questions = contract.get("open_blocking_questions") if isinstance(contract, dict) else None
    if unresolved and not questions:
        errors.append("Unresolved planning decisions must return to the user as blocking questions")


def _active_sources(spec: dict[str, Any], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reconstruct the runner's recorded scope, retaining all sources for citation authentication."""
    if "active_source_ids" not in spec:
        return records  # Older public specs retain conservative full-inventory checks.
    identities = spec["active_source_ids"]
    known = [row.get("id") for row in records]
    if (
        not isinstance(identities, list)
        or any(not isinstance(value, str) or not value.strip() for value in [*identities, *known])
        or len(set(identities)) != len(identities)
        or len(set(known)) != len(known)
        or not set(identities) <= set(known)
    ):
        raise ValueError("Report-check active_source_ids must name unique, unambiguous source inventory IDs")
    by_id = {row["id"]: row for row in records}
    return [by_id[identity] for identity in identities]


def _check_planning(stage: str, data: dict[str, Any], spec: dict[str, Any], errors: list[str]) -> None:
    saved = spec.get("retained_contract") or {}
    if not isinstance(saved, dict):
        errors.append("Report-check retained contract context must be an object")
        return
    # This is public plan context in the supplied spec, never a private-state read.
    context: RunState = {"goal_contract": {**saved, "origin": "report_check"}}
    trace = spec.get("retained_requirement_trace")
    if isinstance(trace, list):
        context["planning"] = {
            "reports": {"report_check": {"report": {"contract": saved.get("body"), "requirement_trace": trace}}}
        }
    records = [row for row in (spec.get("sources") or []) if isinstance(row, dict)]
    try:
        active_sources = _active_sources(spec, records)
        data = revision_reference.normalize_nullable_reference(data, spec.get("schema") or {})
        data = retention.expand(context, stage, data, feedback_revision=bool(spec.get("feedback_revision")))
    except ValueError as exc:
        errors.append(str(exc))
        return
    contract = data.get("contract")
    if isinstance(contract, dict):
        contract = json.loads(json.dumps(contract))
        if "initial_task" in contract and not isinstance(contract["initial_task"], dict):
            errors.append("Plan initial_task must be an object after reference expansion")
            return
        criteria = contract.get("acceptance_criteria")
        if criteria is not None and (
            not isinstance(criteria, list) or any(not isinstance(row, dict) for row in criteria)
        ):
            errors.append("Plan acceptance_criteria must contain criterion objects after reference expansion")
            return
        if spec.get("review_cases") and not contract.get("open_blocking_questions"):
            errors.extend(review_only.evidence.plan_problems(criteria or [], spec["review_cases"]))
        if records:
            source_trace.resolve_sentence_ids(contract, records)
            try:
                source_trace.check_citations(contract, records)
            except ValueError as exc:
                errors.append(str(exc))
            if (stage == "finalize_plan" or (stage == "draft_plan" and spec.get("check_strict_source_trace"))) and any(
                row.get("sources") for row in (contract.get("acceptance_criteria") or []) if isinstance(row, dict)
            ):
                try:
                    source_trace.check_ready(
                        contract,
                        records,
                        source_trace.DEFAULT_TRACE,
                        coverage_records=active_sources,
                    )
                except ValueError as exc:
                    errors.append(str(exc))
        if contract.get("milestones"):
            try:
                planning_graph.derive(contract)
            except ValueError as exc:
                errors.append(str(exc))
        # install_draft's refusal of a bug-fix milestone the regression proof can never accept (#3962).
        fail_first_context = spec.get(fail_first.SPEC_KEY)
        if isinstance(fail_first_context, dict) and (
            refused := fail_first.report_refusal(contract, coordinated_run=bool(fail_first_context.get("coordinated")))
        ):
            errors.append(refused)
        # The plan-contract listing rules a finished draft can catch pre-submit (#4220, #4240): the same refusals
        # validate_body raises at install, projected as pure functions of the contract and workspace.
        if refused := source_scope.path_refusal(contract):
            errors.append(refused)
        if refused := discussion_scope.empty_change_set_refusal(
            contract, read_only=bool(spec.get("read_only_discussion"))
        ):
            errors.append(refused)
        if refused := git_delivery_policy.delivery_refusal(
            contract,
            workflow_kind=spec.get("workflow_kind"),
            review_only=bool(spec.get("review_only")),
            read_only_discussion=bool(spec.get("read_only_discussion")),
            workflow_mode=spec.get("workflow_mode"),
        ):
            errors.append(refused)
        if refused := superseded_tests.superseded_twice(contract.get("acceptance_criteria")):
            errors.append(refused)
        if refused := superseded_tests.kept_and_replaced(contract.get("acceptance_criteria")):
            errors.append(refused)
        if refused := verification_plan.scaffolding_refusal(spec.get("workspace") or "", contract):
            errors.append(refused)
        if refused := expected_exit.refusal(*expected_exit.contract_rows(contract)):
            errors.append(refused)
        if not isinstance(spec.get(planning_faults.SPEC_KEY), dict):
            try:
                verification_plan.refuse_worktree_git_inventory(contract)
            except ValueError as exc:
                errors.append(str(exc))
        first = contract.get("initial_task")
        entries = first.get("acceptance_criteria") if isinstance(first, dict) else None
        if isinstance(entries, list) and criteria_wording.unknown(entries, contract.get("acceptance_criteria")):
            errors.append(
                criteria_wording.refusal("initial_task.acceptance_criteria", entries, contract["acceptance_criteria"])
            )
        req_entries = first.get("requirements") if isinstance(first, dict) else None
        if isinstance(req_entries, list) and criteria_wording.bare_requirement_ids(
            req_entries, spec.get("run_requirements")
        ):
            errors.append(
                criteria_wording.requirement_refusal("initial_task.requirements", req_entries, spec["run_requirements"])
            )
        contract, _ = criteria_wording.expand_initial_task_requirements(contract, spec.get("run_requirements"))
        if "progressive_proposal" in data:
            proposal = data.get("progressive_proposal")
            prior_disc = spec.get("progressive_candidate_disclosure") or {}
            check_body = copy.deepcopy(contract)
            if isinstance(prior_disc, dict):
                for field in ("constraints", "technical_approach"):
                    check_body[field] = [
                        line for line in (check_body.get(field) or []) if line not in (prior_disc.get(field) or [])
                    ]
            prefixes = (
                progressive_plan.DISCLOSURE_DELEGATION,
                progressive_plan.DISCLOSURE_SLICE,
                progressive_plan.DISCLOSURE_OUTSTANDING,
            )
            shown = [
                line
                for field in ("constraints", "technical_approach")
                for line in (check_body.get(field) or [])
                if isinstance(line, str) and line.startswith(prefixes)
            ]
            if not spec.get("progressive_enabled"):
                proposal, _ = progressive_plan.normalize_ordinary_plan(proposal)
            if not progressive_plan.declares(proposal):
                if shown:
                    errors.append(
                        "the plan card carries progressive disclosure without a progressive_proposal; "
                        "only the runner's generated disclosure may delegate"
                    )
            elif not spec.get("progressive_enabled"):
                cids = [
                    str(row.get("id") or "")
                    for row in (check_body.get("acceptance_criteria") or [])
                    if isinstance(row, dict)
                ]
                try:
                    progressive_plan.validate_proposal(proposal, cids, initial=True)
                    verification_plan.refuse_new_plan(progressive_plan.check_rows(proposal))
                    if isinstance(proposal, dict):
                        progressive_state.validate_product_paths(check_body, proposal)
                        progressive_state.product_checklist(
                            check_body, [chk for srow in proposal["slices"] for chk in srow["checks"]]
                        )
                except ValueError as exc:
                    if str(exc) not in errors:
                        errors.append(str(exc))
    workspace = str(spec.get("workspace") or "")
    if workspace and stage in ("draft_plan", "revise_plan") and isinstance(data.get("code_refs"), list):
        for ref in data["code_refs"]:
            if (problem := code_citations.citation_problem(workspace, str(ref), "code_refs")) and problem not in errors:
                errors.append(problem)
    if isinstance(pf_ctx := spec.get(planning_faults.SPEC_KEY), dict):
        for err in planning_faults.faults(stage, data, contract if isinstance(contract, dict) else None, pf_ctx):
            if err not in errors:
                errors.append(err)
    if stage == "revise_plan":
        concern_ids = [str(cid) for cid in (spec.get("concern_ids") or []) if str(cid).strip()]
        _check_revise_responses(data, concern_ids, errors)
    elif stage == "finalize_plan":
        concern_ids = [str(cid) for cid in (spec.get("concern_ids") or []) if str(cid).strip()]
        _check_finalize_decisions(data, contract if isinstance(contract, dict) else None, concern_ids, errors)


def _iter_evidence_strings(data: Any) -> list[str]:
    found: list[str] = []
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "evidence_refs" and isinstance(value, list):
                found.extend(str(item) for item in value if isinstance(item, str))
            elif key in ("evidence", "e2e_evidence") and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_iter_evidence_strings(value))
    elif isinstance(data, list):
        for item in data:
            found.extend(_iter_evidence_strings(item))
    return found


def _testing_report(stage: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """The report a stage's testing gates read: a combined review's ``validation`` (the runner splits it out
    as the Tester's report), the whole report for every other stage. None when a combined review has none."""
    if stage == "review_checkpoint":
        validation = data.get("validation")
        return validation if isinstance(validation, dict) else None
    return data


def _references_autocode_dir(command: str, workspace: Path) -> bool:
    words = event_matching._plain_words(command)
    if (
        words
        and "--" in words
        and (
            (Path(words[0]).name == "autocode" and words[1:2] == ["capture"])
            or (len(words) > 2 and Path(words[1]).name == "autocode.py" and words[2] == "capture")
        )
    ):
        command = shlex.join(words[words.index("--") + 1 :])
    scrubbed = command
    if str(workspace):
        for root in (str(workspace.resolve()), str(workspace)):
            if root and root != ".":
                scrubbed = scrubbed.replace(root.rstrip("/"), "<WORKSPACE>")
    return bool(_AUTOCODE_DIR_RE.search(scrubbed))


def _hydrate_validator_checks(checks: list[Any], workspace: Path, errors: list[str], attempt) -> list[Any]:
    hydrated: list[Any] = []
    outputs = None
    has_workspace = bool(str(workspace))
    autocode_root = (workspace / ".autocode").resolve() if has_workspace else None
    for pos, raw in enumerate(checks, 1):
        if not isinstance(raw, dict):
            hydrated.append(raw)
            continue
        check = dict(raw)
        if "evidence_ref" in check:
            ref = check.get("evidence_ref")
            if not isinstance(ref, str) or not ref.strip():
                errors.append(f"Check {pos}: evidence_ref must be 'event:' or an autocode capture JSON receipt")
            elif not ref.startswith("event:") and has_workspace and autocode_root is not None:
                path = Path(ref) if Path(ref).is_absolute() else workspace / ref
                if not path.resolve().is_relative_to(autocode_root):
                    errors.append(
                        f"Check {pos} ({ref!r}): executed check receipt must be captured under project .autocode"
                    )
                else:
                    try:
                        receipt = json.loads(path.read_text(encoding="utf-8"))
                    except OSError as exc:
                        errors.append(
                            f"Check {pos} ({ref!r}): cannot read check receipt {path}: {exc}. "
                            "Cite 'event:' or an autocode capture JSON receipt."
                        )
                    except (UnicodeDecodeError, ValueError) as exc:
                        errors.append(
                            f"Check {pos} ({ref!r}): {ref} is not an autocode capture JSON receipt ({exc}); "
                            "checks requires 'event:' or an autocode capture JSON receipt, not a .log file."
                        )
                    else:
                        if not isinstance(receipt, dict):
                            errors.append(
                                f"Check {pos} ({ref!r}): {ref} is not a JSON object capture receipt; "
                                "checks requires 'event:' or an autocode capture JSON receipt."
                            )
                        else:
                            # A live log may still be incomplete. Only an observed failure needs a rerun.
                            stdin = ""
                            if attempt.get("events") and attempt.get("output_mode") != "report_file":
                                try:
                                    if outputs is None:
                                        outputs = claim_evidence.capture_events(attempt)
                                    stdin = receipt_auth.event_input(receipt, path, workspace, outputs) or ""
                                except receipt_auth.CaptureExecutionRequired as error:
                                    errors.append(f"Check {pos} ({ref}): {error}")
                                except OSError:
                                    outputs = []
                            argv = receipt.get("command")
                            if (
                                check.get("command") is None
                                and isinstance(argv, list)
                                and argv
                                and all(isinstance(word, str) for word in argv)
                            ):
                                check["command"] = shlex.join(argv) + stdin
                            rec_exit = receipt.get("exit_code")
                            if type(rec_exit) is int:
                                if check.get("exit_code") is None:
                                    check["exit_code"] = rec_exit
                                elif check.get("exit_code") != rec_exit:
                                    errors.append(
                                        f"Check {pos} ({ref!r}) reports exit_code {check['exit_code']} "
                                        f"but receipt recorded {rec_exit}"
                                    )
        if isinstance(check.get("command"), str):
            captured = event_matching.capture_invocation(check["command"])
            if captured:
                check["command"] = shlex.join(captured[1])
        hydrated.append(check)
    return hydrated


def _check_validator(
    data: dict[str, Any], workspace: Path, errors: list[str], *, replay_stage: bool = True, attempt=None
) -> None:
    raw_checks = data.get("checks")
    checks: list[Any] = raw_checks if isinstance(raw_checks, list) else []
    hydrated = _hydrate_validator_checks(checks, workspace, errors, attempt or {})
    verdict_or_status = data.get("verdict") or data.get("status")
    passing_claim = verdict_or_status == "PASS"
    evidence_strings = _iter_evidence_strings(data)
    for text in evidence_strings:
        for match in _CHECK_REF_RE.finditer(text):
            index = int(match.group(1))
            if index < 1 or index > len(hydrated):
                errors.append(f"Evidence check:{index} names no listed check; checks are numbered from 1")
            elif (
                passing_claim
                and isinstance(hydrated[index - 1], dict)
                and hydrated[index - 1].get("exit_code") not in (0, None)
            ):
                code = hydrated[index - 1].get("exit_code")
                errors.append(f"Passing validation cites check:{index} with nonzero exit_code {code}")
        if str(workspace):
            for match in _EVIDENCE_JSON_RE.finditer(text):
                rel = match.group(1)
                if not (workspace / rel).is_file():
                    errors.append(f"Cited evidence file does not exist in workspace: {rel}")
    if "checks" in data and passing_claim:
        for pos, check in enumerate(hydrated, 1):
            if not isinstance(check, dict):
                continue
            if check.get("exit_code") not in (0, None):
                errors.append(
                    f"Technically passing validation lists failed check {pos} (exit {check['exit_code']}): "
                    "every listed check must exit 0 for PASS; omit uncited exploratory failures or report FAIL"
                )
            cmd = check.get("command")
            if replay_stage and isinstance(cmd, str) and _references_autocode_dir(cmd, workspace):
                errors.append(
                    f"Check {pos} command `{cmd}` reads from .autocode/, which does not exist in the runner's "
                    "clean source replay; run checks against repository files only"
                )
        if not any(
            isinstance(c, dict)
            and (
                c.get("exit_code") == 0
                or (c.get("exit_code") is None and "evidence_ref" not in c)
                or (c.get("exit_code") is None and str(c.get("evidence_ref") or "").startswith("event:"))
            )
            for c in hydrated
        ):
            errors.append("Technically passing validation lists no check with exit_code 0")
    if "checks" in data and ("status" in data or "verdict" in data):
        try:
            check_refs.require_passing_evidence(data)
        except ValueError as exc:
            message = str(exc)
            if message not in errors:
                errors.append(message)


def _receipt_command(workspace: Path, ref) -> str | None:
    """The command of the capture receipt a check cites, as the runner fills a null command
    (autocode_support.verify_checks), read but not authenticated; None when it cannot be read."""
    if not isinstance(ref, str) or not ref.strip() or ref.startswith("event:"):
        return None
    path = Path(ref) if Path(ref).is_absolute() else workspace / ref
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    argv = receipt.get("command") if isinstance(receipt, dict) else None
    if not isinstance(argv, list) or not argv or not all(isinstance(word, str) for word in argv):
        return None
    return shlex.join(argv)


def _check_tester_probes(data: dict[str, Any], spec: dict[str, Any], workspace: Path, errors: list[str]) -> None:
    """The runner's probe rejection (autocode_tester_probes.admit) and its message, for a Tester report. A
    check whose receipt cannot be read is never a probe; an unbound exit_code is not a failure here."""
    approved = spec.get("approved_commands")
    if not isinstance(approved, list):
        return  # a spec written before the probe check
    report = copy.deepcopy(data)
    for check in report.get("checks") or []:
        if isinstance(check, dict) and check.get("command") is None:
            check["command"] = _receipt_command(workspace, check.get("evidence_ref"))
    try:
        tester_probes.admit(
            report,
            [command for command in approved if isinstance(command, str)],
            workspace=workspace if spec.get("workspace") else None,
        )
    except ValueError as exc:
        errors.append(str(exc))


def _check_evidence_binding(stage: str, data: dict[str, Any], spec: dict[str, Any], errors: list[str]) -> None:
    """The final evidence-binding gate's decision and message (autopilot.apply_review_result, #3891), for the
    criterion event citations decidable before the runner binds the checks. That gate reads the Tester's
    report and a review_checkpoint's ``validation``."""
    target = _testing_report(stage, data) if stage in check_refs.TESTING_STAGES else None
    if isinstance(target, dict):
        errors.extend(check_refs.unbound_message(*row) for row in check_refs.public_unbound_events(target))
        if spec.get("design_evidence") is False and spec.get("workspace"):
            # A named file the gate refuses, as it does in a run without design or visual evidence.
            has_proof = spec.get("current_proof_available") is not False
            files = check_refs.public_unbound_files(target, Path(spec["workspace"]), current_proof=has_proof)
            errors.extend(
                check_refs.unbound_message(cid, ref)
                for cid, ref in files
                if has_proof or ref.strip() != check_refs.CURRENT_PROOF
            )


def _check_current_proof(testing: dict[str, Any], spec: dict[str, Any], errors: list[str]) -> None:
    """Refuse ``proof:current`` when the run has no current regression proof for this source (#4461)."""
    if spec.get("current_proof_available") is not False:
        return
    decisions = testing.get(changed_code_review.FIELD)
    if isinstance(decisions, list) and any(
        isinstance(row, dict)
        and isinstance(row.get("evidence_refs"), list)
        and any(isinstance(ref, str) and ref == check_refs.CURRENT_PROOF for ref in row["evidence_refs"])
        for row in decisions
    ):
        errors.append(f"Changed-code reasons cite unauthenticated evidence: {json.dumps([check_refs.CURRENT_PROOF])}.")
    rows = [*(testing.get("criterion_results") or []), *(testing.get("milestone_results") or [])]
    flow = testing.get("end_to_end_result")
    if isinstance(flow, dict):
        rows.append(flow)
        if isinstance(flow.get("technical_result"), dict):
            rows.append(flow["technical_result"])
    if (
        any(
            isinstance(row, dict)
            and isinstance(row.get("evidence_refs"), list)
            and any(isinstance(ref, str) and ref.strip() == check_refs.CURRENT_PROOF for ref in row["evidence_refs"])
            for row in rows
        )
        and check_refs.NO_CURRENT_PROOF not in errors
    ):
        errors.append(check_refs.NO_CURRENT_PROOF)


def _check_claims(stage: str, data: dict[str, Any], spec: dict[str, Any], workspace: Path, errors: list[str]):
    """Runner admission's claim judgment (autocode_claim_evidence), on the same inputs (#3904, #3947).

    A spec built without run state still judges exit-code statements against the workspace's captures.
    """
    if stage not in claim_evidence.CLAIM_STAGES:
        return
    context = spec.get(claim_evidence.SPEC_KEY)
    if not isinstance(context, dict):
        context = {"workspace": str(workspace), "evidence_dirs": claim_evidence.evidence_dirs(workspace, None)}
    errors.extend(claim_evidence.judge(stage, data, context)[0])


def _check_investigate_stuck(data: dict[str, Any], spec: dict[str, Any], errors: list[str]) -> None:
    if not str(data.get("diagnosis") or "").strip():
        errors.append("An investigation must say what it found")
    recommendation = data.get("recommendation")
    action_label = "A replan" if recommendation == "replan" else "A retry"
    if (
        recommendation == "pause"
        and data.get("cause") == "needs_user"
        and not str(data.get("user_question") or "").strip()
    ):
        errors.append("A pause for the user must say what the user has to decide")
    if recommendation in ("retry", "replan"):
        if not str(data.get("guidance") or "").strip():
            errors.append(f"{action_label} needs concrete guidance for the next attempt")
        if not str(data.get("example") or "").strip():
            errors.append(f"{action_label} needs the diagnosed cause as an example in plain English")
        if bool(str(data.get("probe") or "").strip()) == bool(str(data.get("untestable") or "").strip()):
            errors.append(
                f"{action_label} needs exactly one of probe (a command that exits 0 exactly when the cited "
                "files show the cause) or untestable (why no command can)"
            )
        if not [ref for ref in (data.get("evidence_refs") or []) if str(ref).strip()]:
            errors.append(f"{action_label} must cite the files it relied on in evidence_refs")
    probe = str(data.get("probe") or "").strip()
    schema = spec.get("schema")
    props = schema.get("properties") if isinstance(schema, dict) else None
    require_counterexample = not isinstance(props, dict) or "counterexample" in props
    if probe and (recommendation in ("retry", "replan") or "failure_class" in data):
        probe_err = test_cases.probe_row_error(
            {
                "id": "the diagnosed cause",
                "example": data.get("example", ""),
                "probe": probe,
                "counterexample": data.get("counterexample"),
            },
            "diagnosed cause",
            "id",
            require_counterexample=require_counterexample,
        )
        if probe_err and probe_err not in errors:
            errors.append(probe_err)


def check_report(raw_text: str, *, spec: dict[str, Any]) -> list[str]:
    """Validate candidate report JSON text against a public spec without mutating any files."""
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        return [f"Report is not valid JSON: {exc}"]
    stage = str(spec.get("stage") or "")
    if stage == "requirements_gather" and isinstance(data, dict):
        data = requirements_report.backfill_assumption_text(data)
        data = requirements_report.default_question_refs(data, spec.get("schema") or {})
    schema = spec.get("schema")
    if isinstance(schema, dict) and schema:
        data = acceptance_test_repair.normalize_absent(data, schema, {"stage": stage})
        data = tester_probes.default_reason(data, schema)
        try:
            util.validate_schema(data, schema, where="$")
        except ValueError as exc:
            return [str(exc)]
    if not isinstance(data, dict):
        return ["Report JSON must be an object"]
    if isinstance(schema, dict) and _conversation_schema(schema):
        # Schema validation above still checks the exact offered fields and
        # identity enums. The conversation owner checks its current binding
        # and restores the checkpoint; full-stage evidence is not its payload.
        return []
    errors: list[str] = []
    workspace_raw = str(spec.get("workspace") or "")
    workspace = Path(workspace_raw) if workspace_raw else Path()
    testing = _testing_report(stage, data)
    if stage in acceptance_test_repair.ALL_STAGES:
        target = testing
        if isinstance(target, dict):
            try:
                acceptance_test_repair.validate_report(
                    target,
                    stage=stage,
                    covered_case_ids=spec.get("covered_acceptance_cases"),
                )
            except ValueError as exc:
                errors.append(str(exc))
    errors += criteria_wording.changes(stage, data, spec.get("approved_criteria"))
    errors += criteria_wording.task_problems(stage, data, spec.get("approved_criteria"))
    errors += criteria_wording.task_requirement_problems(stage, data, spec.get("run_requirements"))
    if stage == "requirements_gather":
        _check_requirements_gather(data, spec, errors)
    elif stage == "builder" and spec.get("review_evidence"):
        _, problem = review_only.inspect_report(workspace / review_only.REPORT, spec["review_evidence"])
        if problem:
            errors.append(problem)
    elif stage in _PLANNING_STAGES:
        _check_planning(stage, data, spec, errors)
    elif stage in _VALIDATOR_STAGES or stage == "review_plan":
        # A combined review lists its checks under ``validation``, so its check:<n> citations number those.
        _check_validator(
            testing if testing is not None else data,
            workspace,
            errors,
            replay_stage=stage in check_refs.TESTING_STAGES,
            attempt=(spec.get(claim_evidence.SPEC_KEY) or {}).get("attempt"),
        )
        _check_evidence_binding(stage, data, spec, errors)
        _check_claims(stage, data, spec, workspace, errors)
        if stage == "review_checkpoint":
            # The runner's rules between the combined review's halves (autocode_workflow.apply_checkpoint).
            errors.extend(checkpoint_shape.problems(checkpoint_shape.normalize(data)))
        if stage in ("review_completion", "review_checkpoint") and isinstance(
            spec.get(completion_continuity.SPEC_KEY), dict
        ):
            decision_obj = data.get("decision") if stage == "review_checkpoint" else data
            if isinstance(decision_obj, dict):
                errors.extend(
                    completion_continuity.downgrade_problems(decision_obj, spec[completion_continuity.SPEC_KEY])
                )
        if stage in ("tester", "review_checkpoint") and testing is not None:
            _check_tester_probes(testing, spec, workspace, errors)
            _check_current_proof(testing, spec, errors)
            if spec.get("validator_criterion_ids"):
                errors.extend(
                    unverified.conflicts(
                        testing,
                        spec["validator_criterion_ids"],
                        set(spec.get("human_criterion_ids") or ()),
                    )
                )
            # The runner's shape rule for each changed-line decision (autocode_changed_code_review.bind, #4318).
            errors.extend(changed_code_review.decision_problems(testing.get(changed_code_review.FIELD)))
    elif stage == "investigate_stuck":
        _check_investigate_stuck(data, spec, errors)
    return errors


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="autocode report-check",
        description="Validate a candidate stage JSON report before outputting it (read-only).",
    )
    p.add_argument(
        "report",
        nargs="?",
        default="-",
        help="Path to candidate report JSON file, or '-' to read from stdin (default).",
    )
    p.add_argument("--spec", type=Path, help="Path to the runner-written report-check spec JSON.")
    p.add_argument("--schema", type=Path, help="Path to a stage JSON schema (when --spec is omitted).")
    p.add_argument("--stage", help="Stage name for validation rules (when --spec is omitted).")
    p.add_argument("--workspace", type=Path, help="Workspace root for evidence file checks (when --spec is omitted).")
    p.add_argument("--json", action="store_true", help="Emit validation result as JSON.")
    return p


def _load_spec(args: argparse.Namespace) -> dict[str, Any]:
    if args.spec is not None:
        return json.loads(args.spec.read_text(encoding="utf-8"))
    if args.schema is None or not args.stage:
        raise ValueError("Provide --spec SPEC_PATH or both --schema SCHEMA_PATH and --stage STAGE")
    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    workspace = args.workspace.resolve() if args.workspace is not None else Path.cwd()
    return build_spec(stage=args.stage, workspace=workspace, schema=schema)


def _read_candidate(report_arg: str) -> str:
    if report_arg == "-":
        return sys.stdin.read()
    return Path(report_arg).read_text(encoding="utf-8")


def cli(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        spec = _load_spec(args)
        raw_text = _read_candidate(args.report)
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "stage": args.stage or "", "errors": [str(exc)]}, indent=2))
        else:
            print(f"autocode report-check error: {exc}", file=sys.stderr)
        return 2
    errors = check_report(raw_text, spec=spec)
    stage = str(spec.get("stage") or "")
    if args.json:
        print(json.dumps({"ok": not errors, "stage": stage, "errors": errors}, indent=2))
    elif errors:
        for err in errors:
            print(err, file=sys.stderr)
    else:
        print(f"OK ({stage})")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(cli())
