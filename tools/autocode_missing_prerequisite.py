"""Identify a missing tool or package from a check receipt's captured output (#4377).

Runners put the reason a check could not start in different places: npx prints ``missing packages`` before
npm's ``A complete log of this run can be found in: ...`` trailer; shells print ``command not found`` or
``not found`` with exit 127; Python prints ``No module named ...``; Node prints ``Cannot find module ...`` or
``ERR_MODULE_NOT_FOUND``. Quoting the last line hides the missing prerequisite behind boilerplate.

Pure helpers importing only ``autocode_util``: never guess a prerequisite name the output does not contain.
"""

from __future__ import annotations

import re
from pathlib import Path

try:
    from . import autocode_util as util
except ImportError:
    import autocode_util as util

_BOILERPLATE = (
    "a complete log of this run can be found in",
    "npm notice",
)

_NPX_MISSING = re.compile(r'missing packages[^\n\[]*\[\s*["\']([^"\']+)["\']', re.I)
_NODE_CANNOT_FIND = re.compile(
    r"(?:Error\s*\[ERR_MODULE_NOT_FOUND\]|Error):\s*Cannot find (?:package|module)\s+['\"]([^'\"]+)['\"]"
)
_PYTHON_MOD_NOT_FOUND = re.compile(r"ModuleNotFoundError:\s*No module named\s+['\"]([^'\"]+)['\"]")
_PYTHON_CLI_NO_MODULE = re.compile(
    r"(?:^|/|\s)python(?:\d+(?:\.\d+)*)?(?:\.exe)?:\s*No module named\s+['\"]?([A-Za-z0-9_.-]+)['\"]?"
)
_CMD_NOT_FOUND_COLON = re.compile(r"(?:^|:\s+)([A-Za-z0-9_.+-]+):\s*command not found\b", re.I)
_CMD_NOT_FOUND_AFTER = re.compile(r"\bcommand not found:\s*([A-Za-z0-9_.+-]+)\b", re.I)
_SH_NOT_FOUND = re.compile(r"(?:^|:\s+)([A-Za-z0-9_.+-]+):\s*not found\s*$", re.I)
_PYTEST_MISSING_FIXTURE = re.compile(r"\bfixture\s+['\"]([^'\"]+)['\"]\s+not found\b")
_PYTEST_UNRECOGNIZED_ARGS = re.compile(r"(?:pytest|__main__\.py):\s*error:\s*unrecognized arguments:\s*(.+)$")
_PYTEST_UNKNOWN_MARKER = re.compile(r"['\"]([^'\"]+)['\"]\s+not found in `markers` configuration option")
_ERROR_WORDS = re.compile(r"\b(?:error|fatal|failed|cannot|unable|missing|not found)\b", re.I)


def _strip_npm_version(spec: str) -> str:
    text = spec.strip()
    if text.startswith("@"):
        slash = text.find("/")
        if slash != -1:
            at = text.find("@", slash + 1)
            return text[:at] if at != -1 else text
        return text
    at = text.find("@")
    return text[:at] if at > 0 else text


def _is_boilerplate(line: str) -> bool:
    lowered = line.lower()
    return any(marker in lowered for marker in _BOILERPLATE)


def _read_text(receipt: dict) -> str:
    tail = str(receipt.get("tail") or "")
    output = receipt.get("output")
    if isinstance(output, str) and output:
        path = Path(output)
        try:
            if not path.is_symlink() and path.is_file():
                full = path.read_text(encoding="utf-8", errors="replace")
                if full.strip():
                    return full
        except OSError:
            pass
    return tail


