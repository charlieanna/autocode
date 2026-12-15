#!/usr/bin/env python3
"""Run AutoCode's own setup steps on pinned real repositories, with no model (the setup sweep).

Language and layout support was proven on fixtures of a few dozen lines, and a new language often broke
AutoCode's own setup the first time a real project met it. This sweep runs the steps AutoCode takes on
its own, before and around any model, on real repositories pinned to exact commits
(``tools/setup_sweep_repos.json``, docs/setup-sweep.md):

1. ``runner``: the suite AutoCode detects for the checkout (``autocode_verify.detect_framework``);
2. ``base``: that suite on a clean copy of the commit, as the regression proof runs it on the base
   (``autocode_verify.baseline``), and its health (``autocode_suite_health``);
3. ``targeted``: the suite narrowed to two of the tests that passed there
   (``autocode_proof_stability.narrow``), run on another clean copy: the narrowed command must report
   exactly those tests, passing. The mutation check and a focused proof both depend on it;
4. ``mutation``: bounded sampled executed mutants (2-3 deterministic mutants per mutation-eligible
   repository) executed against the narrowed suite, recording generated, executed, killed, and
   surviving counts (replacing the old static readiness boolean);
5. ``coverage``: the coverage tool AutoCode would use for the narrowed command, or for the whole suite
   when the runner names no test to narrow to (``autocode_diff_coverage.prepare``, the project's own
   native tool included), run on a clean copy after that command, with a report that names files of the
   checkout.

Gate 1 candidate-package evaluation (Track B1):
  - ``--candidate-package PATH`` runs every observation inside an isolated worker subprocess with
    ``tools/`` stripped from ``PYTHONPATH``/``sys.path`` and blocked on ``sys.meta_path``, recording
    the candidate Git tree SHA in ``results.json`` and ``manifest.json``.
  - Mandatory negative-control pre-checks verify that an import-broken candidate, a ``tools/``-leakage
    candidate, and a zero-kill/no-op mutator fixture all exit nonzero before evaluating repositories.
  - ``--baseline-results PATH`` (or the ``compare`` subcommand) gates on non-regression of eligible,
    executed-mutant, and killed-mutant repository counts and per-repo parity vs legacy ``tools/``.

    python3 tools/setup_sweep.py run --out .scenario-runs/setup-sweep [--only ID]... [--language L]...
    python3 tools/setup_sweep.py run --candidate-package src/autocode --baseline-results base/results.json --out out
    python3 tools/setup_sweep.py negative-controls --out .scenario-runs/neg-controls [--candidate-package PATH]
    python3 tools/setup_sweep.py compare --baseline base/results.json --candidate cand/results.json
    python3 tools/setup_sweep.py list

A developer script beside run_suite.py: it is not part of the installed package and no runtime module
imports it.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import importlib.abc
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
_WORKER_MODE = len(sys.argv) >= 2 and sys.argv[1] == "_worker"
if not _WORKER_MODE:
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import autocode_diff_coverage as diff_coverage  # noqa: E402
    import autocode_mutants as mutants  # noqa: E402
    import autocode_mutation_check as mutation_check  # noqa: E402
    import autocode_proof_stability as proof_stability  # noqa: E402
    import autocode_text_mutants as text_mutants  # noqa: E402
    import autocode_verify as verify  # noqa: E402
else:
    diff_coverage: Any = None
    mutants: Any = None
    mutation_check: Any = None
    proof_stability: Any = None
    text_mutants: Any = None
    verify: Any = None

REPOS = HERE / "setup_sweep_repos.json"
# What each step may report. ``runner`` is a framework name or None; ``coverage`` a tool or None.
EXPECT_KEYS = ("runner", "base", "targeted", "mutation", "coverage")
HEALTH = ("passing", "failing_tests", "failing", "broken", "timeout")
PREPARE_SECONDS = 900
SUITE_SECONDS = 900
# Files a person's global ignore keeps out of every checkout: the environments `prepare` creates.
LOCAL_IGNORES = (".venv/", "node_modules/", "vendor/", "target/", ".gradle/", "build/")
TARGETED_TESTS = 2
MUTATION_SAMPLES = 3
# How much of a log a difference carries into the job's own output, which stays readable when the
# uploaded artifacts are not (#4212: a lint failure's tail held only its stack, not the missing module).
TAIL_CHARACTERS = 2000


class EntryError(ValueError):
    """A repository entry that is not well formed."""


class CandidateLoadError(RuntimeError):
    """A candidate package could not be loaded cleanly in isolation."""


@dataclass(frozen=True)
class ProofModules:
    verify: Any
    diff_coverage: Any
    mutation_check: Any
    proof_stability: Any
    mutants: Any
    text_mutants: Any


def _default_modules() -> ProofModules:
    return ProofModules(
        verify=verify,
        diff_coverage=diff_coverage,
        mutation_check=mutation_check,
        proof_stability=proof_stability,
        mutants=mutants,
        text_mutants=text_mutants,
    )


def candidate_identity(package_path: Path | None) -> dict[str, Any]:
    """Return candidate package metadata including deterministic Git tree SHA and source digest."""
    resolved = HERE if package_path is None else Path(package_path).expanduser().resolve()
    if not resolved.is_dir():
        raise CandidateLoadError(f"candidate package directory does not exist: {resolved}")
    digest = hashlib.sha256()
    py_files = sorted(
        p for p in resolved.rglob("*.py") if p.is_file() and "__pycache__" not in p.parts and ".venv" not in p.parts
    )
    for file_path in py_files:
        rel = file_path.relative_to(resolved).as_posix()
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update(file_path.read_bytes() + b"\0")
    content_sha = digest.hexdigest()

    git_tree_sha: str | None = None
    git_dirty = False
    top = subprocess.run(
        ["git", "-C", str(resolved), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if top.returncode == 0:
        repo_top = Path(top.stdout.strip()).resolve()
        try:
            rel_dir = resolved.relative_to(repo_top).as_posix()
        except ValueError:
            rel_dir = None
        if rel_dir is not None:
            spec = "HEAD" if rel_dir == "." else f"HEAD:{rel_dir}"
            tree = subprocess.run(
                ["git", "-C", str(repo_top), "rev-parse", "--verify", "-q", spec],
                capture_output=True,
                text=True,
                check=False,
            )
            if tree.returncode == 0 and tree.stdout.strip():
                git_tree_sha = tree.stdout.strip()
            status = subprocess.run(
                ["git", "-C", str(repo_top), "status", "--porcelain", "--", rel_dir],
                capture_output=True,
                text=True,
                check=False,
            )
            git_dirty = bool(status.stdout.strip())
    if git_tree_sha is None:
        tree_label = f"untracked:{content_sha[:16]}"
    elif git_dirty:
        tree_label = f"{git_tree_sha}+dirty:{content_sha[:12]}"
    else:
        tree_label = git_tree_sha
    try:
        display_pkg = resolved.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        display_pkg = str(resolved)
    return {
        "package": display_pkg,
        "path": str(resolved),
        "git_tree_sha": tree_label,
        "content_sha256": content_sha,
        "isolated": package_path is not None,
    }


def _sanitized_worker_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an environment with ``tools/`` stripped from ``PYTHONPATH``."""
    env = dict(os.environ)
    tools_resolved = HERE.resolve()
    raw_pp = env.get("PYTHONPATH", "")
    kept: list[str] = []
    for item in raw_pp.split(os.pathsep):
        if not item.strip():
            continue
        try:
            if Path(item).expanduser().resolve() == tools_resolved:
                continue
        except OSError:
            continue
        kept.append(item)
    if kept:
        env["PYTHONPATH"] = os.pathsep.join(kept)
    else:
        env.pop("PYTHONPATH", None)
    if extra:
        env.update(extra)
    return env


