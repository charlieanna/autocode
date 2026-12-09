"""Outer-agent requirements handoff (`--requirements-file PATH`, Track A2).

Lets an outer coding agent (Claude Code, Codex, Cursor, Antigravity) that already gathered
requirements with the user hand AutoCode a validated JSON requirements file so the run starts
directly at the Planner (`draft_plan` / `plan`) instead of repeating a full Requirements LLM
interview. The Planner still runs a repository gap check and the second-vendor Plan Reviewer
still reviews the plan.

Provenance is recorded explicitly (`source: "outer_agent"`, `gathered_by: "outer_agent"`),
never as AutoCode's own Requirements stage. Works in both `--plan-only` (`agent-step plan`)
and unattended full runs.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_acceptance_examples as acceptance_examples
    from . import autocode_roles as roles
    from . import autocode_run_status as run_status
    from . import autocode_util as util
except ImportError:
    import autocode_acceptance_examples as acceptance_examples
    import autocode_roles as roles
    import autocode_run_status as run_status
    import autocode_util as util

FLAG: Final = "--requirements-file"
SETTING: Final = "requirements_file"
PROVENANCE: Final = "outer_agent"
ARTIFACT_NAME: Final = "outer-requirements-handoff.json"
NON_CODE_WORKFLOWS: Final = frozenset({"review", "design", "discuss"})

PLANNER_RULE: Final = (
    "\nOuter-agent requirements handoff (`--requirements-file`): the requirements in "
    "`requirements_handoff` were gathered by the user's outer coding agent and validated before "
    "launch (not by AutoCode's Requirements stage). Treat every settled requirement, acceptance "
    "example, constraint, exclusion, and quoted user decision in `requirements_handoff` as "
    "authoritative without re-asking settled questions. Run a repository gap check against the "
    "actual codebase and raise a blocking question only for a genuine unstated ambiguity the "
    "plan cannot be written without.\n"
)


def _str_list(raw: Any, field: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise ValueError(f"{field} must be a list of non-empty strings")
    return [item.strip() for item in raw]


def _normalize_assumptions(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("proposed_assumptions must be a list")
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(raw, start=1):
        if isinstance(entry, str) and entry.strip():
            text = entry.strip()
            normalized.append(
                {
                    "id": f"A{index}",
                    "assumption": text,
                    "rationale": "Stated in outer-agent requirements handoff",
                    "source_quote": text,
                }
            )
        elif isinstance(entry, dict):
            text = str(entry.get("assumption") or entry.get("text") or "").strip()
            if not text:
                raise ValueError(f"proposed_assumptions[{index - 1}] needs a non-empty assumption")
            normalized.append(
                {
                    "id": str(entry.get("id") or f"A{index}").strip() or f"A{index}",
                    "assumption": text,
                    "rationale": str(entry.get("rationale") or "Stated in outer-agent requirements handoff").strip(),
                    "source_quote": str(entry.get("source_quote") or text).strip(),
                }
            )
        else:
            raise ValueError("proposed_assumptions items must be strings or objects")
    return normalized


def _normalize_open_questions(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("open_questions must be a list")
    questions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(raw, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"open_questions[{index - 1}] must be an object")
        qid = str(row.get("id") or f"Q{index}").strip()
        question = str(row.get("question") or "").strip()
        why = str(row.get("why") or "").strip()
        if not qid or qid in seen:
            raise ValueError("open_questions IDs must be non-empty and unique")
        if not question or not why:
            raise ValueError(f"open_questions[{index - 1}] needs non-empty question and why")
        seen.add(qid)
        options = _str_list(row.get("options"), f"open_questions[{index - 1}].options")
        questions.append(
            {
                "id": qid,
                "question": question,
                "why": why,
                "options": options,
                "proposed_default": str(row.get("proposed_default") or "").strip(),
            }
        )
    return questions


def _normalize_user_decisions(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("user_decisions must be a list")
    decisions: list[dict[str, str]] = []
    for index, entry in enumerate(raw, start=1):
        if isinstance(entry, str) and entry.strip():
            decisions.append({"decision": entry.strip(), "quote": entry.strip()})
        elif isinstance(entry, dict):
            decision = str(entry.get("decision") or entry.get("text") or "").strip()
            quote = str(entry.get("quote") or entry.get("source_quote") or decision).strip()
            if not decision:
                raise ValueError(f"user_decisions[{index - 1}] needs a non-empty decision")
            decisions.append({"decision": decision, "quote": quote})
        else:
            raise ValueError("user_decisions items must be strings or objects")
    return decisions


def _normalize_requirements(raw: Any, behaviors: list[str], decisions: list[dict[str, str]]) -> list[dict[str, Any]]:
    if raw is not None:
        if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
            raise ValueError("requirements must be a list of objects")
        rows: list[dict[str, Any]] = []
        for index, row in enumerate(raw, start=1):
            text = str(row.get("text") or row.get("requirement") or "").strip()
            if not text:
                raise ValueError(f"requirements[{index - 1}] needs non-empty text")
            rows.append(
                {
                    **row,
                    "id": str(row.get("id") or f"R{index}").strip() or f"R{index}",
                    "text": text,
                    "source_quote": str(row.get("source_quote") or text).strip(),
                }
            )
        return rows
    synthesized: list[dict[str, Any]] = []
    for index, text in enumerate(behaviors, start=1):
        synthesized.append({"id": f"R{index}", "text": text, "source_quote": text})
    for offset, item in enumerate(decisions, start=len(synthesized) + 1):
        synthesized.append({"id": f"R{offset}", "text": item["decision"], "source_quote": item["quote"]})
    return synthesized


def load(path: Path, *, workflow: str | None = None) -> dict[str, Any]:
    """Read, validate, and normalize an outer-agent requirements handoff JSON file."""
    resolved = Path(path).expanduser().resolve()
    raw_text = resolved.read_bytes().decode("utf-8")
    try:
        parsed = json.loads(raw_text)
    except ValueError as error:
        raise ValueError(f"{FLAG} must be valid UTF-8 JSON: {error}") from None
    if not isinstance(parsed, dict):
        raise ValueError(f"{FLAG} must contain a JSON object")
    body = parsed["requirements"] if isinstance(parsed.get("requirements"), dict) else parsed
    outcome = body.get("intended_outcome")
    if not isinstance(outcome, str) or not outcome.strip():
        raise ValueError(f"{FLAG} requires a non-empty string 'intended_outcome'")
    outcome = outcome.strip()
    behaviors = _str_list(body.get("required_behaviors"), "required_behaviors")
    raw_examples = body.get("acceptance_tests") if "acceptance_tests" in body else body.get("acceptance_examples")
    examples = _str_list(raw_examples, "acceptance_tests")
    effective_workflow = str(workflow or body.get("workflow") or body.get("job") or "").strip().lower()
    builds_code = effective_workflow not in NON_CODE_WORKFLOWS
    if builds_code and not behaviors:
        raise ValueError(f"{FLAG} requires a non-empty 'required_behaviors' list for code-changing tasks")
    if example_faults := acceptance_examples.problems(examples):
        raise ValueError(f"{FLAG} acceptance_tests failed validation: {'; '.join(example_faults)}")
    constraints = _str_list(body.get("constraints"), "constraints")
    exclusions = _str_list(
        body.get("exclusions") if "exclusions" in body else body.get("scope_exclusions"), "exclusions"
    )
    user_decisions = _normalize_user_decisions(body.get("user_decisions"))
    assumptions = _normalize_assumptions(body.get("proposed_assumptions") or body.get("assumptions"))
    open_questions = _normalize_open_questions(body.get("open_questions") or body.get("open_blocking_questions"))
    source_refs = _str_list(body.get("source_refs"), "source_refs")
    ignored = _str_list(body.get("ignored_statements"), "ignored_statements")
    conflicts = body.get("conflicts") if body.get("conflicts") is not None else []
    if not isinstance(conflicts, list):
        raise ValueError("conflicts must be a list")
    raw_reqs = body.get("requirements") if isinstance(body.get("requirements"), list) else None
    requirements = _normalize_requirements(raw_reqs, behaviors, user_decisions)
    summary_raw = body.get("summary")
    summary = summary_raw.strip() if isinstance(summary_raw, str) and summary_raw.strip() else outcome
    combined_constraints = list(dict.fromkeys([*constraints, *(f"Out of scope: {item}" for item in exclusions)]))
    report: dict[str, Any] = {
        "summary": summary,
        "intended_outcome": outcome,
        "required_behaviors": behaviors,
        "constraints": combined_constraints,
        "acceptance_tests": examples,
        "source_refs": source_refs,
        "proposed_assumptions": assumptions,
        "open_questions": open_questions,
        "requirements": requirements,
        "ignored_statements": ignored,
        "conflicts": conflicts,
    }
    if exclusions:
        report["exclusions"] = exclusions
    if user_decisions:
        report["user_decisions"] = user_decisions
    digest = hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {
        "source": PROVENANCE,
        "gathered_by": PROVENANCE,
        "path": str(resolved),
        "sha256": digest,
        "report": report,
        "user_decisions": user_decisions,
    }


def add_argument(parser) -> None:
    """Register `--requirements-file PATH` on the main CLI parser."""
    parser.add_argument(
        FLAG,
        type=Path,
        metavar="PATH",
        help="New run: validated JSON requirements handoff gathered by an outer agent; starts at the Planner "
        "instead of running AutoCode's Requirements stage (recorded as gathered by the outer agent)",
    )


def validate_arguments(args, parser, *, resume_only: bool, new_run_inputs: tuple[str, ...]) -> None:
    """Validate and load `--requirements-file` before a run starts."""
    path = getattr(args, "requirements_file", None)
    if path is None:
        return
    starts_new = (
        args.task is not None
        or args.brief is not None
        or args.brief_file is not None
        or any(getattr(args, name, None) for name in new_run_inputs)
    )
    if resume_only or args.run_dir or not starts_new:
        parser.error(f"{FLAG} starts a new run; it cannot accompany a saved run or resume")
    try:
        args._requirements_handoff = load(path, workflow=getattr(args, "workflow", None))
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(f"Cannot read {FLAG}: {error}")


def resume_refused(saved_settings: dict, args) -> bool:
    """A saved run cannot attach a new requirements handoff on resume."""
    return getattr(args, "requirements_file", None) is not None and not saved_settings.get(SETTING)


def configure_new_run(settings: dict, args) -> None:
    """Persist a validated outer-agent requirements handoff into a new run's settings."""
    handoff = getattr(args, "_requirements_handoff", None)
    if handoff is None and getattr(args, "requirements_file", None) is not None:
        handoff = load(args.requirements_file, workflow=getattr(args, "workflow", None))
    if handoff is not None:
        settings[SETTING] = copy.deepcopy(handoff)


