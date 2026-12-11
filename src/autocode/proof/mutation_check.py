"""Bounded changed-line mutation runner and verdict classifier.

Implements the exact mutation contract consumed by both AutoCode's proof engine
(producing ``MutantRecord`` rows for ``SurvivingMutantMap``) and
``tools/setup_sweep.py --candidate-package src/autocode``.

Zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import hashlib
import inspect
import os
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from .judgment import MutantOutcome, MutantRecord
from .mutants import Mutant, apply, python_mutants
from .text_mutants import LANGUAGES as TEXT_LANGUAGES
from .text_mutants import text_mutants

BUDGET_SECONDS = 900
PYTHON_FRAMEWORKS: tuple[str, ...] = ("unittest", "pytest")
TEXT_FRAMEWORKS: dict[str, str] = {
    "go": "go",
    "node": "js",
    "vitest": "js",
    "jest": "js",
    "mocha": "js",
    "cargo": "rs",
    "rspec": "rb",
    "minitest": "rb",
    "maven": "java",
    "gradle": "java",
    "phpunit": "php",
    "ctest": "c",
}
OBSERVED: frozenset[str] = frozenset({"maven", "gradle", "phpunit", "ctest"})
FORWARD_TIME: frozenset[str] = frozenset({"cargo", "maven", "gradle", "ctest"})
FRAMEWORKS: tuple[str, ...] = (*PYTHON_FRAMEWORKS, *TEXT_FRAMEWORKS)
OUTCOMES: tuple[MutantOutcome, ...] = ("killed", "survived", "timeout", "not_run")


def runner_name(framework_name: str | None, command: str | None) -> str | None:
    """Return the effective mutation runner name for ``framework_name`` / ``command``."""
    if framework_name in FRAMEWORKS or framework_name == "junit":
        return framework_name
    cmd = (command or "").strip()
    if "ctest" in cmd.split():
        return "ctest"
    return framework_name


def _proof_environment(command: str) -> str:
    return command


def _uncached(command: str) -> str:
    """Inject ``-count=1`` into ``go test`` commands so Go's test cache never hides mutants."""
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    if len(words) < 2 or words[0] != "go" or words[1] != "test":
        return command
    if any(w.partition("=")[0] in ("-count", "-test.count") for w in words[2:]):
        return command
    return shlex.join([words[0], words[1], "-count=1", *words[2:]])


def _later(target: Path) -> int:
    """Modification timestamp strictly later than both wall clock and ``target``'s mtime."""
    return max(time.time_ns(), target.stat().st_mtime_ns) + 1_000_000_000


def _did_not_build(receipt: Mapping[str, Any] | None) -> bool:
    if not isinstance(receipt, Mapping) or receipt.get("error") or receipt.get("timed_out"):
        return False
    results = receipt.get("results")
    if not isinstance(results, Mapping):
        return False
    broken = results.get("collection_errors")
    return (
        isinstance(broken, list)
        and bool(broken)
        and all(isinstance(item, str) and item.endswith("::[build failed]") for item in broken)
    )


def _wrote_no_report(receipt: Mapping[str, Any] | None) -> bool:
    return (
        isinstance(receipt, Mapping)
        and receipt.get("results") is None
        and not receipt.get("error")
        and not receipt.get("timed_out")
        and isinstance(receipt.get("exit_code"), int)
        and receipt["exit_code"] != 0
    )


def _parse_command(command: str | None, path: str) -> str:
    try:
        bundled = shlex.split(command or "")[:2] == ["bundle", "exec"]
    except ValueError:
        bundled = False
    return shlex.join([*(("bundle", "exec") if bundled else ()), "ruby", "-c", path])


def _did_not_parse(receipt: Mapping[str, Any] | None) -> bool:
    return (
        isinstance(receipt, Mapping)
        and not receipt.get("error")
        and not receipt.get("timed_out")
        and isinstance(receipt.get("exit_code"), int)
        and receipt["exit_code"] != 0
    )


def judge(receipt: Mapping[str, Any] | None, tests: Sequence[str]) -> tuple[MutantOutcome, list[str]]:
    """Classify one mutant run against proving ``tests`` into ``(outcome, surviving_tests)`` in O(N)."""
    if not receipt or receipt.get("error"):
        return "not_run", []
    if receipt.get("timed_out"):
        return "timeout", []
    results = receipt.get("results")
    if not isinstance(results, Mapping):
        return "not_run", []
    failed_set = set(results.get("failed") or ())
    passed_set = set(results.get("passed") or ())
    collection_errors = results.get("collection_errors") or ()
    if any(test in failed_set for test in tests):
        return "killed", []
    if collection_errors or receipt.get("exit_code") not in (0, None):
        return "killed", []
    passed = [test for test in tests if test in passed_set]
    if passed and receipt.get("exit_code") == 0:
        return "survived", passed
    return "not_run", []


