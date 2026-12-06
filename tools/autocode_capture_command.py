"""Execute fresh proof, retaining exact output before applying a display filter."""

import argparse
import json
import os
import shlex
import subprocess
import sys
import tarfile
import time
from pathlib import Path

try:
    from . import autocode_capped_output as capped
    from . import autocode_diagnostics_comparison as comparison
    from . import autocode_investigation_workspace as investigation_workspace
    from . import autocode_output_filter as filters
    from . import autocode_output_store as store
    from . import autocode_receipts as receipts
    from . import autocode_reference_diagnostics as reference_diagnostics
    from . import autocode_run_identity as run_identity
    from .autocode_control_tokens import without_caller_env
    from .autocode_output import representation
    from .autocode_util import atomic_json
except ImportError:
    import autocode_capped_output as capped
    import autocode_diagnostics_comparison as comparison
    import autocode_investigation_workspace as investigation_workspace
    import autocode_output_filter as filters
    import autocode_output_store as store
    import autocode_receipts as receipts
    import autocode_reference_diagnostics as reference_diagnostics
    import autocode_run_identity as run_identity
    from autocode_control_tokens import without_caller_env
    from autocode_output import representation
    from autocode_util import atomic_json


def _nearest_project_runner_dir(cwd: Path) -> Path | None:
    if (cwd / ".autocode").is_dir() or investigation_workspace.owning_runner_dir(cwd):
        return None
    for folder in (cwd, *cwd.parents):
        if folder.name == ".autocode":
            return None
        runner_dir = folder / ".autocode"
        if runner_dir.is_dir() or os.path.lexists(folder / ".git"):
            return runner_dir if folder != cwd else None
    return None


def evidence_roots(cwd: Path) -> list[Path]:
    """Where a receipt may be written: this directory's .autocode, and its project's own.

    The Investigator works in a scratch copy inside the project's .autocode, while its
    instructions place receipts under the project workspace. Refusing that path cost
    repeated model turns (#1630), so the owning project's .autocode is accepted there.
    A subfolder of a project or monorepo likewise accepts its enclosing project's .autocode (#4454).
    """
    owner = investigation_workspace.owning_runner_dir(cwd)
    project = _nearest_project_runner_dir(cwd)
    return [cwd / ".autocode", *([owner] if owner else []), *([project] if project else [])]


def project_evidence_root(output: Path, cwd: Path) -> Path | None:
    """The project's own .autocode when a relative ``.autocode/...`` output is given from a subfolder.

    A Go module, a monorepo package or a nested project makes a stage run its tests from a
    subfolder; resolving ``.autocode/evidence/x.json`` there wrote a stray file outside the
    assigned paths and cost a rejected Builder attempt. A nested Git checkout, including a
    clean verification copy inside a run directory, owns its own relative receipt paths.
    Absolute paths and investigation scratch copies keep their existing meaning.
    """
    if output.is_absolute() or output.parts[:1] != (".autocode",):
        return None
    return _nearest_project_runner_dir(cwd)