class _LegacyToolsBlocker(importlib.abc.MetaPathFinder):
    """Fail closed if an isolated candidate tries to import legacy ``tools/`` or ``autocode_cli``."""

    def __init__(self, tools_dir: Path, candidate_dir: Path):
        self.tools_dir = tools_dir.resolve()
        self.candidate_dir = candidate_dir.resolve()

    def find_spec(self, fullname, path=None, target=None):  # noqa: ARG002
        if self.candidate_dir == self.tools_dir:
            return None
        top = fullname.split(".", 1)[0]
        if top == "autocode_cli":
            raise ImportError(f"legacy autocode_cli import blocked under --candidate-package: {fullname}")
        if top == "tools":
            raise ImportError(f"legacy tools import blocked under --candidate-package: {fullname}")
        if (top.startswith("autocode_") or top in ("autopilot", "units")) and not (
            (self.candidate_dir / f"{top}.py").is_file() or (self.candidate_dir / top).is_dir()
        ):
            raise ImportError(
                f"transitive legacy tools/ leakage: flat legacy module import blocked under --candidate-package: {fullname}"
            )
        if path:
            for entry in path:
                try:
                    resolved = Path(entry).resolve()
                except OSError:
                    continue
                if resolved == self.tools_dir or resolved.is_relative_to(self.tools_dir):
                    raise ImportError(f"legacy tools/ path blocked under --candidate-package: {fullname} ({resolved})")
        return None


def _load_isolated_modules(candidate_path: Path, tools_dir: Path) -> ProofModules:
    """Import proof modules strictly from ``candidate_path`` after stripping ``tools_dir``."""
    candidate_resolved = candidate_path.resolve()
    tools_resolved = tools_dir.resolve()
    repo_resolved = REPO_ROOT.resolve()
    if not candidate_resolved.is_dir():
        raise CandidateLoadError(f"candidate package directory does not exist: {candidate_resolved}")

    # Scrub tools/ and REPO_ROOT from sys.path so neither tools.* nor flat legacy modules can resolve.
    cleaned: list[str] = []
    for entry in sys.path:
        if not entry:
            continue
        try:
            resolved = Path(entry).resolve()
        except OSError:
            continue
        if candidate_resolved != tools_resolved and (
            resolved in (tools_resolved, repo_resolved) or resolved.is_relative_to(tools_resolved)
        ):
            continue
        cleaned.append(entry)
    sys.path[:] = cleaned

    if candidate_resolved != tools_resolved:
        for mod_name in list(sys.modules):
            mod = sys.modules.get(mod_name)
            mod_file = getattr(mod, "__file__", None)
            if mod_name == "autocode_cli" or mod_name.startswith("autocode_cli."):
                sys.modules.pop(mod_name, None)
            elif mod_file:
                try:
                    if Path(mod_file).resolve().is_relative_to(tools_resolved):
                        sys.modules.pop(mod_name, None)
                except OSError:
                    pass
        sys.meta_path.insert(0, _LegacyToolsBlocker(tools_resolved, candidate_resolved))

    is_pkg_proof = (candidate_resolved / "__init__.py").is_file() and (candidate_resolved / "proof").is_dir()
    if is_pkg_proof:
        import_root = candidate_resolved.parent
        pkg_name = candidate_resolved.name
        sys.path.insert(0, str(import_root))
        names = {
            "verify": f"{pkg_name}.proof.verify",
            "diff_coverage": f"{pkg_name}.proof.diff_coverage",
            "mutation_check": f"{pkg_name}.proof.mutation_check",
            "proof_stability": f"{pkg_name}.proof.proof_stability",
            "mutants": f"{pkg_name}.proof.mutants",
            "text_mutants": f"{pkg_name}.proof.text_mutants",
        }
    else:
        sys.path.insert(0, str(candidate_resolved))
        names = {
            "verify": "autocode_verify",
            "diff_coverage": "autocode_diff_coverage",
            "mutation_check": "autocode_mutation_check",
            "proof_stability": "autocode_proof_stability",
            "mutants": "autocode_mutants",
            "text_mutants": "autocode_text_mutants",
        }

    loaded: dict[str, Any] = {}
    for attr, mod_name in names.items():
        try:
            mod = importlib.import_module(mod_name)
        except Exception as error:
            raise CandidateLoadError(f"failed to import {mod_name} from {candidate_resolved}: {error}") from error
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            raise CandidateLoadError(f"module {mod_name} has no __file__")
        resolved_file = Path(mod_file).resolve()
        if not resolved_file.is_relative_to(candidate_resolved):
            raise CandidateLoadError(
                f"module {mod_name} resolved outside candidate package ({resolved_file} not in {candidate_resolved})"
            )
        if candidate_resolved != tools_resolved and resolved_file.is_relative_to(tools_resolved):
            raise CandidateLoadError(f"legacy tools/ leakage detected: {mod_name} loaded from {resolved_file}")
        loaded[attr] = mod

    if candidate_resolved != tools_resolved:
        for loaded_name, loaded_mod in list(sys.modules.items()):
            if loaded_name == "__main__":
                continue
            loaded_file = getattr(loaded_mod, "__file__", None)
            if not loaded_file:
                continue
            try:
                resolved_loaded = Path(loaded_file).resolve()
            except OSError:
                continue
            if resolved_loaded.is_relative_to(tools_resolved):
                raise CandidateLoadError(
                    f"transitive legacy tools/ leakage detected: {loaded_name} loaded from {resolved_loaded}"
                )

    return ProofModules(**loaded)


def load(path=REPOS) -> list[dict]:
    """The validated entries of the pinned repository list."""
    entries = json.loads(Path(path).read_text())["repositories"]
    seen = set()
    for entry in entries:
        validate(entry)
        if entry["id"] in seen:
            raise EntryError(f"{entry['id']}: listed twice")
        seen.add(entry["id"])
    return entries


def validate(entry) -> None:
    identity = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(identity, str) or not identity:
        raise EntryError(f"an entry has no id: {entry!r}")
    if identity in (".", "..") or ".." in identity or not re.fullmatch(r"[A-Za-z0-9._-]+", identity):
        raise EntryError(f"{identity!r}: id must match ^[A-Za-z0-9._-]+$ with no path separators or '..'")
    allowed = {"id", "language", "git", "commit", "prepare", "expect", "note", "env", "timeout"}
    if extra := set(entry) - allowed:
        raise EntryError(f"{identity}: unknown keys {sorted(extra)}")
    for key in ("language", "git", "commit"):
        if not isinstance(entry.get(key), str) or not entry[key]:
            raise EntryError(f"{identity}: {key} is required")
    commit = entry["commit"]
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise EntryError(f"{identity}: commit must be a full 40-character hash")
    if not isinstance(entry.get("prepare", []), list) or not all(isinstance(c, str) for c in entry.get("prepare", [])):
        raise EntryError(f"{identity}: prepare is a list of shell commands")
    expect = entry.get("expect")
    if not isinstance(expect, dict) or set(expect) != set(EXPECT_KEYS):
        raise EntryError(f"{identity}: expect needs exactly {', '.join(EXPECT_KEYS)}")
    if expect["base"] not in HEALTH if expect["runner"] is not None else expect["base"] is not None:
        raise EntryError(f"{identity}: expect.base is one of {', '.join(HEALTH)}, or null with no runner")
    if not isinstance(expect["targeted"], bool) or not isinstance(expect["mutation"], bool):
        raise EntryError(f"{identity}: expect.targeted and expect.mutation are true or false")


def _git(cwd, *args, timeout=600):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, timeout=timeout)


def fetch(entry, destination: Path) -> str:
    """A checkout of exactly the pinned commit, as its one commit; returns that commit."""
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    _git(destination, "init", "-q")
    _git(destination, "fetch", "-q", "--depth", "1", entry["git"], entry["commit"])
    _git(destination, "-c", "advice.detachedHead=false", "checkout", "-q", "FETCH_HEAD")
    head = _git(destination, "rev-parse", "HEAD").stdout.strip()
    if head != entry["commit"]:
        raise RuntimeError(f"fetched {head}, pinned {entry['commit']}")
    exclude = destination / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a") as handle:
        handle.write("\n" + "\n".join(LOCAL_IGNORES) + "\n")
    return head


