"""Authenticate a captured check against a runner-owned attempt or executed event."""

import contextlib
import glob
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

try:
    from . import autocode_capture_batch_plan as batch_plan
    from . import autocode_event_matching as event_matching
    from . import autocode_receipts as receipts
    from .autocode_util import ExecutionEvidenceRequired, file_hash
except ImportError:
    import autocode_capture_batch_plan as batch_plan
    import autocode_event_matching as event_matching
    import autocode_receipts as receipts
    from autocode_util import ExecutionEvidenceRequired, file_hash


class CaptureExecutionRequired(ExecutionEvidenceRequired):
    """A capture or check command ran in a compound, filtered or truncated shell call: only a fresh
    tool-capable stage attempt can re-run it as a standalone command."""


def capture_outputs(rows):
    return [
        e["item"]
        for e in rows
        if e.get("type") == "item.completed" and e.get("item", {}).get("type") in ("command_execution", "tool_output")
    ]


def read_check_receipt(path: Path, idx: int, evidence_ref: str, *, read_json, tool_outputs, receipt_only: bool) -> dict:
    """Load and verify a JSON capture receipt object, routing zero-execution attempts to a tool retry."""
    no_commands = not receipt_only and not tool_outputs
    try:
        receipt = read_json(path)
    except OSError as error:
        if no_commands:
            raise CaptureExecutionRequired(
                f"Check {idx} ({evidence_ref!r}): cannot read check receipt {path}: {error}. "
                "No shell commands ran in this attempt; run the check and cite 'event:' or the exact captured receipt path."
            ) from error
        raise ValueError(
            f"Check {idx} ({evidence_ref!r}): cannot read check receipt {path}: {error}. "
            "Cite 'event:' or the exact captured receipt path."
        ) from error
    except (UnicodeDecodeError, ValueError) as error:
        error_type = CaptureExecutionRequired if no_commands else ValueError
        extra = " No shell commands ran in this attempt; run the check first." if no_commands else ""
        raise error_type(
            f"Check {idx} ({evidence_ref!r}): {evidence_ref} is not an autocode capture JSON receipt ({error}); "
            "checks requires 'event:' or an autocode capture JSON receipt, not a .log or plain-text file." + extra
        ) from error
    if not isinstance(receipt, dict):
        error_type = CaptureExecutionRequired if no_commands else ValueError
        extra = " No shell commands ran in this attempt; run the check first." if no_commands else ""
        raise error_type(
            f"Check {idx} ({evidence_ref!r}): {evidence_ref} is not a JSON object capture receipt; "
            "checks requires 'event:' or an autocode capture JSON receipt, not a .log file." + extra
        )
    return receipt