def _run_suite_accepts_timeout(run_suite_fn: Callable[..., Mapping[str, Any]]) -> bool:
    """Return True if ``run_suite_fn`` accepts a 3rd positional ``remaining_seconds`` argument."""
    try:
        sig = inspect.signature(run_suite_fn)
    except (TypeError, ValueError):
        return False
    positional = 0
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional >= 3


def run_mutations(
    *,
    tree: Path,
    framework_name: str,
    command: str,
    proving_tests: Sequence[str],
    changed_lines_by_file: Mapping[str, Sequence[int]],
    run_suite_fn: Callable[..., Mapping[str, Any]],
    limit_per_file: int = 6,
    max_total_mutants: int | None = None,
    budget_seconds: float | None = BUDGET_SECONDS,
) -> list[MutantRecord]:
    """Generate and execute bounded mutants on changed lines, returning ``MutantRecord`` rows."""
    started = time.monotonic()
    effective = runner_name(framework_name, command)
    if effective not in FRAMEWORKS:
        return []
    is_python = effective in PYTHON_FRAMEWORKS
    forward = effective in FORWARD_TIME
    run_cmd = _proof_environment(command) if is_python else _uncached(command)
    root = Path(tree).resolve()

    # Stage candidate mutants per file first so multi-file diffs can be balanced round-robin under max_total_mutants.
    per_file_plan: list[list[tuple[str, Path, bytes, str, os.stat_result, Mutant]]] = []
    for rel_path in sorted(changed_lines_by_file):
        rel_p = PurePosixPath(rel_path)
        if rel_p.is_absolute() or not rel_p.parts or ".." in rel_p.parts:
            raise ValueError(f"unsafe relative path for mutation outside tree: {rel_path!r}")
        cur = root
        for part in rel_p.parts[:-1]:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"symlinked parent directory rejected for mutation: {cur}")
        target = cur / rel_p.parts[-1]
        if not target.is_relative_to(root):
            raise ValueError(f"mutation path escapes scratch root: {rel_path!r}")
        if not target.is_file() or target.is_symlink():
            continue
        if is_python and not rel_path.endswith(".py"):
            continue
        if not is_python:
            expected_lang = TEXT_FRAMEWORKS.get(effective)
            suffix = Path(rel_path).suffix.lower()
            if TEXT_LANGUAGES.get(suffix) != expected_lang:
                continue
        source = target.read_bytes()
        blob_sha = hashlib.sha256(source).hexdigest()
        times = target.stat()
        lines = changed_lines_by_file[rel_path]
        muts: list[Mutant]
        if is_python:
            muts, _ = python_mutants(rel_path, source, lines, limit=limit_per_file)
        else:
            muts, _ = text_mutants(rel_path, source, lines, limit=limit_per_file)
        if muts:
            per_file_plan.append([(rel_path, target, source, blob_sha, times, m) for m in muts])

    scheduled: list[tuple[str, Path, bytes, str, os.stat_result, Mutant]] = []
    if max_total_mutants is not None and max_total_mutants > 0:
        # Round-robin across files so large multi-file diffs stay bounded while touching every changed file.
        max_len = max((len(items) for items in per_file_plan), default=0)
        for pos in range(max_len):
            for items in per_file_plan:
                if pos < len(items):
                    scheduled.append(items[pos])
                    if len(scheduled) >= max_total_mutants:
                        break
            if len(scheduled) >= max_total_mutants:
                break
    else:
        for items in per_file_plan:
            scheduled.extend(items)

    records: list[MutantRecord] = []
    pass_remaining = _run_suite_accepts_timeout(run_suite_fn)
    for global_idx, (rel_path, target, source, blob_sha, times, mut) in enumerate(scheduled, start=1):
        remaining: float | None = None
        if budget_seconds is not None:
            remaining = budget_seconds - (time.monotonic() - started)
            if remaining <= 0.0:
                break
        mutated = apply(source, mut)
        if mutated == source:
            continue
        try:
            target.write_bytes(mutated)
            os.utime(
                target,
                ns=(times.st_atime_ns, _later(target) if forward else times.st_mtime_ns - global_idx * 1_000_000_000),
            )
            if pass_remaining:
                receipt = run_suite_fn(run_cmd, f"mutant-{global_idx:03d}", remaining)
            else:
                receipt = run_suite_fn(run_cmd, f"mutant-{global_idx:03d}")
        finally:
            target.write_bytes(source)
            os.utime(target, ns=(times.st_atime_ns, _later(target) if forward else times.st_mtime_ns))

        if _did_not_build(receipt) or _wrote_no_report(receipt) or bool(receipt.get("timed_out")):
            continue
        outcome, _passed = judge(receipt, proving_tests)
        records.append(
            MutantRecord(
                mutant_id=mut.id,
                path=rel_path,
                line=mut.line,
                operator=mut.operator,
                before=mut.before,
                after=mut.after,
                outcome=outcome,
                blob_sha256=blob_sha,
            )
        )
    return records