def prepare(entry, checkout: Path, log: Path) -> str | None:
    """Run the entry's prepare commands in the checkout; the failure, or None."""
    env = {**os.environ, **entry.get("env", {})}
    with log.open("w") as handle:
        for command in entry.get("prepare", []):
            handle.write(f"$ {command}\n")
            handle.flush()
            try:
                done = subprocess.run(
                    command,
                    shell=True,
                    cwd=checkout,
                    env=env,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    timeout=PREPARE_SECONDS,
                )
            except subprocess.TimeoutExpired:
                return f"{command}: timed out after {PREPARE_SECONDS}s"
            if done.returncode:
                return f"{command}: exit {done.returncode}"
    return None


def _scratch_run(framework, command, checkout, head, folder: Path, label, timeout, *, modules: ProofModules):
    """``command`` on a clean copy of ``head``, with the checkout's dependencies, as a proof runs it."""
    tree = modules.verify.make_tree(checkout, head, folder / "tree", checkout, {}, dependencies_from=str(checkout))
    try:
        return modules.verify.run_suite(framework, command, tree, folder, label, timeout=timeout), tree
    except BaseException:
        modules.verify.remove_tree(checkout, tree)
        raise


def pick_tests(passed) -> list[str]:
    """Two passing tests, from different files when the suite has more than one: first and last by name."""
    names = sorted(passed)
    if len(names) <= TARGETED_TESTS:
        return names
    return [names[0], names[-1]]


def coverage_details(
    tool, report: Path, tree, *, modules: ProofModules | None = None
) -> tuple[int, dict[str, set[int]]]:
    """Return ``(measured_file_count, executed_lines_by_file)`` from a coverage report."""
    mods = modules or _default_modules()
    listed = subprocess.run(["git", "ls-files"], cwd=tree, capture_output=True, text=True, check=False).stdout
    executed, missing = mods.diff_coverage.parse(tool, report.read_bytes(), tree, listed.splitlines())
    names = set(executed) | set(missing)
    count = sum(1 for name in names if (Path(tree) / name).is_file())
    exec_map = {name: set(lines) for name, lines in (executed or {}).items() if lines and (Path(tree) / name).is_file()}
    return count, exec_map


def coverage_files(tool, report: Path, tree) -> int:
    """How many files of ``tree`` the report measured, read as the proof reads it (``diff_coverage.parse``)."""
    return coverage_details(tool, report, tree)[0]


def _empty_mutation_sample(*, eligible: bool, runner: str | None) -> dict[str, Any]:
    return {
        "eligible": eligible,
        "runner": runner,
        "generated": 0,
        "executed": 0,
        "killed": 0,
        "survived": 0,
        "timeout": 0,
        "not_run": 0,
        "noop": 0,
        "build_skipped": 0,
        "files": [],
        "mutants": [],
    }


def _candidate_product_files(
    tree: Path,
    suffixes: tuple[str, ...],
    executed_lines: dict[str, set[int]],
    *,
    modules: ProofModules,
) -> list[tuple[str, set[int] | None]]:
    """Deterministically order non-test product source files, prioritizing coverage-executed files."""
    listed = subprocess.run(["git", "ls-files"], cwd=tree, capture_output=True, text=True, check=False).stdout
    ignore_roots = tuple(item.rstrip("/") for item in LOCAL_IGNORES)
    root = Path(tree).resolve()

    def _eligible(rel_path: str) -> bool:
        if not rel_path or not rel_path.endswith(suffixes):
            return False
        if rel_path.endswith((".pyi", ".d.ts", ".d.mts", ".d.cts")):
            return False
        parts = Path(rel_path).parts
        if any(part in ignore_roots for part in parts):
            return False
        if modules.verify.is_test_path(rel_path):
            return False
        target = root / rel_path
        return not target.is_symlink() and target.is_file() and target.resolve().is_relative_to(root)

    tracked = sorted({line.strip() for line in listed.splitlines() if _eligible(line.strip())})
    ordered: list[tuple[str, set[int] | None]] = []
    seen_paths: set[str] = set()
    for rel_path in sorted(executed_lines):
        if rel_path in tracked and executed_lines[rel_path]:
            ordered.append((rel_path, set(executed_lines[rel_path])))
            seen_paths.add(rel_path)
    for rel_path in tracked:
        if rel_path not in seen_paths:
            ordered.append((rel_path, None))
    return ordered


@contextlib.contextmanager
def _bounded_python_mutant_memory(*, enabled: bool) -> Any:
    """Cap Linux virtual memory (3 GiB soft RLIMIT_AS) around Python mutant runs so runaway loops raise MemoryError instead of OOM-killing CI runners."""
    if not enabled or sys.platform != "linux":
        yield
        return
    try:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        cap = 3 * 1024 * 1024 * 1024
        if hard != resource.RLIM_INFINITY and hard > 0:
            cap = min(cap, hard)
        if soft == resource.RLIM_INFINITY or soft > cap:
            resource.setrlimit(resource.RLIMIT_AS, (cap, hard))
        changed = True
    except (ImportError, OSError, ValueError):
        changed = False
    try:
        yield
    finally:
        if changed:
            with contextlib.suppress(OSError, ValueError):
                resource.setrlimit(resource.RLIMIT_AS, (soft, hard))


def _sample_outcome(receipt: dict | None, chosen: list[str]) -> str:
    """Compare both engines using their observed tests, independent of their advisory judges."""
    if not receipt or receipt.get("error") or receipt.get("interrupted"):
        return "not_run"
    if receipt.get("timed_out"):
        return "timeout"
    results = receipt.get("results") or {}
    if results.get("collection_errors") or results.get("setup_errors"):
        return "not_run"
    selected = set(chosen)
    code = receipt.get("exit_code")
    if code not in (0, None) and selected.intersection(results.get("failed") or ()):
        return "killed"
    if code == 0 and selected.issubset(results.get("passed") or ()):
        return "survived"
    return "not_run"