def cli(argv=None, *, formatter=filters.compact_output):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="File that retains the exact output")
    parser.add_argument("--no-compress", action="store_true", help="Always display the complete original")
    parser.add_argument(
        "--mode",
        choices=("raw", "conservative"),
        default=os.environ.get("AUTOCODE_OUTPUT_MODE", "conservative"),
        help="Display mode (default: AUTOCODE_OUTPUT_MODE or conservative)",
    )
    parser.add_argument(
        "--known-output-sha256",
        help="Omit an identical display only after verifying exact retrieval; still execute fresh proof",
    )
    parser.add_argument(
        "--compare-base",
        metavar="REV",
        help="Run the command on REV (extracted under .autocode/scratch) and here; record the new diagnostic lines",
    )
    parser.add_argument(
        "--reference-doc",
        action="append",
        default=[],
        metavar="DOC",
        help="With --compare-base, check a Sphinx source document using a fresh broken-reference control",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER, help="The command to run, after --")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("command required")
    if args.reference_doc and not args.compare_base:
        parser.error("--reference-doc requires --compare-base")
    capture_context = None
    if os.environ.get("AUTOCODE_CAPTURE_CONTEXT"):
        try:
            capture_context = json.loads(os.environ["AUTOCODE_CAPTURE_CONTEXT"])
        except ValueError:
            parser.error("invalid runner capture context")
        if not isinstance(capture_context, dict) or any(
            not isinstance(capture_context.get(key), str) or not capture_context[key]
            for key in ("attempt", "nonce", "source_revision")
        ):
            parser.error("invalid runner capture context")
    cwd = Path.cwd().resolve()
    project = project_evidence_root(args.output, cwd)
    addressed = (project.parent / args.output) if project else Path(os.path.abspath(args.output))
    path = addressed.resolve()
    roots = [*evidence_roots(cwd), *([project] if project else [])]
    if not any(path.is_relative_to(root) for root in roots):
        parser.error("evidence output must be under this project's .autocode directory")
    # #3892: an output aimed inside .autocode/runs/<id>/ where <id> is not an existing run would
    # create a run-shaped directory no run owns and run the command before anything notices. The
    # addressed id is read from the path before symlink resolution, so a runs/<alias> symlink to a
    # real run is refused too; the resolved path is checked as well, so an alias reached the other
    # way around cannot smuggle an output into a run-shaped directory either.
    refusal = run_identity.output_refusal(addressed, roots, capture_context) or run_identity.output_refusal(
        path, roots, capture_context
    )
    if refusal:
        parser.error(refusal)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_suffix(".log")
    if raw == path:
        parser.error("receipt filename must differ from the retained .log filename")
    if path.exists() or raw.exists():
        parser.error("use a unique evidence filename; existing evidence is immutable")
    if args.compare_base:
        return _compare(parser, args.compare_base, command, path, capture_context, args.reference_doc)
    execution_cwd, verification_context = None, None
    if os.environ.get("AUTOCODE_VERIFICATION_COPY"):
        try:
            try:
                from . import autocode_verification_copy as copies
            except ImportError:
                import autocode_verification_copy as copies
            execution_cwd, verification_context = copies.execution(
                os.environ["AUTOCODE_VERIFICATION_COPY"],
                os.environ.get("AUTOCODE_VERIFICATION_COPY_SHA256", ""),
                Path.cwd(),
            )
        except (OSError, ValueError, KeyError) as error:
            parser.error(str(error))
    started = time.monotonic()
    with raw.open("xb") as handle:
        watch = capped.Watch(handle.fileno())
        child = subprocess.Popen(
            command, cwd=execution_cwd, env=without_caller_env(os.environ), stdout=handle, stderr=subprocess.STDOUT
        )
        while True:
            try:
                returncode = child.wait(timeout=capped.INTERVAL)
                break
            except subprocess.TimeoutExpired:
                watch.enforce()
        stats = watch.finish()
    data = raw.read_bytes()
    original = representation(data)
    compact = {"format": "text", **original, "filter": "raw"}
    mode = "raw" if args.no_compress else args.mode
    retained = None
    root = None
    try:
        root = store.store_root(os.environ.get("AUTOCODE_OUTPUT_STORE"))
        retained = store.retain(root, data)
        if original["encoding"] == "utf-8":
            compact = formatter(original["content"], enabled=mode != "raw", command=command, exit_code=returncode)
        if mode != "raw" and args.known_output_sha256 == retained["sha256"]:
            compact = {
                "format": "text",
                "content": "",
                "filter": "verified-identical",
                "omitted_sections": [{"start_byte": 0, "end_byte": len(data)}],
                "notice": "Identical display omitted; command executed again and this receipt is fresh.",
            }
    except Exception as error:
        compact = {
            "format": "text",
            **original,
            "compression_error": type(error).__name__,
            "fallback": "complete_original",
        }
    receipt = {
        "command": command,
        "command_text": shlex.join(command),
        "exit_code": returncode,
        "duration_seconds": time.monotonic() - started,
        "full_output": str(raw),
        "full_output_sha256": store.digest(data),
        "summary": compact,
    }
    if stats["truncated"]:
        receipt.update(output_truncated=True, output_bytes=stats["total"], output_limit_bytes=stats["limit"])
    if verification_context:
        receipt["verification_copy"] = verification_context
    if retained:
        receipt["exact_output"] = retained
    if capture_context:
        receipt["capture_context"] = capture_context
    return _publish(path, receipt, root, data, mode, compact, returncode)


