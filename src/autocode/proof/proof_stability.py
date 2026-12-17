"""Proving-test stability classification and multi-language command narrowing.

Selects individual proving tests across Python (``unittest`` / ``pytest``), Go,
Node ``node:test``, Vitest, Jest, Mocha, Cargo, RSpec, and Minitest, and classifies
repeated run outcomes (``pass``, ``fail``, ``unstable``, ``unrepeated``).

Zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .verify import node_test_step

REPEATS = 3
_SHELL_META = set(";&|<>`$\n")
_GO_TEST_NAME_RE = re.compile(r"^(?:Test|Example|Fuzz)[A-Za-z0-9_]*$")
_JS_REGEX_META_RE = re.compile(r"([.*+?^${}()|[\]\\])")


def _has_shell_meta(command: str) -> bool:
    in_single = False
    in_double = False
    escape = False
    for ch in command:
        if escape:
            escape = False
            continue
        if ch == "\\" and not in_single:
            escape = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if not in_single and not in_double and ch in _SHELL_META:
            return True
    return False


def outcome_of(receipt: Mapping[str, Any] | None, test: str) -> str:
    """Return ``'pass'``, ``'fail'``, or ``'missing'`` for ``test`` in ``receipt``."""
    if not receipt or receipt.get("timed_out") or receipt.get("error"):
        return "missing"
    results = receipt.get("results")
    if not isinstance(results, Mapping) or not results.get("complete"):
        return "missing"
    passed = results.get("passed") or ()
    failed = results.get("failed") or ()
    if test in passed:
        return "pass"
    if test in failed:
        return "fail"
    return "missing"


def classify(outcomes: Sequence[str]) -> str:
    """Classify repeated outcomes: ``pass``, ``fail``, ``unstable``, or ``unrepeated``."""
    items = list(outcomes)
    if "pass" in items and "fail" in items:
        return "unstable"
    if not items or "missing" in items:
        return "unrepeated"
    return items[0]


def judge(
    selected: Mapping[str, str],
    candidate_runs: Sequence[Mapping[str, Any]],
    base_runs: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return ``(unstable_rows, unrepeated_tests)`` across repeated stability runs."""
    rows: list[dict[str, Any]] = []
    unrepeated: set[str] = set()
    for test, kind in selected.items():
        sides: list[tuple[str, list[str]]] = [("candidate", [outcome_of(run, test) for run in candidate_runs])]
        if kind == "restore":
            sides.append(("base", [outcome_of(run, test) for run in base_runs if run]))
        for side, runs in sides:
            verdict = classify(runs) if runs else None
            if verdict == "unstable":
                rows.append({"test": test, "side": side, "kind": kind, "runs": runs})
            elif verdict == "unrepeated" and runs and runs[0] != "missing" and "missing" in runs[1:]:
                unrepeated.add(test)
    return rows, sorted(unrepeated)


_MAX_NARROW_CMD_CHARS = 8_192


def _bounded_narrow(cmd: str) -> str | None:
    return cmd if len(cmd) <= _MAX_NARROW_CMD_CHARS else None


def _narrow_go_packages(words: list[str], test_ids: Sequence[str], tree: Path | str | None) -> list[str]:
    """When ``tree`` has ``go.mod`` and ``words`` targets ``./...``, narrow to only proving package dirs."""
    if tree is None or "./..." not in words[2:]:
        return words[2:]
    root = Path(tree)
    gomod = root / "go.mod"
    if not gomod.is_file() or gomod.is_symlink():
        return words[2:]
    mod_path = ""
    for line in gomod.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"^\s*module\s+(\S+)", line)
        if m:
            mod_path = m.group(1).strip().strip('"')
            break
    if not mod_path:
        return words[2:]
    pkg_dirs: set[str] = set()
    for tid in test_ids:
        if "::" not in tid:
            return words[2:]
        pkg = tid.split("::", 1)[0].strip()
        if pkg == mod_path:
            pkg_dirs.add(".")
        elif pkg.startswith(mod_path + "/"):
            rel = pkg[len(mod_path) + 1 :]
            if not rel or ".." in rel.split("/") or not (root / rel).is_dir():
                return words[2:]
            pkg_dirs.add(f"./{rel}")
        else:
            return words[2:]
    if not pkg_dirs:
        return words[2:]
    out: list[str] = []
    replaced = False
    for w in words[2:]:
        if w == "./..." and not replaced:
            out.extend(sorted(pkg_dirs))
            replaced = True
        else:
            out.append(w)
    return out