def _tokens(command):
    """Shell words; an unquoted newline separates commands as ``;`` does, so it is its own ``;`` word."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    words = []
    for word in lexer:
        if word and all(char in ";&|<>()\n" for char in word) and "\n" in word:
            word = word.replace("\n", "") or ";"
        if word != ";" or (words and words[-1] not in (";", "&&")):
            words.append(word)
    while words and words[0] == ";":
        words.pop(0)
    while words and words[-1] == ";":
        words.pop()
    return words


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LITERAL = re.compile(r"[^$`\\*?\[\]~{}\n]*")


def _setup(step, cwd, names, workspace):
    """The directory after one step that prints nothing a receipt could be read from, else None.

    Live Testers wrote ``cd <workspace>; C="<capture>"; $C --output ... -- ...``: a ``cd`` inside the
    workspace, ``mkdir -p`` and assignments of literal text, joined to the capture runs by ``;``,
    ``&&`` or a newline. None of them can print a receipt or its attestation. An assignment is kept
    in ``names``; a ``cd`` out of the workspace is refused as before.
    """
    if len(step) == 2 and step[0] == "cd":
        target = Path(_expand(step[1], names))
        cwd = (target if target.is_absolute() else cwd / target).resolve()
        return cwd if cwd.is_relative_to(Path(workspace).resolve()) else False
    if len(step) >= 3 and step[:2] == ["mkdir", "-p"] and not any(word.startswith("-") for word in step[2:]):
        return cwd
    if len(step) == 1 and "=" in step[0] and _NAME.fullmatch(step[0].split("=", 1)[0]):
        name, value = step[0].split("=", 1)
        if not _LITERAL.fullmatch(value):
            return False
        names[name] = value
        return cwd
    return None


def _expand(word, names):
    """A ``$NAME`` or ``${NAME}`` word set by a literal assignment, as the shell splits it."""
    match = re.fullmatch(r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})", word)
    name = match and (match.group(1) or match.group(2))
    return names.get(name, word)


def _substitutes(command):
    """Whether the shell running this command line substitutes another program into it.

    `` ` `` and ``$(`` run a program before the line runs, so its words are not what executed.
    In single quotes, ANSI-C ``$'...'`` quotes, a comment or after a backslash they are literal
    text, such as the ``sh -c '...'`` program a capture runs, which its receipt records as argv.
    The scan reads quotes and comments as the shell does, so no quote it imagines hides a live
    substitution; an unterminated quote counts as one.
    """
    quote, escaped, index = "", False, 0
    while index < len(command):
        character = command[index]
        if escaped:
            escaped = False
        elif quote in ("'", "$'"):
            if quote == "$'" and character == "\\":
                escaped = True
            elif character == "'":
                quote = ""
        elif character == "\\":
            escaped = True
        elif character == "`" or command.startswith("$(", index):
            return True
        elif quote:
            quote = "" if character == '"' else quote
        elif command.startswith("$'", index):
            quote, index = "$'", index + 1
        elif character in "'\"":
            quote = character
        elif character == "#" and (index == 0 or command[index - 1] in " \t\n;&|()<>"):
            newline = command.find("\n", index)
            index = len(command) if newline < 0 else newline
            continue
        index += 1
    return bool(quote) or escaped


def _without_redirects(words):
    """Only display redirections, never a second source of receipt text."""
    result = []
    i = 0
    while i < len(words):
        if words[i : i + 3] == ["2", ">&", "1"]:
            i += 3
        elif words[i : i + 2] == [">", "/dev/null"]:
            i += 2
        else:
            result.append(words[i])
            i += 1
    return result


def _filter(words):
    if not words:
        return False
    # A bare name is the system program when this host's PATH finds it there, as the shell's did.
    program = shutil.which(words[0]) if "/" not in words[0] else words[0]
    if (
        words[0] not in ("grep", "head", "tail", "cut")
        and "/" not in words[0]
        or program
        not in {f"{root}/{name}" for root in ("/bin", "/usr/bin") for name in ("grep", "head", "tail", "cut")}
    ):
        return False
    name, args = Path(words[0]).name, words[1:]
    if name == "grep":
        options = [arg for arg in args if arg.startswith("-")]
        return all(re.fullmatch(r"-[EFGioSvwxz]+", arg) for arg in options) and len(args) - len(options) == 1
    if name in ("head", "tail"):
        return bool(re.fullmatch(r"(?:-[cn]\s*[-+]?\d+|[-+]\d+)", " ".join(args)))
    return bool(re.fullmatch(r"-[bcf]\s*[\d,-]+", " ".join(args)))


def _shown(tool_outputs, names, receipt, attested):
    """Find the command that displayed the receipt, for diagnosis only."""
    for item in tool_outputs:
        command = item.get("command")
        if not isinstance(command, str) or "capture" not in command or not any(name in command for name in names):
            continue
        for line in str(item.get("aggregated_output", "")).splitlines():
            with contextlib.suppress(ValueError):
                value = json.loads(line)
                if value == receipt or (attested is not None and receipts.attests(value, attested)):
                    return command
    return None


def _truncated_shown(tool_outputs, receipt, attested):
    """Whether a capture event whose recorded command line was truncated (ending with ``…``) printed this receipt."""
    for item in tool_outputs:
        command = item.get("command")
        if not receipts.is_truncated_event_command(command) or "capture" not in command:
            continue
        for line in str(item.get("aggregated_output", "")).splitlines():
            with contextlib.suppress(ValueError):
                value = json.loads(line)
                if value == receipt or (attested is not None and receipts.attests(value, attested)):
                    return True
    return False


def _batch_location(plan, path, workspace, receipt):
    directory = Path(plan["directory"])
    directory = directory if directory.is_absolute() else Path(workspace) / directory
    if path.parent.resolve() == directory.resolve():
        return True
    scratch = path.parent
    control = scratch.parent.name
    if scratch.name != "scratch" or not re.fullmatch(r"tool-containment-[0-9a-f]{32}", control):
        return False
    if scratch.resolve() != (Path(workspace).resolve() / ".autocode" / control / "scratch"):
        return False
    manifest = scratch.parent / "verification-copy.json"
    verification = receipt.get("verification_copy") or {}
    if not manifest.is_symlink() and manifest.is_file() and verification.get("manifest_sha256") == file_hash(manifest):
        return True
    writer = scratch.parent / "writer-capture.json"
    if writer.is_symlink() or not writer.is_file() or writer.stat().st_mode & 0o222:
        return False
    return json.loads(writer.read_text()) == {
        "version": 1,
        "workspace": str(Path(workspace).resolve()),
        "scratch": str(scratch),
        "control": control,
    }


def _command_matches(invocation_args: list[str], receipt_command: object, cwd: Path) -> bool:
    """True when ``invocation_args`` equals ``receipt_command`` or expands to it via shell globs in ``cwd``."""
    if invocation_args == receipt_command:
        return True
    if not isinstance(receipt_command, list) or not any(glob.has_magic(word) for word in invocation_args):
        return False
    expanded: list[str] = []
    for word in invocation_args:
        matches = sorted(glob.glob(word, root_dir=cwd)) if glob.has_magic(word) else []
        expanded.extend(matches or [word])
    return expanded == receipt_command


def _run(words, cwd, names, path, workspace, receipt, *, allow_batch, output):
    """Whether one capture run, with output-only filters, wrote this receipt; None when it is not one run."""
    words = _without_redirects(words)
    chunks = [[]]
    for word in words:
        if word == "|":
            chunks.append([])
        elif word and all(char in ";&|<>()" for char in word):
            return None
        else:
            chunks[-1].append(word)
    if not chunks[0] or not all(_filter(chunk) for chunk in chunks[1:]):
        return None
    args = [part for word in chunks[0] for part in (_expand(word, names).split() if word.startswith("$") else [word])]
    executable = Path(args[0])
    if executable.is_absolute() and executable == Path(sys.executable):
        if len(args) < 3:
            return None
        script = Path(args[1])
        expected = Path(__file__).resolve().with_name("autocode_ready_capture_batch.py")
        if script == expected:
            if (
                not allow_batch
                or len(args) != 3
                or not (match := re.fullmatch(r"ready-[0-9a-f]{32}-(\d+)\.json", path.name))
            ):
                return None
            plan = batch_plan._plan(args[2])
            index = int(match.group(1)) - 1
            if not 0 <= index < len(plan["commands"]) or plan["commands"][index] != receipt.get("command"):
                return False
            if not _batch_location(plan, path, workspace, receipt):
                return False
            references = []
            for line in output.splitlines():
                try:
                    value = json.loads(line)
                    if isinstance(value, dict) and value.get("evidence_ref") == str(path):
                        references.append(value)
                except ValueError:
                    continue
            return (
                len(references) == 1
                and references[0].get("command") == receipt.get("command")
                and references[0].get("exit_code") == receipt.get("exit_code")
            )
        if script != Path(__file__).resolve().with_name("autocode.py"):
            return None
        args = args[1:]
    else:
        return None
    if len(args) < 4 or args[1] != "capture" or "--" not in args:
        return None
    end = args.index("--")
    options = args[2:end]
    outputs = [options[i + 1] for i, word in enumerate(options[:-1]) if word == "--output"]
    outputs += [word.split("=", 1)[1] for word in options if word.startswith("--output=")]
    if len(outputs) != 1:
        return None
    if not _command_matches(args[end + 1 :], receipt.get("command"), cwd):
        return False
    if "sphinx_reference_control" in receipt:
        proof = receipt["sphinx_reference_control"]
        documents = [options[i + 1] for i, word in enumerate(options[:-1]) if word == "--reference-doc"]
        documents += [word.split("=", 1)[1] for word in options if word.startswith("--reference-doc=")]
        if not isinstance(proof, dict) or sorted(documents) != proof.get("documents"):
            return False
    target = Path(outputs[0])
    return (target if target.is_absolute() else cwd / target).resolve() == path.resolve()


def _invocation(command, path, workspace, receipt, *, allow_batch, output) -> str | None:
    """Return the replay input redirection (empty for argv alone), or None for no match.

    Shell wrappers, setup steps that print nothing (``_setup``), other capture runs and output-only
    filters are allowed. Other shell chains are not proof: a reprint plus a commented or inert
    `capture` word is not an execution.
    """
    if not isinstance(command, str) or not isinstance(output, str):
        return None
    try:
        for depth in range(3):
            command, stdin = event_matching.literal_capture_input(command)
            if _substitutes(command):
                return None
            words = _tokens(command)
            if depth == 2:
                break
            if (
                len(words) == 3
                and words[0] in ("/bin/sh", "/bin/bash", "/bin/zsh", "/usr/bin/bash", "/usr/bin/zsh")
                and words[1] in ("-c", "-lc")
            ):
                command = words[2]
            elif (
                len(words) == 4
                and words[0] in ("/bin/bash", "/bin/zsh", "/usr/bin/bash", "/usr/bin/zsh")
                and words[1:3] == ["-l", "-c"]
            ):
                command = words[3]
            else:
                break
        names: dict[str, str] = {}
        cwd, runs, step = Path(workspace).resolve(), [], []
        for word in [*words, ";"]:
            if word not in (";", "&&"):
                step.append(word)
                continue
            if not step:
                return None
            after = _setup(step, cwd, names, workspace)
            if after is False:
                return None
            if after is None:
                runs.append((step, cwd, dict(names)))
            else:
                cwd = after
            step = []
        if not runs:
            return None
        matched = False
        for step, cwd, names in runs:
            # Every other run in the line is capture too, which prints only its own receipt lines.
            found = _run(
                step, cwd, names, path, workspace, receipt, allow_batch=allow_batch and len(runs) == 1, output=output
            )
            if found is None:
                return None
            matched |= found
        return stdin if matched else None
    except (OSError, TypeError, ValueError, IndexError):
        return None


def authenticate(receipt, path, workspace, tool_outputs, *, receipt_only, capture_context) -> tuple[str, str]:
    """Return the source of authority and any authenticated stdin needed for replay."""
    raw = Path(receipt["full_output"])
    if (
        not raw.resolve().is_relative_to(Path(workspace).resolve() / ".autocode")
        or file_hash(raw) != receipt["full_output_sha256"]
    ):
        raise ValueError("Full check output missing or changed")
    if (capture_context or receipt.get("capture_context")) and receipt.get("capture_context") != capture_context:
        raise ValueError("Capture receipt does not belong to this validation attempt")
    if receipt_only:
        if not capture_context:
            raise ValueError("Capture receipt does not belong to this validation attempt")
        return "attempt_bound_capture", ""
    stdin = event_input(receipt, path, workspace, tool_outputs)
    if stdin is None:
        raise ValueError(
            "No independently executed Validator tool event matches receipt; use this stage's exact capture_command"
        )
    return "executed_capture_event", stdin


def event_input(receipt, path, workspace, tool_outputs) -> str | None:
    """Match an event, distinguish an absent event from an observed command that must be rerun."""
    # capture prints one JSON object, then its attestation of the receipt's bytes on stderr
    # (autocode_receipts.attestation_line). Match structurally even if event text adds shell
    # notices or a display filter dropped the receipt line. No word-search for PASS/COMPLETE.
    try:
        receipt_bytes = path.read_bytes()
        attested = receipt_bytes if json.loads(receipt_bytes) == receipt else None
    except (OSError, ValueError):
        attested = None
    for item in tool_outputs:
        stdin = _invocation(
            item.get("command"),
            path,
            workspace,
            receipt,
            allow_batch=item.get("type") == "command_execution" and type(item.get("exit_code")) is int,
            output=item.get("aggregated_output", ""),
        )
        if stdin is None:
            continue
        for line in item.get("aggregated_output", "").splitlines():
            with contextlib.suppress(ValueError):
                value = json.loads(line)
                if value == receipt or (attested is not None and receipts.attests(value, attested)):
                    return stdin
    names = {str(path), os.path.relpath(path.resolve(), Path(workspace).resolve())}
    shortened = receipts.display_filter([item.get("command") for item in tool_outputs], names)
    if _truncated_shown(tool_outputs, receipt, attested):
        detail = receipts.TRUNCATION_HINT
    elif shown := _shown(tool_outputs, names | {path.name}, receipt, attested):
        # The receipt reached the output, so no filter dropped it: the command line around the
        # capture run is what the runner could not read as one run (saying "dropped" sent
        # fresh attempts back to the same command, #4110).
        if _substitutes(event_matching.literal_capture_input(shown)[0]):
            detail = (
                f": {path.name} uses a shell substitution whose input cannot be verified. "
                "Pass the literal script as one quoted argument after --, without expanding a file. "
                "Run capture as its own Bash command and cite the new receipt."
            )
        else:
            detail = (
                ": the event's output shows this receipt, but its command line ran capture together with"
                " other commands or did not match its arguments. Run capture as its own Bash command, with"
                " at most `cd <workspace> &&` before it and `2>&1 | tail -c N` after it, and cite that receipt."
            )
    elif shortened:
        detail = (
            f": its capture command sent the output through `{shortened}`, which dropped both the receipt"
            " line and capture's short exit_code line. Run capture again without filtering its output"
            " and cite that new receipt."
        )
    else:
        return None
    raise CaptureExecutionRequired(
        "No independently executed Validator tool event matches receipt; use this stage's exact capture_command"
        + detail
    )