def _sample_mutations(
    framework,
    narrowed: str | None,
    chosen: list[str],
    tree: Path,
    folder: Path,
    timeout: int,
    notes: list[str],
    executed_lines: dict[str, set[int]],
    *,
    targeted_ok: bool,
    targeted_seconds: float | None,
    sample_limit: int,
    modules: ProofModules,
) -> tuple[bool, dict[str, Any]]:
    """Generate and execute up to ``sample_limit`` deterministic mutants on ``tree``."""
    mc = modules.mutation_check
    effective_runner = mc.runner_name(framework.name, narrowed or framework.suite)
    eligible = bool(targeted_ok and narrowed and effective_runner in mc.FRAMEWORKS)
    sample = _empty_mutation_sample(eligible=eligible, runner=effective_runner)
    if not eligible or sample_limit <= 0:
        return False, sample

    is_python = effective_runner in mc.PYTHON_FRAMEWORKS
    make = modules.mutants.python_mutants if is_python else modules.text_mutants.text_mutants
    prepare_cmd = mc._proof_environment if is_python else mc._uncached
    suffixes: tuple[str, ...] = (
        (".py",)
        if is_python
        else tuple(
            suffix
            for suffix, kind in modules.text_mutants.LANGUAGES.items()
            if kind == mc.TEXT_FRAMEWORKS[effective_runner]
        )
    )
    forward = effective_runner in mc.FORWARD_TIME
    parse_check = mc.TEXT_FRAMEWORKS.get(effective_runner) == "rb"
    observe_junit = effective_runner in mc.OBSERVED
    root = Path(tree).resolve()

    candidates = _candidate_product_files(root, suffixes, executed_lines, modules=modules)
    planned: list[tuple[str, Path, bytes, os.stat_result, Any]] = []
    # Collect slightly more than sample_limit in case a compiled/text mutant fails to build.
    gather_cap = sample_limit * 3
    for rel_path, covered_lines in candidates:
        if len(planned) >= gather_cap:
            break
        target = root / rel_path
        try:
            source = target.read_bytes()
            times = target.stat()
        except OSError:
            continue
        line_count = source.count(b"\n") + 1
        line_sets = [covered_lines] if covered_lines else [set(range(1, line_count + 1))]
        if covered_lines and len(covered_lines) < line_count:
            line_sets.append(set(range(1, line_count + 1)))
        file_mutants: list[Any] = []
        for target_lines in line_sets:
            try:
                made, _ = make(rel_path, source, target_lines, limit=gather_cap - len(planned))
            except Exception as error:
                notes.append(f"mutation: {rel_path}: {type(error).__name__}: {error}")
                made = []
            if made:
                file_mutants = made
                break
        if not file_mutants:
            continue
        per_file_cap = sample_limit if len(candidates) == 1 else max(2, sample_limit)
        for mutant in file_mutants[:per_file_cap]:
            planned.append((rel_path, target, source, times, mutant))
            if len(planned) >= gather_cap:
                break

    if not planned:
        notes.append(f"mutation: no deterministic mutation sites found for {effective_runner}")
        return False, sample

    mutant_dir = folder / "mutation"
    mutant_dir.mkdir(parents=True, exist_ok=True)
    per_mutant_timeout = min(timeout, max(8, int(max(1.0, float(targeted_seconds or 5.0)) * 6)))
    run_cmd = prepare_cmd(narrowed)
    seen_files: list[str] = []

    for index, (rel_path, target, source, times, mutant) in enumerate(planned, start=1):
        if sample["executed"] >= sample_limit:
            break
        try:
            mutated = modules.mutants.apply(source, mutant)
        except Exception as error:
            notes.append(f"mutation: {rel_path}:{getattr(mutant, 'line', '?')}: apply failed: {error}")
            continue
        sample["generated"] += 1
        if rel_path not in seen_files:
            seen_files.append(rel_path)
        if mutated == source:
            sample["noop"] += 1
            sample["mutants"].append(
                {
                    "id": getattr(mutant, "id", f"{rel_path}:{index}"),
                    "path": rel_path,
                    "line": getattr(mutant, "line", None),
                    "operator": getattr(mutant, "operator", "noop"),
                    "outcome": "noop",
                }
            )
            notes.append(f"mutation: no-op mutant produced identical bytes for {rel_path}")
            continue

        unparsed = False
        receipt = None
        try:
            target.write_bytes(mutated)
            os.utime(
                target,
                ns=(times.st_atime_ns, mc._later(target) if forward else times.st_mtime_ns - index * 1_000_000_000),
            )
            if parse_check:
                parse_receipt = modules.verify.run_command(
                    mc._parse_command(narrowed, rel_path), root, mutant_dir / f"parse-{index:02d}.log", timeout=30
                )
                unparsed = mc._did_not_parse(parse_receipt)
            if not unparsed:
                with _bounded_python_mutant_memory(enabled=is_python):
                    receipt = modules.verify.run_suite(
                        framework, run_cmd, root, mutant_dir, f"mutant-{index:02d}", timeout=per_mutant_timeout
                    )
        finally:
            target.write_bytes(source)
            os.utime(target, ns=(times.st_atime_ns, mc._later(target) if forward else times.st_mtime_ns))

        if unparsed:
            sample["build_skipped"] += 1
            continue
        if not is_python and (mc._did_not_build(receipt) or (observe_junit and mc._wrote_no_report(receipt))):
            sample["build_skipped"] += 1
            continue

        outcome = _sample_outcome(receipt, chosen)
        sample["executed"] += 1
        if outcome in ("killed", "survived", "timeout", "not_run"):
            sample[outcome] += 1
        sample["mutants"].append(
            {
                "id": getattr(mutant, "id", f"{rel_path}:{index}"),
                "path": rel_path,
                "line": getattr(mutant, "line", None),
                "operator": getattr(mutant, "operator", "unknown"),
                "outcome": outcome,
            }
        )

    sample["files"] = seen_files
    passed_gate = bool(
        eligible
        and sample["generated"] > 0
        and sample["executed"] > 0
        and (sample["killed"] + sample["survived"] + sample["timeout"]) > 0
        and sample["noop"] == 0
    )
    return passed_gate, sample


def _observe_with_modules(
    entry: dict,
    out: Path,
    *,
    modules: ProofModules,
    mutation_samples: int = MUTATION_SAMPLES,
) -> dict:
    """Every step's observation for one repository using ``modules``; never raises for a step that fails."""
    timeout = int(entry.get("timeout", SUITE_SECONDS))
    folder = out / entry["id"]
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    checkout = folder / "checkout"
    seen: dict[str, Any] = {"id": entry["id"], "language": entry["language"], "notes": []}
    started = time.monotonic()
    try:
        head = fetch(entry, checkout)
    except (subprocess.SubprocessError, OSError, RuntimeError) as error:
        seen["error"] = f"fetch: {getattr(error, 'stderr', '') or error}".strip()
        return seen
    if failure := prepare(entry, checkout, folder / "prepare.log"):
        seen["error"] = f"prepare: {failure} (see {folder / 'prepare.log'})"
        return seen
    seen["prepare_seconds"] = round(time.monotonic() - started, 1)

    framework = modules.verify.detect_framework(checkout)
    seen["runner"] = framework.name if framework else None
    seen["command"] = framework.suite if framework else None
    if framework is None:
        seen.update(
            base=None,
            targeted=False,
            mutation=False,
            mutation_sample=_empty_mutation_sample(eligible=False, runner=None),
            coverage=None,
        )
        return seen

    base = modules.verify.baseline(
        checkout,
        head,
        folder / "base",
        framework=framework,
        suite_command=framework.suite,
        timeout=timeout,
        dependencies_from=str(checkout),
    )
    receipt = base["receipt"]
    results = receipt.get("results") or {}
    seen["base"] = base["health"]
    seen["base_seconds"] = receipt.get("duration_seconds")
    seen["tests"] = {key: len(results.get(key) or []) for key in ("passed", "failed", "skipped")}
    seen["base_log"] = receipt.get("output")
    if base["health"] != "passing" and receipt.get("tail"):
        seen["notes"].append("base tail: " + receipt["tail"][-TAIL_CHARACTERS:])

    chosen = pick_tests(results.get("passed") or [])
    narrowed = (
        modules.proof_stability.narrow(framework.name, framework.suite, chosen, tree=checkout) if chosen else None
    )
    seen["targeted_tests"] = chosen
    seen["targeted_command"] = narrowed
    seen["targeted"] = False
    seen["coverage"] = None
    executed_lines: dict[str, set[int]] = {}
    if narrowed:
        receipt, tree = _scratch_run(
            framework, narrowed, checkout, head, folder / "targeted", "targeted", timeout, modules=modules
        )
        try:
            reported = receipt.get("results") or {}
            passed = set(reported.get("passed") or [])
            seen["targeted"] = receipt["exit_code"] == 0 and set(chosen) <= passed
            if not seen["targeted"]:
                seen["notes"].append(
                    f"targeted: exit {receipt['exit_code']}, passed {sorted(passed)[:5]}, "
                    f"failed {(reported.get('failed') or [])[:5]}; tail: {(receipt.get('tail') or '')[-400:]}"
                )
            spec = modules.diff_coverage.prepare(framework, narrowed, tree, folder / "coverage")
            if spec is not None:
                seen["coverage"], executed_lines = _coverage(
                    spec, tree, folder / "coverage", timeout, seen["notes"], modules=modules
                )
            seen["mutation"], seen["mutation_sample"] = _sample_mutations(
                framework,
                narrowed,
                chosen,
                tree,
                folder,
                timeout,
                seen["notes"],
                executed_lines,
                targeted_ok=seen["targeted"],
                targeted_seconds=receipt.get("duration_seconds"),
                sample_limit=mutation_samples,
                modules=modules,
            )
        finally:
            modules.verify.remove_tree(checkout, tree)
    else:
        if chosen:
            seen["notes"].append(f"targeted: {framework.name} could not narrow {framework.suite!r}")
        if base["health"] in ("passing", "failing_tests"):
            seen["coverage"] = _suite_coverage(
                framework, checkout, head, folder, timeout, seen["notes"], modules=modules
            )
        seen["mutation"], seen["mutation_sample"] = (
            False,
            _empty_mutation_sample(
                eligible=False,
                runner=modules.mutation_check.runner_name(framework.name, framework.suite),
            ),
        )
    seen["seconds"] = round(time.monotonic() - started, 1)
    return seen


