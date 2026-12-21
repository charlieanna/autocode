"""Diff-intersected line coverage collection and multi-format report parsing.

Supports:
- ``coverage.py`` JSON reports (Python ``unittest`` / ``pytest``)
- ``go coverprofile`` (Go multi-module cover profiles)
- Istanbul ``coverage-final.json`` (``c8`` / ``vitest``)
- Native LCOV, Cobertura XML, and JaCoCo XML (``gcovr``, ``lcov``, ``jacoco``, ``phpunit``, ``coverlet``)

Zero legacy ``tools/`` imports.
"""

from __future__ import annotations

import codecs
import json
import os
import re
import shlex
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from autocode.providers.env import scrub_env

from .verify import node_test_step

HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
GO_COVER_LINE_RE = re.compile(r"(.+):(\d+)\.\d+,(\d+)\.\d+ \d+ (\d+)$")
LCOV_RECORD_RE = re.compile(rb"^(?:TN|SF):", re.M)
GO_MODULE_SKIP: frozenset[str] = frozenset({".git", ".autocode", "vendor", "node_modules", "testdata"})
_NATIVE_SKIP_DIRS: frozenset[str] = frozenset({".git", ".autocode", "node_modules", "vendor", ".venv", "venv"})
_JACOCO_MAP: dict[str, tuple[str, str, str]] = {
    "maven": ("target/jacoco.exec", "jacoco:report", "target/site/jacoco/jacoco.xml"),
    "gradle": ("build/jacoco/test.exec", "jacocoTestReport", "build/reports/jacoco/test/jacocoTestReport.xml"),
}
_BUILD_TOOLS: dict[str, str] = {"mvn": "maven", "mvnw": "maven", "gradle": "gradle", "gradlew": "gradle"}
_PHP_DRIVER_CHECK = "exit(extension_loaded('pcov') || extension_loaded('xdebug') ? 0 : 1);"

NATIVE_TOOLS: frozenset[str] = frozenset({"gcovr", "lcov", "jacoco", "phpunit", "coverlet"})
TOOLS: frozenset[str] = frozenset({"coverage.py", "go coverprofile", "c8", "vitest"}) | NATIVE_TOOLS
SKIP_NOTE = "no coverage tool is installed in the project; diff coverage was not collected"

