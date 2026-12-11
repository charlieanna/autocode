"""Approved-plan loading and file-type routing for `autocode verify --plan RUN` (Track A2).

Reads either a saved AutoCode run directory (or its ``state.json``) or an exported plan file
written by ``autocode plan --export PLAN.md``, enforces exact approval status before trusting
any ``supersedes`` or ``guard:`` declarations, and classifies diffs by file type so pure
documentation diffs route straight to read-only review instead of demanding fake code tests.

Layer: runtime helper over contract identity, plan files, project kinds, superseded tests and
test-case markers; imports nothing from the runner or controller.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_build_worktree as build_worktree
    from . import autocode_contract_identity as contracts
    from . import autocode_plan_file as plan_file
    from . import autocode_project_kinds as project_kinds
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_test_cases as test_cases
except ImportError:
    import autocode_build_worktree as build_worktree
    import autocode_contract_identity as contracts
    import autocode_plan_file as plan_file
    import autocode_project_kinds as project_kinds
    import autocode_superseded_tests as superseded_tests
    import autocode_test_cases as test_cases

# Pure documentation / prose suffixes. Config, scripts, and data fixtures (.json, .yaml, .sh, .txt)
# are intentionally excluded so changes that product code or tests load still run the test suite.
DOC_SUFFIXES: Final = frozenset({".md", ".markdown", ".mdx", ".rst", ".adoc", ".asciidoc"})


def is_doc_path(path: str) -> bool:
    """True for pure documentation files (never test files)."""
    return PurePosixPath(path).suffix.lower() in DOC_SUFFIXES and not project_kinds.is_test_path(path)


def classify_diff(changes: dict[str, str]) -> dict[str, Any]:
    """Partition changed paths into code/non-doc vs pure documentation files.

    Returns ``{"kind": "empty"|"docs_only"|"mixed"|"code", "doc_files": [...], "code_files": [...]}``.
    """
    if not changes:
        return {"kind": "empty", "doc_files": [], "code_files": []}
    doc_files: list[str] = []
    code_files: list[str] = []
    for path in sorted(changes):
        if is_doc_path(path):
            doc_files.append(path)
        else:
            code_files.append(path)
    if doc_files and not code_files:
        kind = "docs_only"
    elif doc_files and code_files:
        kind = "mixed"
    else:
        kind = "code"
    return {"kind": kind, "doc_files": doc_files, "code_files": code_files}


def _extract_criteria(body: dict[str, Any]) -> tuple[list[dict[str, Any]], tuple[str, ...], tuple[str, ...], bool]:
    rows = body.get("acceptance_criteria") if isinstance(body, dict) else None
    criteria: list[dict[str, Any]] = []
    guards: list[str] = []
    guard_commands: list[str] = []
    has_test = False
    has_guard = False
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        method = str(row.get("verification_method") or "").strip()
        marker = test_cases.mark(method)
        command_guard = test_cases.guard_command(method)
        if marker == test_cases.MARK:
            has_test = True
            kind = "test"
        elif marker == test_cases.GUARD_MARK or command_guard is not None:
            has_guard = True
            kind = "guard"
            if command_guard is not None:
                guard_commands.append(command_guard)
            else:
                rest = method[len(test_cases.GUARD_MARK) :].strip()
                declared = test_cases.declared_test_name(rest) or test_cases._named_test(rest)
                if declared:
                    guards.append(declared)
        else:
            kind = "other"
        criteria.append(
            {
                "id": str(row.get("id") or ""),
                "criterion": str(row.get("criterion") or "").strip(),
                "verification_method": method,
                "kind": kind,
                "supersedes": [
                    {"file": str(item.get("file") or ""), "test": str(item.get("test") or "")}
                    for item in (row.get(superseded_tests.KEY) or [])
                    if isinstance(item, dict) and item.get("file") and item.get("test")
                ],
            }
        )
    return criteria, tuple(dict.fromkeys(guards)), tuple(dict.fromkeys(guard_commands)), (has_guard and not has_test)


def _format_review_section(
    intended_outcome: str,
    criteria: list[dict[str, Any]],
    superseded: list[dict[str, Any]],
    exclusions: list[str],
    guard_only: bool,
) -> str:
    lines = ["## Approved Plan", ""]
    if intended_outcome:
        lines += [f"Intended outcome: {intended_outcome}", ""]
    if guard_only:
        lines += [
            "Mode: behavior-preserving refactor (`guard:` pass-to-pass criteria; proven by existing and guard tests "
            "without altering external behavior).",
            "",
        ]
    if criteria:
        lines.append("Acceptance criteria:")
        for row in criteria:
            suffix = f" ({row['verification_method']})" if row["verification_method"] else ""
            lines.append(f"- {row['id']}: {row['criterion']}{suffix}")
        lines.append("")
    if superseded:
        lines.append("Approved superseded original tests:")
        for entry in superseded:
            lines.append(f"- {entry['file']}::{entry['test']} (criterion {entry.get('criterion') or '?'})")
        lines.append("")
    if exclusions:
        lines.append("Scope exclusions:")
        lines.extend(f"- {item}" for item in exclusions)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n\n"


def _replaced_matcher(entries: list[dict[str, Any]]):
    if not entries:
        return None

    def matches_approved(test_id, *, file=None):
        return any(
            (file is None or entry["file"] == file) and superseded_tests.matches(entry, test_id) for entry in entries
        )

    return matches_approved


def _from_run_state(state_path: Path) -> dict[str, Any]:
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read plan run state {state_path}: {error}") from None
    if not isinstance(state, dict):
        raise ValueError(f"plan run state {state_path} is not a JSON object")
    run_state = cast("RunState", state)
    if build_worktree.moved(run_state) and isinstance(state.get("workspace"), str):
        resolved = build_worktree.resolve(state["workspace"], state_path.parent, run_state)
        if resolved is not None:
            _tree, child_dir, saved_state = resolved
            state_path = child_dir / "state.json"
            state = dict(saved_state)
            run_state = saved_state
    try:
        is_approved = contracts.approved(run_state)
    except (KeyError, TypeError, ValueError):
        is_approved = False
    if not is_approved:
        raise ValueError(
            f"plan in {state_path.parent} is not approved; accept the plan first before verifying against it"
        )
    contract = state.get("goal_contract") or {}
    body = contract.get("body")
    if not isinstance(body, dict):
        raise ValueError(f"approved plan in {state_path.parent} has no contract body")
    entries = superseded_tests.approved(run_state, retired=True)
    criteria, guards, guard_commands, guard_only = _extract_criteria(body)
    outcome = str(body.get("intended_outcome") or "").strip()
    exclusions = [str(item).strip() for item in (body.get("scope_exclusions") or []) if str(item).strip()]
    base_commit = state.get("base_commit")
    return {
        "source": str(state_path.parent),
        "kind": "run",
        "revision": contract.get("revision"),
        "goal_hash": str(contract.get("hash") or ""),
        "intended_outcome": outcome,
        "criteria": criteria,
        "superseded": entries,
        "replaced": _replaced_matcher(entries),
        "guards": guards,
        "guard_commands": guard_commands,
        "guard_only": guard_only,
        "base_commit": base_commit if isinstance(base_commit, str) and base_commit.strip() else None,
        "review_prompt_section": _format_review_section(outcome, criteria, entries, exclusions, guard_only),
    }


def _from_export_file(path: Path) -> dict[str, Any]:
    try:
        parsed = plan_file.read(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read exported plan file {path}: {error}") from None
    if parsed.approval_status != "approved":
        raise ValueError(f"exported plan {path} is {parsed.approval_status!r}, not approved")
    if not parsed.exported_hash or parsed.exported_hash != parsed.goal_hash:
        raise ValueError(
            f"exported plan {path} was edited after approval (goal_hash mismatch); "
            "re-approve the plan in AutoCode before verifying against it"
        )
    if parsed.stale_line is not None:
        raise ValueError(
            f"exported plan {path} has stale or edited display text at line {parsed.stale_line}; "
            "export an unmodified approved plan before verifying against it"
        )
    body = parsed.body
    entries = superseded_tests._entries(body, retired=True)
    criteria, guards, guard_commands, guard_only = _extract_criteria(body)
    outcome = str(body.get("intended_outcome") or "").strip()
    exclusions = [str(item).strip() for item in (body.get("scope_exclusions") or []) if str(item).strip()]
    return {
        "source": str(path),
        "kind": "export",
        "revision": parsed.revision,
        "goal_hash": parsed.goal_hash,
        "intended_outcome": outcome,
        "criteria": criteria,
        "superseded": entries,
        "replaced": _replaced_matcher(entries),
        "guards": guards,
        "guard_commands": guard_commands,
        "guard_only": guard_only,
        "base_commit": None,
        "review_prompt_section": _format_review_section(outcome, criteria, entries, exclusions, guard_only),
    }


def load(plan_ref: str | Path) -> dict[str, Any]:
    """Load and validate an approved plan from a run directory, ``state.json``, or exported plan Markdown file."""
    path = Path(plan_ref).expanduser().resolve()
    if path.is_dir():
        state_path = path / "state.json"
        if not state_path.is_file():
            raise ValueError(f"{path} is not an AutoCode run directory (missing state.json)")
        return _from_run_state(state_path)
    if not path.is_file():
        raise ValueError(f"plan path does not exist: {path}")
    if path.name == "state.json" or path.suffix.lower() == ".json":
        return _from_run_state(path)
    return _from_export_file(path)


def run_guard_commands(
    workspace: Path,
    base_commit: str,
    guard_commands: tuple[str, ...],
    *,
    timeout: int = 300,
) -> tuple[list[str], list[str]]:
    """Run approved ``guard: run ...`` commands on both ``base_commit`` and live ``workspace``."""
    if not guard_commands:
        return [], []
    preserved: list[str] = []
    missing: list[str] = []
    with tempfile.TemporaryDirectory(prefix="autocode-guard-base-") as td:
        base_wt = Path(td) / "base"
        added = subprocess.run(
            ["git", "worktree", "add", "--detach", "--quiet", str(base_wt), base_commit],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        if added.returncode != 0:
            for gcmd in guard_commands:
                missing.append(f"Approved guard command could not prepare base checkout ({base_commit[:12]}): {gcmd}")
            return [], missing
        try:
            for gcmd in guard_commands:
                try:
                    base_res = subprocess.run(
                        gcmd,
                        shell=True,
                        cwd=base_wt,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    missing.append(f"Approved guard command timed out on base: {gcmd}")
                    continue
                try:
                    cand_res = subprocess.run(
                        gcmd,
                        shell=True,
                        cwd=workspace,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    missing.append(f"Approved guard command timed out on candidate: {gcmd}")
                    continue
                if cand_res.returncode != 0:
                    missing.append(f"Approved guard command failed on candidate (exit {cand_res.returncode}): {gcmd}")
                elif base_res.returncode != 0:
                    missing.append(f"Approved guard command did not pass on base (exit {base_res.returncode}): {gcmd}")
                else:
                    preserved.append(gcmd)
        finally:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(base_wt)],
                cwd=workspace,
                capture_output=True,
                check=False,
            )
    return preserved, missing


def check_guards(
    base_suite: dict | None,
    result: dict,
    guards: tuple[str, ...],
    *,
    suppress_suite_fallback: bool = False,
) -> tuple[list[str], list[str]]:
    """Return ``(preserved_tests, missing_guard_failures)`` for a plan's ``guard:`` criteria."""
    checks = result.get("checks") or {}
    base_receipt = (base_suite or {}).get("receipt") or {}
    cand_receipt = checks.get("suite_on_candidate") or {}
    base_passed = set((base_receipt.get("results") or {}).get("passed") or [])
    cand_passed = set((cand_receipt.get("results") or {}).get("passed") or [])
    pass_to_pass = sorted(base_passed & cand_passed)
    if not pass_to_pass:
        pass_to_pass = list(result.get("suite_pass_to_pass") or [])
    missing: list[str] = []
    matched: list[str] = []
    for guard_name in guards:
        hits = [test_id for test_id in pass_to_pass if superseded_tests._names_the_test(test_id, guard_name)]
        if hits:
            matched.extend(hits)
        else:
            missing.append(f"Approved guard test did not pass on both base and candidate: {guard_name}")
    if suppress_suite_fallback and not guards:
        preserved: list[str] = []
    else:
        preserved = sorted(dict.fromkeys(matched or pass_to_pass))
    if (
        not preserved
        and not guards
        and not suppress_suite_fallback
        and base_receipt.get("exit_code") == 0
        and cand_receipt.get("exit_code") == 0
        and not result.get("failures")
        and not result.get("unverified")
    ):
        suite_cmd = (result.get("commands") or {}).get("suite") or cand_receipt.get("command")
        if suite_cmd:
            preserved = [str(suite_cmd)]
    return preserved, missing