def observe_in_isolated_worker(
    entry: dict,
    out: Path,
    candidate_package: Path,
    *,
    mutation_samples: int = MUTATION_SAMPLES,
) -> dict:
    """Run ``observe`` inside an isolated subprocess with ``tools/`` stripped and blocked."""
    out.mkdir(parents=True, exist_ok=True)
    payload_file = out / f".worker-payload-{entry['id']}.json"
    result_file = out / f".worker-result-{entry['id']}.json"
    payload_file.write_text(
        json.dumps(
            {
                "entry": entry,
                "out": str(out.resolve()),
                "candidate_package": str(candidate_package.resolve()),
                "tools_dir": str(HERE.resolve()),
                "mutation_samples": mutation_samples,
                "result_file": str(result_file.resolve()),
            }
        ),
        encoding="utf-8",
    )
    script = str(Path(__file__).resolve())
    try:
        proc = subprocess.run(
            [sys.executable, "-I", script, "_worker", str(payload_file.resolve())],
            capture_output=True,
            text=True,
            env=_sanitized_worker_env(),
            timeout=PREPARE_SECONDS + SUITE_SECONDS * 2,
            check=False,
        )
        if proc.returncode != 0 or not result_file.is_file():
            detail = (proc.stderr or proc.stdout or f"worker exit {proc.returncode}").strip()
            return {
                "id": entry["id"],
                "language": entry["language"],
                "notes": [],
                "error": f"candidate_worker: {detail[-TAIL_CHARACTERS:]}",
            }
        return json.loads(result_file.read_text(encoding="utf-8"))
    finally:
        payload_file.unlink(missing_ok=True)
        result_file.unlink(missing_ok=True)


def observe(
    entry: dict,
    out: Path,
    *,
    candidate_package: Path | None = None,
    mutation_samples: int = MUTATION_SAMPLES,
) -> dict:
    """Every step's observation for one repository; never raises for a step that fails."""
    if candidate_package is not None:
        return observe_in_isolated_worker(entry, out, candidate_package, mutation_samples=mutation_samples)
    return _observe_with_modules(entry, out, modules=_default_modules(), mutation_samples=mutation_samples)


def _suite_coverage(framework, checkout, head, folder: Path, timeout, notes, *, modules: ProofModules) -> str | None:
    """Coverage of the whole suite's command, which the proof measures when no test can be narrowed to."""
    # A native tool (JaCoCo, gcov) reads what the command's own run left, so the suite runs first on the copy.
    _, tree = _scratch_run(
        framework, framework.suite, checkout, head, folder / "suite", "suite", timeout, modules=modules
    )
    try:
        spec = modules.diff_coverage.prepare(framework, framework.suite, tree, folder / "coverage")
        if spec is None:
            return None
        tool, _ = _coverage(spec, tree, folder / "coverage", timeout, notes, modules=modules)
        return tool
    finally:
        modules.verify.remove_tree(checkout, tree)


def _coverage(
    spec, tree, folder: Path, timeout, notes, *, modules: ProofModules
) -> tuple[str | None, dict[str, set[int]]]:
    report = Path(spec["report"])
    report.unlink(missing_ok=True)
    modules.verify.run_command(spec["command"], tree, folder / "run.log", timeout=timeout)
    if spec["finalize"]:
        modules.verify.run_command(spec["finalize"], tree, folder / "report.log", timeout=timeout)
    if not report.is_file():
        notes.append(f"coverage: {spec['tool']} wrote no report")
        return None, {}
    try:
        measured, executed_lines = coverage_details(spec["tool"], report, tree, modules=modules)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        notes.append(f"coverage: {spec['tool']} report unreadable: {error}")
        return None, {}
    if not measured:
        notes.append(f"coverage: {spec['tool']} measured no file of the checkout")
        return None, {}
    return spec["tool"], executed_lines


