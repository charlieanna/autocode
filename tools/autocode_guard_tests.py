"""Verify that approved ``guard:`` functions already present on base stay untouched (#4458).

One pure check shared by pre-build ``acceptance_tests`` and completion ``protected_oracles.replay``:
adding new test functions, helpers, or imports to a protected Python test file is allowed, while
deleting or altering an existing unsuperseded ``guard:`` function or method is refused.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_contract_identity as contracts
    from . import autocode_protected_paths as protected_paths
    from . import autocode_protected_store as protected_store
    from . import autocode_superseded_tests as superseded_tests
    from . import autocode_test_cases as test_cases
except ImportError:
    import autocode_contract_identity as contracts
    import autocode_protected_paths as protected_paths
    import autocode_protected_store as protected_store
    import autocode_superseded_tests as superseded_tests
    import autocode_test_cases as test_cases

_ANNOTATION_SPLIT = re.compile(r"\s+(?:[—–-]\s+|\()")


def _node_slice(lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    start = min([node.lineno, *(dec.lineno for dec in node.decorator_list)])
    end = node.end_lineno or node.lineno
    return "\n".join(lines[start - 1 : end])


def _collect_defs(
    body: list[ast.stmt],
    lines: list[str],
    prefix: str,
    out: dict[str, tuple[str, str, str]],
) -> None:
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = f"{prefix}.{stmt.name}" if prefix else stmt.name
            out[qualname] = (stmt.name, ast.dump(stmt, include_attributes=False), _node_slice(lines, stmt))
        elif isinstance(stmt, ast.ClassDef):
            cls_prefix = f"{prefix}.{stmt.name}" if prefix else stmt.name
            _collect_defs(stmt.body, lines, cls_prefix, out)


def _python_defs(source: str) -> dict[str, tuple[str, str, str]] | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    out: dict[str, tuple[str, str, str]] = {}
    _collect_defs(tree.body, source.splitlines(), "", out)
    return out


def _matches_guard_case(case: dict, rel_path: str, qualname: str, func_name: str) -> bool:
    declarations = [
        decl.strip()
        for decl in (case.get("test_name"), case.get("native_name"), case.get("title"))
        if isinstance(decl, str) and decl.strip()
    ]
    for raw in declarations:
        cleaned = _ANNOTATION_SPLIT.split(raw, maxsplit=1)[0].strip().strip("`'\"")
        if not cleaned:
            continue
        if "::" in cleaned and cleaned.split("::", 1)[0].endswith(".py"):
            file_hint, selector = cleaned.split("::", 1)
            norm_hint = file_hint.lstrip("./")
            if rel_path != norm_hint and not rel_path.endswith("/" + norm_hint):
                continue
        else:
            selector = cleaned
        dotted = selector.replace("::", ".")
        if dotted in (func_name, qualname):
            return True
        if "." in dotted:
            if qualname != func_name and dotted.endswith("." + qualname):
                return True
            if qualname == func_name and dotted.endswith("." + func_name):
                mod = dotted[: -len(func_name) - 1].rsplit(".", 1)[-1]
                if mod == PurePosixPath(rel_path).stem:
                    return True
    if not declarations:
        candidate_id = f"{rel_path}::{qualname.replace('.', '::')}"
        return bool(test_cases.match_cases([case], [candidate_id]).get(case["id"]))
    return False


def _is_superseded(entries: list[dict], rel_path: str, qualname: str, func_name: str) -> bool:
    test_id = f"{rel_path}::{qualname.replace('.', '::')}"
    for entry in entries:
        if superseded_tests.matches(entry, test_id):
            return True
        if entry.get("file") == rel_path and entry.get("test") in {
            func_name,
            qualname,
            qualname.replace(".", "::"),
        }:
            return True
    return False


def modified_guards(state: RunState, workspace) -> list[dict]:
    """Return unsuperseded approved ``guard:`` functions from base that were altered or deleted."""
    if not contracts.approved(state):
        return []
    record = (state.get("settings") or {}).get("protected_tests")
    if not isinstance(record, dict):
        return []
    files = record.get("files")
    if not isinstance(files, dict) or not files:
        return []
    body = (state.get("goal_contract") or {}).get("body") or {}
    guard_cases = [
        case
        for case in [*test_cases.plan_cases(body), *test_cases.diagnosis_cases(state)]
        if case.get("kind") == "preserve"
    ]
    if not guard_cases:
        return []
    superseded = superseded_tests.approved(state)
    allow_link = record.get("version") == 2
    changed_py: list[str] = []
    for name, expected in sorted(files.items()):
        if "symlink" in expected or not name.endswith(".py"):
            continue
        try:
            actual = protected_paths.identity(protected_paths.path_in(workspace, name, allow_link=allow_link))
        except (OSError, ValueError):
            actual = None
        if actual != expected:
            changed_py.append(name)
    if not changed_py:
        return []

    violations: list[dict] = []
    ws_root = Path(workspace)
    with protected_store.opened(record, workspace) as original_root:
        for rel_path in changed_py:
            orig_file = original_root / rel_path
            if not orig_file.is_file():
                continue
            orig_defs = _python_defs(orig_file.read_text(encoding="utf-8", errors="replace"))
            if orig_defs is None:
                continue
            guarded_originals: list[tuple[str, tuple[str, str, str], str]] = []
            for qualname, info in orig_defs.items():
                func_name = info[0]
                if _is_superseded(superseded, rel_path, qualname, func_name):
                    continue
                matched_case = next(
                    (case["id"] for case in guard_cases if _matches_guard_case(case, rel_path, qualname, func_name)),
                    None,
                )
                if matched_case is not None:
                    guarded_originals.append((qualname, info, matched_case))
            if not guarded_originals:
                continue
            cand_file = ws_root / rel_path
            if not cand_file.is_file() or cand_file.is_symlink():
                for qualname, _, case_id in guarded_originals:
                    violations.append({"case_id": case_id, "file": rel_path, "qualname": qualname, "reason": "deleted"})
                continue
            cand_defs = _python_defs(cand_file.read_text(encoding="utf-8", errors="replace"))
            if cand_defs is None:
                for qualname, _, case_id in guarded_originals:
                    violations.append(
                        {"case_id": case_id, "file": rel_path, "qualname": qualname, "reason": "syntax_error"}
                    )
                continue
            for qualname, (_, orig_ast, orig_slice), case_id in guarded_originals:
                cand_info = cand_defs.get(qualname)
                if cand_info is None:
                    violations.append({"case_id": case_id, "file": rel_path, "qualname": qualname, "reason": "deleted"})
                elif cand_info[1] != orig_ast or cand_info[2] != orig_slice:
                    violations.append(
                        {"case_id": case_id, "file": rel_path, "qualname": qualname, "reason": "modified"}
                    )
    return violations