def narrow(
    framework_name: str,
    command: str,
    test_ids: Sequence[str],
    *,
    directory: str | None = None,
    tree: Path | str | None = None,
) -> str | None:
    """Build a targeted command selecting only ``test_ids``, or ``None`` if not narrowable."""
    _ = directory
    if not command or not test_ids:
        return None
    if _has_shell_meta(command):
        if framework_name == "node" and (step := node_test_step(command)):
            steps, index = step
            selected = narrow(framework_name, steps[index], test_ids)
            if selected:
                steps[index] = selected
                return _bounded_narrow(" && ".join(steps))
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None

    if framework_name == "unittest":
        if len(words) < 3 or words[1] != "-m" or words[2] != "unittest":
            return None
        selectors = [tid.replace("::", ".") for tid in test_ids]
        if "discover" in words:
            filtered: list[str] = []
            idx = 0
            while idx < len(words):
                if words[idx] == "-k":
                    idx += 2
                    continue
                if not words[idx].startswith("-k"):
                    filtered.append(words[idx])
                idx += 1
            for sel in selectors:
                filtered.extend(["-k", sel])
            return _bounded_narrow(shlex.join(filtered))
        return _bounded_narrow(shlex.join([words[0], "-m", "unittest", "-v", *selectors]))

    if framework_name == "pytest":
        names = sorted({tid.rsplit("::", 1)[-1].split("[", 1)[0] for tid in test_ids})
        if not names:
            return None
        return _bounded_narrow(shlex.join([*words, "-k", " or ".join(names)]))

    if framework_name == "go":
        if any(w == "-run" or w.startswith("-run=") for w in words):
            return None
        if len(words) < 2 or words[0] != "go" or words[1] != "test":
            return None
        tops = sorted({tid.split("::", 1)[-1].split("/", 1)[0] for tid in test_ids})
        if not tops or not all(_GO_TEST_NAME_RE.fullmatch(name) for name in tops):
            return None
        pattern = "^(" + "|".join(tops) + ")$"
        tail_args = _narrow_go_packages(words, test_ids, tree)
        return _bounded_narrow(shlex.join([words[0], words[1], "-run", pattern, *tail_args]))

    if framework_name == "node":
        if any(w == "--test-name-pattern" or w.startswith("--test-name-pattern=") for w in words):
            return None
        names = sorted({_JS_REGEX_META_RE.sub(r"\\\1", tid.split("::")[-1]) for tid in test_ids if tid})
        if not names:
            return None
        pattern_arg = f"--test-name-pattern={'|'.join(names)}"
        if "--test" in words:
            idx = words.index("--test") + 1
            return _bounded_narrow(shlex.join([*words[:idx], pattern_arg, *words[idx:]]))
        return _bounded_narrow(shlex.join([*words, pattern_arg]))

    if framework_name in ("vitest", "jest", "mocha"):
        if framework_name == "vitest":
            words = [word for word in words if word not in {"--coverage", "--typecheck"}]
        filter_flag = "--grep" if framework_name == "mocha" else "-t"
        if any(w in (filter_flag, "--testNamePattern", "-g") for w in words):
            return None
        files = sorted({tid.partition("::")[0] for tid in test_ids if "::" in tid and not tid.startswith("[")})
        missing_files = [f for f in files if f not in words]
        raw_names = [tid.partition("::")[2] if "::" in tid else tid for tid in test_ids]
        escaped = sorted({_JS_REGEX_META_RE.sub(r"\\\1", name.replace(" > ", " ")) for name in raw_names if name})
        if not escaped:
            return None
        npm_args = ["--"] if words[:3] == ["npm", "test", "--silent"] and "--" not in words else []
        return _bounded_narrow(shlex.join([*words, *npm_args, *missing_files, filter_flag, "|".join(escaped)]))

    if framework_name == "cargo":
        if "--" in words:
            return None
        cargo_names = set()
        for tid in test_ids:
            target, separator, name = tid.partition("::")
            selected = name if separator and (target.endswith(".rs") or target.startswith("Doc-tests ")) else tid
            if target.startswith("Doc-tests ") or ".rs - " in selected or selected.endswith(".rs -"):
                selected = re.sub(r" #\d+$", "", selected)
                for suffix in (" - compile fail", " - compile", " - should panic"):
                    if selected.endswith(suffix):
                        prefix = selected[: -len(suffix)]
                        if " - " in prefix or prefix.endswith(" -"):
                            selected = prefix
                            break
            cargo_names.add(selected)
        if not cargo_names or any(not n or n.startswith("[") for n in cargo_names):
            return None
        has_docs = any(tid.startswith("Doc-tests ") or ".rs - " in tid or tid.endswith(".rs -") for tid in test_ids)
        exact = [] if has_docs else ["--exact"]
        return _bounded_narrow(shlex.join([*words, "--", *exact, *sorted(cargo_names)]))

    if framework_name == "rspec":
        names = sorted({tid.partition("::")[2] if "::" in tid else tid for tid in test_ids})
        if not names:
            return None
        extra: list[str] = []
        for name in names:
            extra.extend(["--example", name])
        return _bounded_narrow(shlex.join([*words, *extra]))

    if framework_name == "minitest":
        methods = sorted({re.escape(tid.rsplit("#", 1)[-1]) for tid in test_ids if "#" in tid})
        if not methods:
            return None
        return _bounded_narrow(shlex.join([*words, "--", f"--name=/^({'|'.join(methods)})$/"]))

    return None