def _make_canary_repo(root: Path) -> dict:
    """Create a deterministic local Python Git repo where real mutations are guaranteed to be killed."""
    repo = root / "canary-repo"
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "calc.py").write_text(
        textwrap.dedent(
            """\
            def clamp(value: int, low: int, high: int) -> int:
                if value < low:
                    return low
                if value > high:
                    return high
                return value
            """
        ),
        encoding="utf-8",
    )
    (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        textwrap.dedent(
            """\
            import unittest

            import calc


            class ClampTests(unittest.TestCase):
                def test_below_low(self):
                    self.assertEqual(calc.clamp(-5, 0, 10), 0)

                def test_at_low_boundary(self):
                    self.assertEqual(calc.clamp(0, 0, 10), 0)

                def test_above_high(self):
                    self.assertEqual(calc.clamp(25, 0, 10), 10)

                def test_inside_range(self):
                    self.assertEqual(calc.clamp(4, 0, 10), 4)
            """
        ),
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    for args in (
        ["init", "-q"],
        ["config", "uploadpack.allowAnySHA1InWant", "true"],
        ["add", "."],
        ["commit", "-qm", "canary"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()
    return {
        "id": "gate1-canary",
        "language": "python",
        "git": repo.as_uri(),
        "commit": commit,
        "prepare": [],
        "expect": {"runner": "unittest", "base": "passing", "targeted": True, "mutation": True, "coverage": None},
    }


def _build_zero_kill_candidate(dest: Path, *, mode: str = "noop") -> Path:
    """Create a minimal, self-contained ``candidate/proof/`` package whose mutator yields zero kills.

    Exercises the exact ``src/autocode/proof/`` package layout with zero legacy ``tools/`` imports.
    ``mode="noop"`` returns unchanged bytes; ``mode="comment"`` appends a harmless comment so bytes
    differ yet every test still passes (0 kills).
    """
    pkg = dest / "cand_autocode"
    proof = pkg / "proof"
    proof.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (proof / "__init__.py").write_text("", encoding="utf-8")

    (proof / "verify.py").write_text(
        textwrap.dedent(
            """\
            from __future__ import annotations
            import re, shlex, shutil, subprocess, sys, time
            from dataclasses import dataclass
            from pathlib import Path

            @dataclass(frozen=True)
            class Framework:
                name: str
                suite: str

            def detect_framework(checkout: Path) -> Framework:
                return Framework(name="unittest", suite=f"{sys.executable} -m unittest discover -v")

            def is_test_path(path: str) -> bool:
                p = Path(path)
                return p.name.startswith("test_") or "tests" in p.parts

            def make_tree(checkout, head, dest, *_args, **_kwargs) -> Path:
                dest = Path(dest)
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(checkout, dest)
                return dest

            def remove_tree(_checkout, tree) -> None:
                shutil.rmtree(tree, ignore_errors=True)

            def _parse_unittest(output: str) -> dict[str, list[str]]:
                passed, failed, skipped = [], [], []
                for line in output.splitlines():
                    m = re.match(r"^(\\S+) \\(([^)]+)\\) \\.\\.\\. (ok|FAIL|ERROR|skipped)", line.strip())
                    if not m:
                        continue
                    name = m.group(2) if m.group(2).endswith(f".{m.group(1)}") else f"{m.group(2)}.{m.group(1)}"
                    status = m.group(3)
                    if status == "ok":
                        passed.append(name)
                    elif status == "skipped":
                        skipped.append(name)
                    else:
                        failed.append(name)
                return {"passed": passed, "failed": failed, "skipped": skipped}

            def run_suite(framework, command, tree, folder, label, *, timeout=60) -> dict:
                Path(folder).mkdir(parents=True, exist_ok=True)
                started = time.monotonic()
                proc = subprocess.run(
                    shlex.split(command), cwd=tree, capture_output=True, text=True, timeout=timeout, check=False
                )
                combined = (proc.stdout or "") + "\\n" + (proc.stderr or "")
                log = Path(folder) / f"{label}.log"
                log.write_text(combined, encoding="utf-8")
                return {
                    "exit_code": proc.returncode,
                    "duration_seconds": round(time.monotonic() - started, 3),
                    "output": str(log),
                    "tail": combined[-500:],
                    "results": _parse_unittest(combined),
                    "command": command,
                }

            def baseline(checkout, head, folder, *, framework, suite_command, timeout=60, **_kwargs) -> dict:
                tree = make_tree(checkout, head, Path(folder) / "tree")
                try:
                    receipt = run_suite(framework, suite_command, tree, folder, "base", timeout=timeout)
                finally:
                    remove_tree(checkout, tree)
                return {"health": "passing" if receipt["exit_code"] == 0 else "failing", "receipt": receipt}

            def run_command(command, tree, log_path, *, timeout=60) -> dict:
                proc = subprocess.run(
                    shlex.split(command), cwd=tree, capture_output=True, text=True, timeout=timeout, check=False
                )
                Path(log_path).write_text((proc.stdout or "") + (proc.stderr or ""), encoding="utf-8")
                return {"exit_code": proc.returncode, "output": str(log_path)}
            """
        ),
        encoding="utf-8",
    )
    (proof / "proof_stability.py").write_text(
        textwrap.dedent(
            """\
            from __future__ import annotations
            def narrow(framework_name: str, suite: str, tests: list[str], *, tree=None) -> str | None:
                if not tests:
                    return None
                return suite + "".join(f" -k {name}" for name in tests)
            """
        ),
        encoding="utf-8",
    )
    (proof / "diff_coverage.py").write_text(
        textwrap.dedent(
            """\
            from __future__ import annotations
            def prepare(*_args, **_kwargs):
                return None
            def parse(*_args, **_kwargs):
                return {}, {}
            """
        ),
        encoding="utf-8",
    )
    (proof / "text_mutants.py").write_text(
        textwrap.dedent(
            """\
            from __future__ import annotations
            LANGUAGES: dict[str, str] = {}
            def text_mutants(*_args, **_kwargs):
                return [], []
            """
        ),
        encoding="utf-8",
    )
    (proof / "mutation_check.py").write_text(
        textwrap.dedent(
            """\
            from __future__ import annotations
            import time
            PYTHON_FRAMEWORKS = ("unittest", "pytest")
            TEXT_FRAMEWORKS: dict[str, str] = {}
            FRAMEWORKS = PYTHON_FRAMEWORKS
            FORWARD_TIME: frozenset[str] = frozenset()
            OBSERVED: frozenset[str] = frozenset()
            def runner_name(name, _cmd=None):
                return name
            def _proof_environment(cmd):
                return cmd
            def _uncached(cmd):
                return cmd
            def _later(target):
                return max(time.time_ns(), target.stat().st_mtime_ns) + 1_000_000_000
            def _did_not_build(_receipt):
                return False
            def _wrote_no_report(_receipt):
                return False
            def _parse_command(cmd, path):
                return cmd
            def _did_not_parse(_receipt):
                return False
            def judge(receipt, tests):
                if not receipt:
                    return "not_run", []
                res = receipt.get("results") or {}
                failed = set(res.get("failed") or [])
                passed = set(res.get("passed") or [])
                if failed or receipt.get("exit_code") != 0:
                    return "killed", []
                kept = [t for t in tests if t in passed]
                return ("survived", kept) if kept else ("not_run", [])
            """
        ),
        encoding="utf-8",
    )
    apply_body = "return source" if mode == "noop" else "return source + b'\\n# harmless comment mutation\\n'"
    (proof / "mutants.py").write_text(
        textwrap.dedent(
            f"""\
            from __future__ import annotations
            import hashlib
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Mutant:
                id: str
                path: str
                line: int
                end_line: int
                operator: str
                before: str
                after: str
                start: int
                end: int
                replacement: bytes
                source_sha256: str

            def apply(source: bytes, mutant: Mutant) -> bytes:
                {apply_body}

            def python_mutants(path: str, source_bytes: bytes, changed_lines, limit: int | None = None):
                digest = hashlib.sha256(source_bytes).hexdigest()
                return [
                    Mutant(
                        id=f"{{path}}:1:{mode}:1",
                        path=path,
                        line=1,
                        end_line=1,
                        operator="{mode}",
                        before="x",
                        after="x",
                        start=0,
                        end=0,
                        replacement=b"",
                        source_sha256=digest,
                    )
                ], []
            """
        ),
        encoding="utf-8",
    )
    return pkg


def _canary_killed(seen: dict[str, Any]) -> bool:
    """True only when the candidate passed the canary repo AND actually killed >= 1 mutant."""
    sample = seen.get("mutation_sample") or {}
    return bool(
        not seen.get("error")
        and seen.get("runner") == "unittest"
        and seen.get("base") == "passing"
        and seen.get("targeted") is True
        and seen.get("mutation") is True
        and sample.get("executed", 0) >= 1
        and sample.get("killed", 0) >= 1
        and sample.get("noop", 0) == 0
    )


def run_negative_controls(
    out: Path,
    *,
    candidate_package: Path | None = None,
    mutation_samples: int = MUTATION_SAMPLES,
) -> dict[str, Any]:
    """Run mandatory Gate 1 negative-control pre-checks (and positive canary when candidate is given).

    Proves:
      1. ``import_broken_candidate`` exits nonzero / reports load failure.
      2. ``legacy_tools_leak_candidate`` attempting to import ``tools/`` or ``autocode_cli`` exits nonzero.
      3. ``zero_kill_noop_mutator`` fixture (identical bytes) fails Gate 1 canary.
      4. ``zero_kill_surviving_mutator`` fixture (harmless comment edit, 0 kills) fails Gate 1 canary.
      5. ``positive_canary`` (for the real candidate under test) kills >= 1 mutant on the canary repo.
    """
    out.mkdir(parents=True, exist_ok=True)
    checks: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="setup-sweep-neg-") as td:
        tmp = Path(td)
        canary = _make_canary_repo(tmp)

        # Negative Control 1: Import-broken candidate (syntax error / missing modules).
        broken_pkg = tmp / "broken_candidate"
        broken_pkg.mkdir()
        (broken_pkg / "autocode_verify.py").write_text("def broken(:\n", encoding="utf-8")
        seen_broken = observe_in_isolated_worker(
            canary, tmp / "out-broken", broken_pkg, mutation_samples=mutation_samples
        )
        broken_failed = bool(seen_broken.get("error"))
        checks["import_broken_candidate"] = {
            "passed": broken_failed,
            "expected": "nonzero_error",
            "error": seen_broken.get("error"),
        }

        # Negative Control 2: Candidate trying to fall back to legacy tools/ or autocode_cli.
        leak_pkg = tmp / "leak_candidate"
        leak_pkg.mkdir()
        (leak_pkg / "autocode_verify.py").write_text("import autocode_cli.autocode_verify as _leak\n", encoding="utf-8")
        seen_leak = observe_in_isolated_worker(canary, tmp / "out-leak", leak_pkg, mutation_samples=mutation_samples)
        leak_blocked = bool(seen_leak.get("error")) and "blocked" in str(seen_leak.get("error")).lower()
        checks["legacy_tools_leak_candidate"] = {
            "passed": leak_blocked,
            "expected": "legacy_import_blocked",
            "error": seen_leak.get("error"),
        }

        # Negative Control 3a: Zero-kill no-op mutator fixture (unchanged bytes).
        noop_pkg = _build_zero_kill_candidate(tmp / "noop_candidate", mode="noop")
        seen_noop = observe_in_isolated_worker(canary, tmp / "out-noop", noop_pkg, mutation_samples=mutation_samples)
        noop_sample = seen_noop.get("mutation_sample") or {}
        noop_rejected = (
            not _canary_killed(seen_noop)
            and not seen_noop.get("error")
            and seen_noop.get("targeted") is True
            and seen_noop.get("mutation") is False
            and noop_sample.get("killed", 0) == 0
            and noop_sample.get("noop", 0) >= 1
        )
        checks["zero_kill_noop_mutator"] = {
            "passed": noop_rejected,
            "expected": "mutation_false_and_zero_kills",
            "mutation": seen_noop.get("mutation"),
            "mutation_sample": noop_sample,
            "error": seen_noop.get("error"),
        }

        # Negative Control 3b: Zero-kill surviving mutator fixture (mutates bytes without breaking behavior).
        surv_pkg = _build_zero_kill_candidate(tmp / "surv_candidate", mode="comment")
        seen_surv = observe_in_isolated_worker(canary, tmp / "out-surv", surv_pkg, mutation_samples=mutation_samples)
        surv_sample = seen_surv.get("mutation_sample") or {}
        surv_rejected = (
            not _canary_killed(seen_surv)
            and not seen_surv.get("error")
            and seen_surv.get("targeted") is True
            and surv_sample.get("executed", 0) >= 1
            and surv_sample.get("killed", 0) == 0
        )
        checks["zero_kill_surviving_mutator"] = {
            "passed": surv_rejected,
            "expected": "canary_rejected_zero_kills",
            "mutation": seen_surv.get("mutation"),
            "mutation_sample": surv_sample,
            "error": seen_surv.get("error"),
        }

        # Positive Canary: verify the actual candidate kills >= 1 mutant on the canary repo.
        target_pkg = candidate_package if candidate_package is not None else HERE
        seen_pos = (
            observe_in_isolated_worker(canary, tmp / "out-pos", target_pkg, mutation_samples=mutation_samples)
            if candidate_package is not None
            else _observe_with_modules(
                canary, tmp / "out-pos", modules=_default_modules(), mutation_samples=mutation_samples
            )
        )
        pos_sample = seen_pos.get("mutation_sample") or {}
        checks["positive_canary"] = {
            "passed": _canary_killed(seen_pos),
            "expected": "mutation_true_and_killed_ge_1",
            "runner": seen_pos.get("runner"),
            "base": seen_pos.get("base"),
            "targeted": seen_pos.get("targeted"),
            "mutation": seen_pos.get("mutation"),
            "mutation_sample": pos_sample,
            "error": seen_pos.get("error"),
        }

    all_passed = all(row["passed"] for row in checks.values())
    report = {"passed": all_passed, "checks": checks}
    (out / "negative_controls.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def summarize_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Compute Gate 1 aggregate counts across a sweep's result rows."""
    eligible = 0
    executed = 0
    killed = 0
    for row in rows:
        sample = row.get("mutation_sample")
        if isinstance(sample, dict):
            if sample.get("eligible"):
                eligible += 1
            if sample.get("executed", 0) > 0 and sample.get("noop", 0) == 0:
                executed += 1
            if sample.get("killed", 0) > 0:
                killed += 1
        elif row.get("mutation"):
            eligible += 1
            executed += 1
    return {
        "total_repos": len(rows),
        "passing_base_repos": sum(1 for row in rows if row.get("base") == "passing"),
        "targeted_repos": sum(1 for row in rows if row.get("targeted") is True),
        "eligible_mutation_repos": eligible,
        "executed_mutant_repos": executed,
        "killed_mutant_repos": killed,
        "coverage_repos": sum(1 for row in rows if bool(row.get("coverage"))),
        "problem_repos": sum(1 for row in rows if row.get("problems") or row.get("error")),
    }


def compare_parity(baseline_rows: list[dict[str, Any]], candidate_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Gate 1 parity judgment: non-regression on eligible/executed/killed mutant counts and per-repo metrics."""
    base_counts = summarize_counts(baseline_rows)
    cand_counts = summarize_counts(candidate_rows)
    regressions: list[str] = []

    for metric in ("eligible_mutation_repos", "executed_mutant_repos", "killed_mutant_repos", "targeted_repos"):
        if cand_counts[metric] < base_counts[metric]:
            regressions.append(f"{metric}: candidate {cand_counts[metric]} < baseline {base_counts[metric]}")

    base_by_id = {row["id"]: row for row in baseline_rows if isinstance(row, dict) and row.get("id")}
    cand_by_id = {row["id"]: row for row in candidate_rows if isinstance(row, dict) and row.get("id")}
    missing_ids = sorted(set(base_by_id) - set(cand_by_id))
    for repo_id in missing_ids:
        regressions.append(f"{repo_id}: missing from candidate results")

    for repo_id in sorted(set(base_by_id) & set(cand_by_id)):
        b = base_by_id[repo_id]
        c = cand_by_id[repo_id]
        if c.get("error") and not b.get("error"):
            regressions.append(f"{repo_id}: candidate error ({c['error']})")
            continue
        if b.get("runner") is not None and c.get("runner") != b.get("runner"):
            regressions.append(f"{repo_id}: runner regressed ({b.get('runner')!r} -> {c.get('runner')!r})")
        if b.get("base") == "passing" and c.get("base") != "passing":
            regressions.append(f"{repo_id}: base health regressed ({b.get('base')!r} -> {c.get('base')!r})")
        if b.get("targeted") is True and c.get("targeted") is not True:
            regressions.append(f"{repo_id}: targeted regressed (True -> {c.get('targeted')!r})")
        if b.get("mutation") is True and c.get("mutation") is not True:
            regressions.append(f"{repo_id}: mutation regressed (True -> {c.get('mutation')!r})")
        elif b.get("mutation") is True and (
            b.get("mutation_sample") is None or b["mutation_sample"].get("killed", 0) > 0
        ):
            c_sample = c.get("mutation_sample")
            if (c_sample or {}).get("killed", 0) < 1:
                regressions.append(f"{repo_id}: mutation_sample killed 0 mutants (expected >= 1)")
        if b.get("coverage") and not c.get("coverage"):
            regressions.append(f"{repo_id}: coverage regressed ({b.get('coverage')!r} -> {c.get('coverage')!r})")

    return {
        "passed": not regressions,
        "baseline_counts": base_counts,
        "candidate_counts": cand_counts,
        "regressions": regressions,
    }


def differences(entry, seen) -> list[str]:
    """What the sweep saw that the entry does not expect."""
    if "error" in seen:
        return [seen["error"]]
    return [
        f"{key}: expected {entry['expect'][key]!r}, saw {seen.get(key)!r}"
        for key in EXPECT_KEYS
        if seen.get(key) != entry["expect"][key]
    ]


def prepare_tail(log: Path) -> str:
    """The end of a repository's prepare log, for a difference: what it installed, and what it skipped."""
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return "prepare tail: no prepare log"
    return "prepare tail: " + (text[-TAIL_CHARACTERS:] or "(empty)")


def _format_mutation_cell(seen: dict[str, Any]) -> str:
    sample = seen.get("mutation_sample")
    if isinstance(sample, dict) and sample.get("executed", 0) > 0:
        return f"{seen.get('mutation')} ({sample.get('killed', 0)}/{sample.get('executed', 0)} killed)"
    return str(seen.get("mutation"))


def table(rows) -> str:
    lines = [
        "| Repository | Language | Runner | Base | Tests passed | Targeted | Mutation | Coverage | Result |",
        "| --- | --- | --- | --- | ---: | --- | --- | --- | --- |",
    ]
    for entry, seen, problems in rows:
        tests = (seen.get("tests") or {}).get("passed", "")
        result = "ok" if not problems else "**" + "; ".join(problems).replace("|", "\\|")[:300] + "**"
        lines.append(
            f"| {entry['id']} | {entry['language']} | {seen.get('runner')} | {seen.get('base')} | {tests} | "
            f"{seen.get('targeted')} | {_format_mutation_cell(seen)} | {seen.get('coverage')} | {result} |"
        )
    return "\n".join(lines)


def select(entries, only=(), languages=(), shard=None) -> list[dict]:
    chosen = [e for e in entries if (not only or e["id"] in only) and (not languages or e["language"] in languages)]
    if only and (missing := set(only) - {e["id"] for e in entries}):
        raise EntryError(f"no entry named {', '.join(sorted(missing))}")
    if shard:
        index, total = shard
        chosen = chosen[index - 1 :: total]
    return chosen


def _shard(text):
    index, _, total = text.partition("/")
    index, total = int(index), int(total)
    if not 1 <= index <= total:
        raise argparse.ArgumentTypeError("shard is I/N with 1 <= I <= N")
    return index, total


def _run_worker(payload_path: Path) -> int:
    """Internal isolated worker entry point (invoked with ``python -I`` and ``tools/`` scrubbed)."""
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    candidate_pkg = Path(payload["candidate_package"])
    tools_dir = Path(payload["tools_dir"])
    modules = _load_isolated_modules(candidate_pkg, tools_dir)
    seen = _observe_with_modules(
        payload["entry"],
        Path(payload["out"]),
        modules=modules,
        mutation_samples=int(payload.get("mutation_samples", MUTATION_SAMPLES)),
    )
    Path(payload["result_file"]).write_text(json.dumps(seen, indent=2) + "\n", encoding="utf-8")
    return 0


def main(argv=None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if len(raw_argv) == 2 and raw_argv[0] == "_worker":
        try:
            return _run_worker(Path(raw_argv[1]))
        except Exception as error:
            print(f"setup_sweep worker error: {type(error).__name__}: {error}", file=sys.stderr)
            return 2

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="fetch, prepare and observe the selected repositories")
    run.add_argument("--repos", type=Path, default=REPOS)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--only", action="append", default=[])
    run.add_argument("--language", action="append", default=[])
    run.add_argument("--shard", type=_shard)
    run.add_argument("--keep", action="store_true", help="keep each checkout and its evidence")
    run.add_argument(
        "--candidate-package",
        type=Path,
        default=None,
        help="candidate package root (e.g. src/autocode) evaluated in isolation with tools/ stripped from PYTHONPATH",
    )
    run.add_argument(
        "--baseline-results",
        type=Path,
        default=None,
        help="legacy tools/ results.json to gate parity (non-regression of eligible/executed/killed mutant repos)",
    )
    run.add_argument(
        "--mutation-samples",
        type=int,
        default=MUTATION_SAMPLES,
        help=f"deterministic sampled mutants executed per mutation-eligible repository (default: {MUTATION_SAMPLES})",
    )
    run.add_argument(
        "--skip-negative-controls",
        action="store_true",
        help="skip mandatory Gate 1 negative-control pre-checks (debugging only)",
    )

    neg = sub.add_parser(
        "negative-controls",
        help="run mandatory Gate 1 negative-control pre-checks (broken import, tools/ leak, zero-kill mutator)",
    )
    neg.add_argument("--out", type=Path, required=True)
    neg.add_argument("--candidate-package", type=Path, default=None)
    neg.add_argument("--mutation-samples", type=int, default=MUTATION_SAMPLES)

    cmp_cmd = sub.add_parser("compare", help="compare baseline tools/ results.json against candidate results.json")
    cmp_cmd.add_argument("--baseline", type=Path, required=True)
    cmp_cmd.add_argument("--candidate", type=Path, required=True)

    listing = sub.add_parser("list", help="print the pinned repositories")
    listing.add_argument("--repos", type=Path, default=REPOS)

    args = parser.parse_args(raw_argv)

    if args.command == "list":
        entries = load(args.repos)
        for entry in entries:
            print(f"{entry['id']:32} {entry['language']:11} {entry['git']}@{entry['commit'][:12]}")
        return 0

    if args.command == "negative-controls":
        report = run_negative_controls(
            args.out.resolve(),
            candidate_package=args.candidate_package,
            mutation_samples=args.mutation_samples,
        )
        print(json.dumps(report, indent=2))
        return 0 if report["passed"] else 1

    if args.command == "compare":
        base_rows = json.loads(args.baseline.read_text(encoding="utf-8"))
        cand_rows = json.loads(args.candidate.read_text(encoding="utf-8"))
        parity = compare_parity(base_rows, cand_rows)
        print(json.dumps(parity, indent=2))
        return 0 if parity["passed"] else 1

    entries = load(args.repos)
    chosen = select(entries, args.only, args.language, args.shard)
    args.out.mkdir(parents=True, exist_ok=True)
    out_resolved = args.out.resolve()

    try:
        cand_meta = candidate_identity(args.candidate_package)
    except CandidateLoadError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    neg_report = None
    if args.candidate_package is not None and not args.skip_negative_controls:
        neg_report = run_negative_controls(
            out_resolved,
            candidate_package=args.candidate_package,
            mutation_samples=args.mutation_samples,
        )
        if not neg_report["passed"]:
            print("Gate 1 negative-control pre-checks FAILED:", file=sys.stderr)
            print(json.dumps(neg_report, indent=2), file=sys.stderr)
            return 1

    rows = []
    for entry in chosen:
        print(f"== {entry['id']}", flush=True)
        seen = observe(
            entry,
            out_resolved,
            candidate_package=args.candidate_package,
            mutation_samples=args.mutation_samples,
        )
        seen["candidate_package"] = cand_meta["package"]
        seen["candidate_tree_sha"] = cand_meta["git_tree_sha"]
        problems = differences(entry, seen)
        if problems and ((args.out / entry["id"] / "prepare.log").is_file() or "error" not in seen):
            seen["notes"].append(prepare_tail(args.out / entry["id"] / "prepare.log"))
        rows.append((entry, seen, problems))
        print(json.dumps({**seen, "problems": problems}, indent=2), flush=True)
        if not args.keep:
            shutil.rmtree(args.out / entry["id"] / "checkout", ignore_errors=True)

    result_rows = [{**seen, "problems": problems} for _, seen, problems in rows]
    (args.out / "results.json").write_text(json.dumps(result_rows, indent=2) + "\n", encoding="utf-8")

    parity_report = None
    if args.baseline_results is not None:
        base_rows = json.loads(args.baseline_results.read_text(encoding="utf-8"))
        parity_report = compare_parity(base_rows, result_rows)

    manifest = {
        "candidate": cand_meta,
        "mutation_samples": args.mutation_samples,
        "counts": summarize_counts(result_rows),
        "negative_controls": neg_report,
        "parity": parity_report,
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    summary = table(rows)
    (args.out / "summary.md").write_text(summary + "\n", encoding="utf-8")
    print(summary)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step_summary, "a") as handle:
            handle.write(summary + "\n")

    failed = [entry["id"] for entry, _, problems in rows if problems]
    print(
        f"{len(rows) - len(failed)} of {len(rows)} repositories as expected"
        + (f"; differ: {', '.join(failed)}" if failed else "")
    )
    if parity_report is not None and not parity_report["passed"]:
        print("Gate 1 parity FAILED:", json.dumps(parity_report["regressions"]), file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