def _match_line(
    line: str,
    *,
    exit_code: int | None,
    has_traceback: bool,
    include_pytest_session: bool = False,
) -> list[dict]:
    if match := _NPX_MISSING.search(line):
        spec = match.group(1).strip()
        name = _strip_npm_version(spec)
        if name and name in line:
            return [
                {
                    "prerequisite": name,
                    "kind": "node package",
                    "evidence": line[:300],
                    "summary": f"npx: missing packages {spec}",
                    "startup_only": True,
                }
            ]
    if match := _NODE_CANNOT_FIND.search(line):
        spec = match.group(1).strip()
        if spec and not spec.startswith((".", "/")) and spec in line:
            name = _strip_npm_version(spec)
            return [
                {
                    "prerequisite": name,
                    "kind": "node package",
                    "evidence": line[:300],
                    "summary": f"Cannot find module '{spec}'",
                    "startup_only": False,
                }
            ]
    if match := _CMD_NOT_FOUND_COLON.search(line):
        cmd = match.group(1).strip()
        if cmd and cmd.lower() not in ("sh", "bash", "zsh", "env", "line") and cmd in line:
            return [
                {
                    "prerequisite": cmd,
                    "kind": "command",
                    "evidence": line[:300],
                    "summary": f"{cmd}: command not found",
                    "startup_only": True,
                }
            ]
    if match := _CMD_NOT_FOUND_AFTER.search(line):
        cmd = match.group(1).strip()
        if cmd and cmd in line:
            return [
                {
                    "prerequisite": cmd,
                    "kind": "command",
                    "evidence": line[:300],
                    "summary": f"{cmd}: command not found",
                    "startup_only": True,
                }
            ]
    if exit_code == 127 and (match := _SH_NOT_FOUND.search(line)):
        cmd = match.group(1).strip()
        if cmd and not cmd.isdigit() and cmd in line:
            return [
                {
                    "prerequisite": cmd,
                    "kind": "command",
                    "evidence": line[:300],
                    "summary": f"{cmd}: not found",
                    "startup_only": True,
                }
            ]
    if match := _PYTHON_CLI_NO_MODULE.search(line):
        mod = match.group(1).strip()
        if mod and mod in line:
            return [
                {
                    "prerequisite": mod,
                    "kind": "python module",
                    "evidence": line[:300],
                    "summary": f"No module named {mod}",
                    "startup_only": True,
                }
            ]
    if match := _PYTHON_MOD_NOT_FOUND.search(line):
        mod = match.group(1).strip()
        if mod and mod in line:
            return [
                {
                    "prerequisite": mod,
                    "kind": "python module",
                    "evidence": line[:300],
                    "summary": f"No module named '{mod}'",
                    "startup_only": not has_traceback,
                }
            ]
    if include_pytest_session and (match := _PYTEST_MISSING_FIXTURE.search(line)):
        fixture = match.group(1).strip()
        if fixture:
            return [
                {
                    "prerequisite": fixture,
                    "kind": "pytest fixture",
                    "evidence": line[:300],
                    "summary": f"fixture '{fixture}' not found",
                    "startup_only": False,
                }
            ]
    if match := _PYTEST_UNRECOGNIZED_ARGS.search(line):
        raw_args = match.group(1).strip()
        tokens = [tok for tok in raw_args.split() if tok.startswith("-")] or ([raw_args] if raw_args else [])
        return [
            {
                "prerequisite": tok,
                "kind": "pytest plugin option",
                "evidence": line[:300],
                "summary": f"unrecognized arguments: {tok}",
                "startup_only": True,
            }
            for tok in tokens
        ]
    if include_pytest_session and (match := _PYTEST_UNKNOWN_MARKER.search(line)):
        marker = match.group(1).strip()
        if marker:
            return [
                {
                    "prerequisite": marker,
                    "kind": "pytest marker",
                    "evidence": line[:300],
                    "summary": f"marker '{marker}' not found",
                    "startup_only": False,
                }
            ]
    return []


def missing_all(
    output_text: str | None,
    exit_code: int | None = None,
    *,
    include_pytest_session: bool = False,
) -> list[dict]:
    """Return every distinct missing prerequisite named in ``output_text``, in order of appearance.

    ``include_pytest_session`` enables session-phase pytest missing-fixture and unknown-marker matches
    used by pre-approval suite environment probes; receipt classification leaves it off so a Builder's
    own misspelled fixture or unregistered marker in an exit-code-only run remains FAILED (#4624).
    """
    raw = str(output_text or "")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    has_traceback = any(line.startswith("Traceback (most recent call last):") for line in lines)
    seen: set[tuple[str | None, str | None]] = set()
    found: list[dict] = []
    for line in lines:
        if _is_boilerplate(line):
            continue
        for item in _match_line(
            line,
            exit_code=exit_code,
            has_traceback=has_traceback,
            include_pytest_session=include_pytest_session,
        ):
            key = (item.get("kind"), item.get("prerequisite"))
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


def missing(output_text: str | None, exit_code: int | None = None) -> dict:
    """Return ``{prerequisite, kind, evidence, summary, startup_only}`` read from ``output_text``."""
    found = missing_all(output_text, exit_code=exit_code)
    if found:
        return found[0]
    raw = str(output_text or "")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    informative = [line for line in lines if not _is_boilerplate(line)]
    error_line = next((line for line in informative if _ERROR_WORDS.search(line)), "")
    fallback = error_line or (informative[0] if informative else "")
    return {
        "prerequisite": None,
        "kind": None,
        "evidence": fallback[:300],
        "summary": "",
        "startup_only": False,
    }


def public_info(info: dict) -> dict:
    """Return ``{prerequisite, kind, evidence, summary}`` without internal classification flags."""
    return {
        "prerequisite": info.get("prerequisite"),
        "kind": info.get("kind"),
        "evidence": str(info.get("evidence") or ""),
        "summary": str(info.get("summary") or ""),
    }


def from_receipt(receipt: dict) -> dict:
    """Read a check receipt's output/tail and exit code and return missing-prerequisite metadata."""
    if not isinstance(receipt, dict):
        return missing("", None)
    exit_code = receipt.get("exit_code")
    return missing(_read_text(receipt), exit_code if type(exit_code) is int else None)


def entry(receipt: dict, command: str, criteria=()) -> dict:
    """Assemble one status-view ``missing_prerequisites`` entry."""
    info = from_receipt(receipt)
    return {
        "prerequisite": info["prerequisite"],
        "kind": info["kind"],
        "evidence": info["evidence"],
        "command": str(command or receipt.get("command") or ""),
        "criteria": [str(cid) for cid in criteria if str(cid).strip()],
    }


def could_not_run_clause(entries: list[dict]) -> str:
    """Render ``Could not run: `<cmd>` (AC1, AC2)...`` for one or more unrunnable checks."""
    parts = []
    for row in entries:
        cmd = str(row.get("command") or "").strip()
        if not cmd:
            continue
        cids = [str(c) for c in (row.get("criteria") or []) if str(c).strip()]
        suffix = f" ({', '.join(cids)})" if cids else ""
        parts.append(f"`{cmd}`{suffix}")
    if not parts:
        return ""
    return "Could not run: " + "; ".join(parts) + "."


__all__ = ["could_not_run_clause", "entry", "from_receipt", "missing", "missing_all", "public_info", "util"]