_MAX_DISPLAY_BYTES = 32_000


def _bounded_display(receipt: dict, path: Path) -> str:
    """Keep stdout under native bash truncation limits while leaving the full receipt at ``path``."""
    display = json.dumps(receipt) + "\n"
    if len(display.encode("utf-8")) <= _MAX_DISPLAY_BYTES:
        return display
    compact = receipt.get("summary")
    if isinstance(compact, dict) and isinstance(compact.get("content"), str) and len(compact["content"]) > 4000:
        content = compact["content"]
        trimmed = f"{content[:2000]}\n... (full receipt written to {path}) ...\n{content[-2000:]}"
        shown = {**receipt, "summary": {**compact, "content": trimmed, "display_truncated": True}}
        return json.dumps(shown) + "\n"
    return json.dumps({k: v for k, v in receipt.items() if k != "summary"}) + "\n"


def _publish(path, receipt, root, data, mode, compact, returncode):
    atomic_json(path, receipt)
    # Native tools may retain only the beginning of a large combined response. Keep the same
    # exact-byte attestation at both boundaries; stdout stays bounded so native bash truncation
    # never discards those attestations while ``path`` keeps the complete receipt object.
    attestation = receipts.attestation_line(path.read_bytes())
    sys.stderr.write(attestation)
    sys.stderr.flush()
    display = _bounded_display(receipt, path)
    print(display, end="", flush=True)
    # On stderr after stdout is flushed: it survives a stdout filter or redirect, and a merged
    # ``2>&1 | tail`` keeps it as the last line (autocode_receipts.attestation_line).
    sys.stderr.write(attestation)
    sys.stderr.flush()
    if root:
        store.record(
            root,
            operation="capture",
            raw_bytes=len(data),
            displayed_bytes=len(display.encode()),
            mode=mode,
            omitted=len(compact.get("omitted_sections", [])),
        )
    return returncode


def _compare(parser, revision, command, path, capture_context, reference_docs=()):
    """``--compare-base``: a base-versus-candidate comparison of the command's diagnostics (#3947).

    An ordinary comparison exits 0 when observed. A scoped reference check also has to pass on replay.
    """
    try:
        if reference_docs:
            receipt = comparison.compare(
                command,
                revision,
                Path.cwd(),
                path,
                reference_docs=reference_docs,
                expected_source=(capture_context or {}).get("source_revision"),
            )
        else:
            receipt = comparison.compare(command, revision, Path.cwd(), path)
    except comparison.captured_process.ProcessError as error:
        parser.error(
            f"--compare-base {revision}: command cleanup could not be verified; no comparison was published: {error}"
        )
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.error(f"--compare-base {revision}: {error}")
    if capture_context:
        receipt["capture_context"] = capture_context
    data = Path(receipt["full_output"]).read_bytes()
    exit_code = 0
    if reference_docs:
        exit_code = int(
            bool(receipt["new_diagnostics"]) or not reference_diagnostics.sensitivity_passed(receipt, Path.cwd())
        )
        receipt["exit_code"] = exit_code
    return _publish(path, receipt, None, data, "raw", {}, exit_code)
