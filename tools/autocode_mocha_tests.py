"""Per-test results from Mocha's built-in JSON reporter, so a Mocha suite names each test (#3467).

A Mocha run previously gave the proof only an exit code. Mocha ships a built-in ``json``
reporter that writes structured test outcomes directly to a file with ``--reporter json
--reporter-option output=...`` without installing any package.

Each test's id is ``FILE::describe > title`` (or ``FILE::fullTitle`` when top-level), FILE
relative to where Mocha ran, matching Vitest and Jest. Suite hook failures reported in
``failures`` outside ``tests`` are recorded in ``collection_errors`` (and ``failed``) with empty
``uncollected`` because the suite hook executed. Counts that disagree with the report's
``stats``, duplicate test ids, or files outside ``tree`` return None.

Lower layer: imports only ``autocode_npm_scripts``.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path, PurePosixPath

try:
    from . import autocode_npm_scripts as npm_scripts
    from . import autocode_repeated_tests as repeated_tests
except ImportError:
    import autocode_npm_scripts as npm_scripts
    import autocode_repeated_tests as repeated_tests

RUNTIME = "[mocha runtime error]"
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Options that alter the reporter or prevent a deterministic finite test run.
_OWNED = frozenset(
    {
        "reporter",
        "reporteroption",
        "reporteroptions",
        "watch",
        "watchall",
        "dryrun",
        "listinterfaces",
        "listreporters",
        "help",
        "version",
    }
)
_SHORT_OWNED = frozenset({"-R", "-O", "-w", "-h", "-V"})
_DISPLAY_REPORTERS = frozenset({"spec", "dot", "min", "list", "nyan", "progress", "landing"})
_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")


def _mocha(words, *, allow_display_reporter: bool = False) -> bool:
    """Whether ``words`` are one Mocha invocation whose reporter AutoCode can own."""
    options = npm_scripts.unwrap_js_runner(words, ("mocha", "mocha.js", "mocha.cmd"), allow_bunx=True)
    if options is None or "--" in options:
        return False
    index = 0
    while index < len(options):
        word = options[index]
        if word.startswith("-"):
            if allow_display_reporter and word in ("--reporter", "-R"):
                if index + 1 >= len(options) or options[index + 1] not in _DISPLAY_REPORTERS:
                    return False
                index += 2
                continue
            if allow_display_reporter and word.startswith(("--reporter=", "-R=")):
                if word.split("=", 1)[1] not in _DISPLAY_REPORTERS:
                    return False
                index += 1
                continue
            key = word.lstrip("-").split("=", 1)[0].lower().replace("-", "")
            if word in _SHORT_OWNED or key in _OWNED:
                return False
        index += 1
    return True


def command_words(command, tree=None, *, from_script: bool = False) -> list[str] | None:
    """The words of a plain Mocha command, or of a single-step ``npm test`` in ``tree``; else None."""
    words = npm_scripts.words(command)
    if _mocha(words, allow_display_reporter=from_script):
        return words
    found = npm_scripts.test_script(command, tree)
    if found is None:
        return None
    script = npm_scripts.words(found[0].get("test"))
    if script is None or not _mocha([*script, *found[1]], allow_display_reporter=True):
        return None
    return words


def local_command(step: str) -> str | None:
    """Convert a package.json Mocha step into a direct ``npx --no-install mocha`` command without display ``-R``."""
    raw = npm_scripts.local_runner_command(step)
    words = npm_scripts.words(raw) if raw else None
    if not words:
        return None
    cleaned: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if word in ("--reporter", "-R") and index + 1 < len(words) and words[index + 1] in _DISPLAY_REPORTERS:
            index += 2
            continue
        if word.startswith(("--reporter=", "-R=")) and word.split("=", 1)[1] in _DISPLAY_REPORTERS:
            index += 1
            continue
        cleaned.append(word)
        index += 1
    return shlex.join(cleaned)


def instrument(command, result_path, tree=None, *, from_script: bool = False) -> str:
    """``command`` writing Mocha's JSON report to ``result_path``; other commands are returned as written."""
    words = command_words(command, tree, from_script=from_script)
    if not words:
        return command
    if Path(words[0]).name in ("npm", "npm.cmd") and "--" not in words:
        words = [*words, "--"]
    return shlex.join([*words, "--reporter", "json", "--reporter-option", "output=" + str(Path(result_path).resolve())])


def _relative(name, root) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return None
    posix_text = name.replace("\\", "/")
    if root is None:
        text = posix_text.removeprefix("./")
        parts = PurePosixPath(text).parts
        return text if text and not PurePosixPath(text).is_absolute() and ".." not in parts else None
    base = Path(root).resolve()
    raw = Path(name)
    if not raw.is_absolute():
        if ".." in PurePosixPath(posix_text).parts:
            return None
        resolved = (base / posix_text).resolve()
    else:
        resolved = raw.resolve()
    return resolved.relative_to(base).as_posix() if resolved.is_relative_to(base) else None