DIFF_OPTIONS: tuple[str, ...] = (
    "--unified=0",
    "--inter-hunk-context=0",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


def skipped(note: str = SKIP_NOTE) -> dict[str, Any]:
    return {"collected": False, "tool": None, "note": note, "files": [], "uncovered": [], "unmeasured": []}


def _collapse_line_ranges(lines: list[int]) -> list[dict[str, int]]:
    if not lines:
        return []
    ordered = sorted(set(lines))
    ranges: list[dict[str, int]] = []
    start = end = ordered[0]
    for ln in ordered[1:]:
        if ln == end + 1:
            end = ln
        else:
            ranges.append({"start": start, "end": end})
            start = end = ln
    ranges.append({"start": start, "end": end})
    return ranges


def hunks(diff_text: str) -> list[dict[str, Any]]:
    """Extract added or replaced line-number ranges per file from a unified diff.

    Works accurately on both zero-context (``git diff -U0``) and standard-context (``git diff``)
    diffs: when hunk body lines are present, only ``+`` added/replaced lines are recorded; when a
    hunk header has no body lines (synthetic header-only diff), falls back to the ``@@`` range.
    """
    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_hunk = False
    pending_header: tuple[int, int] | None = None
    old_rem = 0
    new_rem = 0
    saw_body = False
    new_line = 0
    added_lines: list[int] = []

    def _flush_hunk() -> None:
        nonlocal pending_header, old_rem, new_rem, saw_body, added_lines
        if current is None or pending_header is None:
            return
        start, count = pending_header
        if saw_body:
            current["hunks"].extend(_collapse_line_ranges(added_lines))
        elif count > 0:
            current["hunks"].append({"start": start, "end": start + count - 1})
        pending_header = None
        old_rem = 0
        new_rem = 0
        saw_body = False
        added_lines = []

    for line in (diff_text or "").split("\n"):
        if line.startswith("diff --git "):
            _flush_hunk()
            current = {"path": line.split(" b/", 1)[-1], "hunks": []}
            files.append(current)
            in_hunk = False
        elif line.startswith("+++ ") and current is not None and not in_hunk:
            name = line[4:].split("\t", 1)[0]
            if name.startswith('"') and name.endswith('"'):
                decoded_bytes, _ = codecs.escape_decode(name[1:-1].encode("utf-8"))
                if isinstance(decoded_bytes, bytes):
                    name = decoded_bytes.decode("utf-8", "surrogateescape")
            if name != "/dev/null":
                current["path"] = name[2:] if name.startswith("b/") else name
        elif current is not None:
            match = HUNK_RE.match(line)
            if match:
                _flush_hunk()
                in_hunk = True
                old_rem = int(match.group(1) if match.group(1) is not None else "1")
                start = int(match.group(2))
                count = int(match.group(3) if match.group(3) is not None else "1")
                new_rem = count
                pending_header = (start, count)
                new_line = start
                saw_body = False
                added_lines = []
            elif in_hunk and pending_header is not None:
                if line.startswith("+") and new_rem > 0:
                    saw_body = True
                    added_lines.append(new_line)
                    new_line += 1
                    new_rem -= 1
                elif line.startswith(" ") and (old_rem > 0 or new_rem > 0):
                    saw_body = True
                    new_line += 1
                    if old_rem > 0:
                        old_rem -= 1
                    if new_rem > 0:
                        new_rem -= 1
                elif line.startswith("-") and old_rem > 0:
                    saw_body = True
                    old_rem -= 1
                elif line.startswith("\\ No newline"):
                    saw_body = True
    _flush_hunk()
    return [item for item in files if item["hunks"]]


def intersect(
    file_hunks: Sequence[Mapping[str, Any]],
    executed: Mapping[str, set[int]],
    missing: Mapping[str, set[int]],
) -> dict[str, Any]:
    """Intersect changed product hunks with ``executed`` and ``missing`` coverage line maps."""
    files: list[dict[str, Any]] = []
    uncovered: list[dict[str, Any]] = []
    unmeasured: list[str] = []
    for item in file_hunks:
        path = str(item["path"])
        if path not in executed and path not in missing:
            unmeasured.append(path)
            files.append({"path": path, "hunks": [{**h, "covered": None} for h in item["hunks"]]})
            continue
        ran = set(executed.get(path) or ())
        gap = set(missing.get(path) or ()) - ran
        reported: list[dict[str, Any]] = []
        for hunk in item["hunks"]:
            missed = [num for num in range(int(hunk["start"]), int(hunk["end"]) + 1) if num in gap]
            reported.append({**hunk, "covered": not missed, "uncovered_lines": missed})
            if missed:
                uncovered.append({"path": path, **hunk, "uncovered_lines": missed})
        files.append({"path": path, "hunks": reported})
    return {"files": files, "uncovered": uncovered, "unmeasured": unmeasured}


def _probe_ok(command: Sequence[str], tree: Path) -> bool:
    try:
        return (
            subprocess.run(
                list(command),
                cwd=tree,
                env=scrub_env(os.environ),
                capture_output=True,
                timeout=20,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _relative(path: Path | str, root: Path | str) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (OSError, ValueError):
        return str(path).replace("\\", "/")


def _has_unquoted_shell_meta(command: str) -> bool:
    if "\n" in command or "\r" in command or "`" in command or "$(" in command:
        return True
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = False
        tokens = list(lexer)
    except ValueError:
        return True
    return any(tok in {";", "&", "&&", "|", "||", ">", ">>", "<", "<<"} for tok in tokens)


def _walk_files(tree: Path, suffix: str, *, limit: int = 20_000) -> list[Path]:
    found: list[Path] = []
    seen = 0
    for directory, names, files in os.walk(tree):
        names[:] = sorted(name for name in names if name not in _NATIVE_SKIP_DIRS)
        for fname in files:
            seen += 1
            if seen > limit:
                return found
            if fname.endswith(suffix):
                found.append(Path(directory) / fname)
    return found


def _prepare_native(command: str, root: Path, ev: Path) -> dict[str, Any] | None:
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None

    tool = _BUILD_TOOLS.get(PurePosixPath(words[0]).name)
    if tool is not None:
        data_rel, task, written_rel = _JACOCO_MAP[tool]
        data_file = root / data_rel
        if data_file.is_file() and not data_file.is_symlink():
            data_file.unlink()
            ev.mkdir(parents=True, exist_ok=True)
            report = ev / "jacoco.xml"
            opts = ["-B", "-q"] if tool == "maven" else ["--no-daemon", "-q"]
            finalize = (
                shlex.join([words[0], *opts, task])
                + " && cp "
                + shlex.quote(written_rel)
                + " "
                + shlex.quote(str(report))
            )
            return {"tool": "jacoco", "command": command, "finalize": finalize, "report": report}

    runner = words[1] if PurePosixPath(words[0]).name == "php" and len(words) > 1 else words[0]
    if PurePosixPath(runner).name == "phpunit" and _probe_ok(["php", "-r", _PHP_DRIVER_CHECK], root):
        ev.mkdir(parents=True, exist_ok=True)
        report = ev / "cobertura.xml"
        wrapped = "XDEBUG_MODE=coverage " + shlex.join([*words, "--coverage-cobertura", str(report)])
        return {"tool": "phpunit", "command": wrapped, "finalize": None, "report": report}

    if _walk_files(root, ".gcno"):
        report = ev / "gcov-report"
        if _probe_ok(["gcovr", "--version"], root):
            gcov_tool = "gcovr"
            finalize = shlex.join(["gcovr", "--root", ".", "--xml", "--output", str(report)])
        elif _probe_ok(["lcov", "--version"], root):
            gcov_tool = "lcov"
            finalize = shlex.join(["lcov", "--quiet", "--capture", "--directory", ".", "--output-file", str(report)])
        else:
            return None
        for counts in _walk_files(root, ".gcda"):
            counts.unlink(missing_ok=True)
        ev.mkdir(parents=True, exist_ok=True)
        return {"tool": gcov_tool, "command": command, "finalize": finalize, "report": report}

    return None


def prepare(
    framework: Any,
    command: str,
    tree: Path | str,
    evidence_dir: Path | str,
    *,
    product_paths: Sequence[str] = (),
) -> dict[str, Any] | None:
    """Return a coverage-wrapped command specification, or ``None`` if no coverage tool is installed."""
    if not command or framework is None:
        return None
    components = getattr(framework, "components", ())
    name = getattr(framework, "name", None)
    node_step = node_test_step(command) if name == "node" else None
    if components and command != framework.suite:
        return None
    if not components and not node_step and _has_unquoted_shell_meta(command):
        return None
    root = Path(tree).resolve()
    ev = Path(evidence_dir).resolve()

    if name in ("unittest", "pytest"):
        data_file = ev / ".coverage"
        report_file = ev / "coverage.json"
        commands: list[str] = []
        for rel, runner in components or ((".", framework),):
            suite = runner.suite if components else command
            if components and _has_unquoted_shell_meta(suite):
                return None
            try:
                words = shlex.split(suite)
            except ValueError:
                return None
            if len(words) < 3 or words[1] != "-m" or words[2] not in ("unittest", "pytest"):
                return None
            python_exe = words[0]
            if not _probe_ok([python_exe, "-I", "-c", "import coverage"], root):
                return None
            tail_args = list(words[1:])
            if (
                runner.name == "pytest"
                and "no:cov" not in tail_args
                and _probe_ok([python_exe, "-I", "-c", "import pytest_cov"], root)
            ):
                tail_args.extend(["-p", "no:cov"])
            # Keep one database and report repository-relative paths even
            # when the individual runners execute in different directories.
            args = [
                python_exe,
                "-m",
                "coverage",
                "run",
                f"--data-file={data_file}",
                f"--source={root}" if components else "--source=.",
            ]
            if commands:
                args.append("--append")
            wrapped = shlex.join([*args, *tail_args])
            commands.append(f"({framework.component_command(rel, wrapped)})" if components else wrapped)
        ev.mkdir(parents=True, exist_ok=True)
        # Dynamically compiled code can have no source file. Measure the full suite,
        # then ask coverage.py to read only the changed sources we intersect below.
        sources = [path for path in product_paths if path.endswith((".py", ".pyw"))]
        finalize = shlex.join(
            [python_exe, "-m", "coverage", "json", f"--data-file={data_file}", "-o", str(report_file)]
            + (["--", *sources] if sources else [])
        )
        return {"tool": "coverage.py", "command": " && ".join(commands), "finalize": finalize, "report": report_file}

    if name == "go" and command.strip().startswith("go test"):
        ev.mkdir(parents=True, exist_ok=True)
        report_file = ev / "cover.out"
        rest = command.strip()[len("go test") :].strip()
        wrapped = f"go test -coverprofile={shlex.quote(str(report_file))} {rest}".strip()
        return {"tool": "go coverprofile", "command": wrapped, "finalize": None, "report": report_file}

    if node_step:
        if not _probe_ok(["npx", "--no-install", "c8", "--version"], root):
            return None
        ev.mkdir(parents=True, exist_ok=True)
        report_dir = ev / "c8"
        steps, index = node_step
        steps[index] = (
            f"npx --no-install c8 --reporter=json --reports-dir={shlex.quote(str(report_dir))} {steps[index]}"
        )
        wrapped = " && ".join(steps)
        return {"tool": "c8", "command": wrapped, "finalize": None, "report": report_dir / "coverage-final.json"}

    if name == "vitest" and "vitest" in command:
        has_pkg = any(
            (root / "node_modules" / pkg).exists() for pkg in ("@vitest/coverage-v8", "@vitest/coverage-istanbul")
        )
        if not has_pkg:
            return None
        ev.mkdir(parents=True, exist_ok=True)
        report_dir = ev / "vitest"
        flag = "" if "--coverage" in command.split() else " --coverage"
        wrapped = f"{command}{flag} --coverage.reporter=json --coverage.reportsDirectory={shlex.quote(str(report_dir))}"
        return {"tool": "vitest", "command": wrapped, "finalize": None, "report": report_dir / "coverage-final.json"}

    return _prepare_native(command, root, ev)


def parse_coverage_json(
    payload: Mapping[str, Any], root: Path | str
) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    executed: dict[str, set[int]] = {}
    missing: dict[str, set[int]] = {}
    files = payload.get("files")
    if isinstance(files, Mapping):
        for path, info in files.items():
            if isinstance(info, Mapping):
                rel = _relative(Path(root) / str(path), root)
                executed[rel] = {int(x) for x in (info.get("executed_lines") or ())}
                missing[rel] = {int(x) for x in (info.get("missing_lines") or ())}
    return executed, missing


def _go_module_path(directory: Path) -> str | None:
    try:
        text = (directory / "go.mod").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r"^module\s+(\S+)", text, re.MULTILINE)
    return match.group(1).strip('"') if match else None


def go_modules(root: Path | str) -> dict[str, str]:
    root_path = Path(root).resolve()
    modules: dict[str, str] = {}
    for directory, names, files in os.walk(root_path):
        names[:] = sorted(name for name in names if name not in GO_MODULE_SKIP and not name.startswith("."))
        if "go.mod" in files:
            dir_path = Path(directory)
            mod = _go_module_path(dir_path)
            rel = dir_path.relative_to(root_path).as_posix()
            if mod and mod not in modules:
                modules[mod] = "" if rel == "." else rel
    return modules


def _go_relative(path: str, modules: Mapping[str, str]) -> str:
    for mod in sorted(modules, key=len, reverse=True):
        if path.startswith(mod + "/"):
            directory = modules[mod]
            rest = path[len(mod) + 1 :]
            return f"{directory}/{rest}" if directory else rest
    return path


def parse_go_cover(text: str, root: Path | str | None = None) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    modules = go_modules(root) if root is not None else {}
    executed: dict[str, set[int]] = {}
    missing: dict[str, set[int]] = {}
    for line in text.splitlines():
        match = GO_COVER_LINE_RE.match(line)
        if not match:
            continue
        path = _go_relative(match.group(1), modules)
        bucket = executed if int(match.group(4)) else missing
        bucket.setdefault(path, set()).update(range(int(match.group(2)), int(match.group(3)) + 1))
    for path in set(executed) | set(missing):
        missing[path] = missing.get(path, set()) - executed.get(path, set())
    return executed, missing


def parse_istanbul(payload: Mapping[str, Any], root: Path | str) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    executed: dict[str, set[int]] = {}
    missing: dict[str, set[int]] = {}
    for path, info in payload.items():
        if not isinstance(info, Mapping):
            continue
        statements = info.get("statementMap") or {}
        counts = info.get("s") or {}
        ran: set[int] = set()
        gap: set[int] = set()
        if isinstance(statements, Mapping) and isinstance(counts, Mapping):
            for key, count in counts.items():
                span = statements.get(key) or {}
                if not isinstance(span, Mapping):
                    continue
                start = (span.get("start") or {}).get("line") if isinstance(span.get("start"), Mapping) else None
                end = (span.get("end") or {}).get("line") if isinstance(span.get("end"), Mapping) else None
                if isinstance(start, int) and start > 0:
                    (ran if count else gap).update(range(start, int(end or start) + 1))
        rel = _relative(str(path), root)
        executed[rel] = ran
        missing[rel] = gap - ran
    return executed, missing


def _resolve_native_path(name: str, bases: tuple[str, ...], root: Path, known: Sequence[str]) -> str:
    text = name.replace("\\", "/")
    resolved_root = root.resolve()
    for base in (*bases, "."):
        candidate = Path(text) if PurePosixPath(text).is_absolute() else resolved_root / base.replace("\\", "/") / text
        try:
            rel = candidate.resolve().relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue
        if (resolved_root / rel).is_file():
            return rel
    tail = text.lstrip("/")
    matches = [p for p in known if p == tail or p.endswith("/" + tail) or tail.endswith("/" + p)]
    return matches[0] if len(matches) == 1 else text


def _int_val(raw: object) -> int:
    try:
        return int(str(raw))
    except ValueError:
        raise ValueError(f"{raw!r} is not a whole number in coverage report") from None


def _iter_lcov(raw: bytes) -> Iterator[tuple[tuple[str, ...], str, int, bool]]:
    current: str | None = None
    for line in raw.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if s.startswith("SF:"):
            current = s[3:]
        elif s == "end_of_record":
            current = None
        elif s.startswith("DA:") and current is not None:
            fields = s[3:].split(",")
            if len(fields) < 2:
                raise ValueError(f"malformed LCOV record: {s!r}")
            yield (), current, _int_val(fields[0]), _int_val(fields[1]) > 0


def _iter_cobertura(raw: bytes) -> Iterator[tuple[tuple[str, ...], str, int, bool]]:
    tree = ET.fromstring(raw)
    bases = tuple(src.text.strip() for src in tree.iter("source") if src.text and src.text.strip())
    for item in tree.iter("class"):
        name = item.get("filename")
        if not name:
            continue
        for line in item.iter("line"):
            yield bases, name, _int_val(line.get("number")), _int_val(line.get("hits")) > 0


def _iter_jacoco(raw: bytes) -> Iterator[tuple[tuple[str, ...], str, int, bool]]:
    tree = ET.fromstring(raw)
    for pkg in tree.iter("package"):
        directory = (pkg.get("name") or "").strip("/")
        for src in pkg.findall("sourcefile"):
            sf = src.get("name")
            if not sf:
                continue
            name = f"{directory}/{sf}" if directory else sf
            for line in src.findall("line"):
                covered, missed = _int_val(line.get("ci", "0")), _int_val(line.get("mi", "0"))
                if covered or missed:
                    yield (), name, _int_val(line.get("nr")), covered > 0


def parse_native(
    raw: bytes,
    root: Path | str,
    known: Sequence[str] = (),
) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    """Parse LCOV, Cobertura XML, or JaCoCo XML auto-detected from report bytes."""
    stripped = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    rows: Iterator[tuple[tuple[str, ...], str, int, bool]]
    if stripped.startswith(b"<"):
        tag = ET.fromstring(raw).tag
        if tag == "coverage":
            rows = _iter_cobertura(raw)
        elif tag == "report":
            rows = _iter_jacoco(raw)
        else:
            raise ValueError(f"unsupported XML coverage format: {tag!r}")
    elif LCOV_RECORD_RE.search(stripped):
        rows = _iter_lcov(raw)
    else:
        raise ValueError("not an LCOV, Cobertura, or JaCoCo coverage report")

    root_path = Path(root).resolve()
    executed: dict[str, set[int]] = {}
    missing: dict[str, set[int]] = {}
    cache: dict[tuple[tuple[str, ...], str], str] = {}
    for bases, name, number, hit in rows:
        if number < 1:
            raise ValueError(f"invalid line number {number} in coverage report")
        key = (bases, name)
        if key not in cache:
            cache[key] = _resolve_native_path(name, bases, root_path, known)
        (executed if hit else missing).setdefault(cache[key], set()).add(number)
    for path in set(executed) | set(missing):
        executed.setdefault(path, set())
        missing[path] = missing.get(path, set()) - executed[path]
    return executed, missing


def parse(
    tool: str,
    raw: bytes,
    root: Path | str,
    known: Iterable[str] = (),
) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    """Parse ``raw`` coverage bytes from ``tool`` into ``(executed, missing)`` line maps."""
    if tool == "go coverprofile":
        return parse_go_cover(raw.decode("utf-8", errors="replace"), root)
    if tool in ("c8", "vitest"):
        return parse_istanbul(json.loads(raw), root)
    if tool == "coverage.py":
        return parse_coverage_json(json.loads(raw), root)
    if tool in NATIVE_TOOLS:
        return parse_native(raw, root, list(known))
    raise ValueError(f"no reader for {tool!r} coverage reports")