def has_outer_handoff(state: RunState) -> bool:
    """True when this run carries an outer-agent requirements handoff."""
    handoff = state.get("requirements_handoff")
    if isinstance(handoff, dict) and handoff.get("source") == PROVENANCE:
        return True
    saved = (state.get("settings") or {}).get(SETTING)
    return isinstance(saved, dict) and saved.get("source") == PROVENANCE


def first_stage_for(state: RunState) -> str:
    """The Planner entry stage when starting from an outer-agent requirements handoff."""
    return "plan" if roles.planning_flow(state) == "v2" else "draft_plan"


def install_new_run(state: RunState, run_dir: Path) -> bool:
    """Materialize a configured outer-agent requirements handoff into `state` and jump to Planner."""
    saved = (state.get("settings") or {}).get(SETTING)
    if not isinstance(saved, dict) or not isinstance(saved.get("report"), dict):
        return False
    if (
        isinstance(state.get("requirements_handoff"), dict)
        and state["requirements_handoff"].get("source") == PROVENANCE
    ):
        return True
    report = copy.deepcopy(saved["report"])
    out_path = Path(run_dir) / ARTIFACT_NAME
    payload = {
        "source": PROVENANCE,
        "gathered_by": PROVENANCE,
        "source_file": saved.get("path"),
        "sha256": saved.get("sha256"),
        "report": report,
    }
    util.atomic_json(out_path, payload)
    state["requirements_handoff"] = {
        "report": report,
        "output": str(out_path),
        "sha256": saved.get("sha256"),
        "source": PROVENANCE,
        "gathered_by": PROVENANCE,
        "source_file": saved.get("path"),
        "answers_seen": sorted(state.get("answers") or {}),
    }
    if roles.planning_flow(state) == "v2":
        state["requirements_artifact_token"] = f"{PROVENANCE}:{saved.get('sha256', '')}"
        state["requirements_body"] = {
            "intended_outcome": report["intended_outcome"],
            "intended_user": "Developer",
            "deliverables": list(report["required_behaviors"]),
            "required_behaviors": list(report["required_behaviors"]),
            "permission_boundaries": list(report["constraints"]) or ["Workspace edits only"],
            "acceptance_criteria": [
                {"id": f"AC{idx}", "criterion": text, "verification_method": "test: automated verification"}
                for idx, text in enumerate(report["acceptance_tests"] or report["required_behaviors"], start=1)
            ],
            "accepted_assumptions": [],
            "delegated_decisions": [],
            "open_blocking_questions": list(report["open_questions"]),
            "scope_exclusions": list(report.get("exclusions") or []),
            "non_goals": [],
        }
    target = first_stage_for(state)
    run_status.running(state, "PLANNING", next_stage=target, discovery_summary=report["summary"])
    if isinstance(state.get("workflow"), dict) and "then" in state["workflow"]:
        state["workflow"]["then"] = target
    return True


def planner_rule(state: RunState) -> str:
    """Extra Planner guidance when planning directly from an outer-agent requirements handoff."""
    handoff = state.get("requirements_handoff")
    return PLANNER_RULE if isinstance(handoff, dict) and handoff.get("source") == PROVENANCE else ""