def _test_label(title: object, full_title: object) -> str | None:
    if not isinstance(full_title, str) or not full_title.strip():
        return None
    if isinstance(title, str) and title.strip() and full_title != title and full_title.endswith(" " + title):
        prefix = full_title[: -len(title) - 1].strip()
        if prefix:
            return f"{prefix} > {title}"
    return full_title


def _single_test_file(tree) -> str | None:
    """When Mocha < 7 omits ``file``, attribute only if ``test/`` or ``tests/`` holds a single JS/TS file."""
    if tree is None:
        return None
    root = Path(tree).resolve()
    candidates: list[str] = []
    for folder_name in ("test", "tests"):
        folder = root / folder_name
        if not folder.is_dir() or folder.is_symlink():
            continue
        for current, dirs, names in folder.walk() if hasattr(folder, "walk") else []:
            del current, dirs, names
        for item in sorted(folder.rglob("*")):
            if item.is_symlink() or not item.is_file():
                continue
            rel = item.relative_to(root)
            if any(part.startswith(".") or part == "node_modules" for part in rel.parts):
                continue
            if PurePosixPath(rel.as_posix()).suffix in _JS_SUFFIXES:
                candidates.append(rel.as_posix())
    return candidates[0] if len(candidates) == 1 else None


def results(path, tree=None, output_path=None) -> dict | None:
    """Complete per-test results from one Mocha JSON report, or None for absent or inconsistent evidence."""
    source = Path(path) if path and Path(path).is_file() else (Path(output_path) if output_path else None)
    if source is None or not source.is_file():
        return None
    try:
        report = json.loads(source.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(report, dict):
        return None
    stats = report.get("stats")
    tests = report.get("tests")
    passes = report.get("passes")
    failures = report.get("failures")
    pending = report.get("pending")
    if (
        not isinstance(stats, dict)
        or not isinstance(tests, list)
        or not isinstance(passes, list)
        or not isinstance(failures, list)
        or not isinstance(pending, list)
    ):
        return None
    for metric in ("tests", "passes", "failures", "pending"):
        value = stats.get(metric)
        if type(value) is not int or value < 0:
            return None
    if (
        stats["tests"] != len(tests)
        or stats["passes"] != len(passes)
        or stats["failures"] != len(failures)
        or stats["pending"] != len(pending)
    ):
        return None
    if not tests and not failures:
        return None

    # Mocha < 7 writes JSON without per-test "file" keys; accept only when unambiguous (single test file).
    fallback_file: str | None = None
    if all(
        "file" not in item for bucket in (tests, passes, pending, failures) for item in bucket if isinstance(item, dict)
    ):
        fallback_file = _single_test_file(tree)

    key_to_id: dict[tuple[str, str], str] = {}
    seen_ids: set[str] = set()
    for item in tests:
        if not isinstance(item, dict):
            return None
        rel = _relative(item.get("file"), tree) if "file" in item else fallback_file
        label = _test_label(item.get("title"), item.get("fullTitle"))
        if rel is None or label is None:
            return None
        full_title = item["fullTitle"]
        identity = f"{rel}::{label}"
        key = (rel, full_title)
        # Tests of one title in one file are one identity (autocode_repeated_tests); one title that names
        # two identities is ambiguous.
        if key_to_id.setdefault(key, identity) != identity:
            return None
        seen_ids.add(identity)

    passed: set[str] = set()
    failed: set[str] = set()
    skipped: set[str] = set()
    collection: set[str] = set()

    for bucket, target in ((passes, passed), (pending, skipped)):
        for item in bucket:
            if not isinstance(item, dict):
                return None
            rel = _relative(item.get("file"), tree) if "file" in item else fallback_file
            full_title = item.get("fullTitle")
            if rel is None or not isinstance(full_title, str) or (rel, full_title) not in key_to_id:
                return None
            target.add(key_to_id[(rel, full_title)])

    for item in failures:
        if not isinstance(item, dict):
            return None
        raw_file = item.get("file")
        full_title = item.get("fullTitle")
        if not isinstance(full_title, str) or not full_title.strip():
            return None
        rel = _relative(raw_file, tree) if "file" in item else fallback_file
        if raw_file and rel is None:
            return None
        key = (rel or "", full_title)
        if key in key_to_id:
            failed.add(key_to_id[key])
        else:
            label = _test_label(item.get("title"), full_title) or full_title
            hook_id = f"{rel}::{label}" if rel else f"{RUNTIME}::{label}"
            failed.add(hook_id)
            collection.add(hook_id)

    states: dict[str, set[str]] = {}
    for state, identities in (("passed", passed), ("failed", failed), ("skipped", skipped)):
        for identity in identities:
            states.setdefault(identity, set()).add(state)
    settled = repeated_tests.settle(states)
    passed, failed, skipped = settled["passed"], settled["failed"], settled["skipped"]
    accounted = passed | (failed - collection) | skipped
    if accounted != seen_ids and not collection:
        return None
    return {
        "passed": sorted(passed),
        "failed": sorted(failed),
        "skipped": sorted(skipped),
        "collection_errors": sorted(collection),
        "uncollected": [],
        "total": len(seen_ids) + len(collection),
        "complete": True,
    }
