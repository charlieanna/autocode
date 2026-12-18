"""Tie a claim a stage reports to the recorded observation that establishes it (#3904, #3947).

A stage's report states what an observation established (this input exits 2, these documentation
references resolve) and AutoCode used to accept the statement without reading that observation. This
module finds such claims in the report fields that already carry them and judges each against what
the runner recorded, returning rows ``{source, id, claim, observation, status, reason}`` with status
``established``, ``unverified`` or ``contradicted``, and the problems that refuse the report.

It decides only from what recorded receipts show (exit_code, per-test results, receipt kind, recorded
base revision, recorded command), never from a runner, language or file name:

- An exit-code statement in a Completion Reviewer's ``agreed_limitations`` or ``deferred_backlog`` that
  states exactly one exit code and cites captures by file name is compared with their recorded exit
  codes. A definite success/failure prose assertion that cites captures but states no numeric code
  ("imports successfully", "succeeds", "fails") is bound the same way: success expects exit 0, failure
  expects a nonzero exit (#3904). Ambiguous prose (both success and failure words, a negated assertion,
  or no definite assertion) and prose without a cited capture are never bound. A capture that is a test
  run (per-test results, or a command autocode_verification_commands.command_framework recognizes)
  records its runner's exit code, never the product's, so it is not compared. Established when one
  compared capture matches; contradicted, and refused, only when every cited capture was read, none is
  a test run and every one differs; otherwise unverified (a missing or unreadable capture is never a
  contradiction).
- A Tester PASS for an approved criterion that claims references resolve needs a base-versus-candidate
  diagnostics comparison (autocode_diagnostics_comparison) against the run's base. A single run, a
  comparison against another base or one with new diagnostics is refused. One with no new diagnostics
  is admitted but recorded unverified: nothing recorded shows the compared command reports unresolved
  references.
- A Tester PASS for an approved criterion that states one exit code for the suite command (it quotes the
  proof's recorded ``commands.suite`` in backticks or says suite command) is read from the current
  regression proof's recorded ``checks.suite_on_candidate.exit_code`` (#3817): refused when that answer
  differs, recorded unverified when no current authentic answer can be read (no proof, a receipt whose bytes
  no longer match its recorded hash, a proof of another source revision). FAIL and UNVERIFIED stay as they are.

``autocode report-check`` and runner admission call the same functions (one answer, read from one
place). Imports only low-level helpers; callers pass state, workspace and run directory.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_evidence_events as event_log
    from . import autocode_package_scope as package_scope
    from . import autocode_receipt_auth as receipt_auth
    from . import autocode_reference_diagnostics as reference_diagnostics
    from . import autocode_run_base as run_base
    from . import autocode_test_environment as test_environment
    from . import autocode_util as util
    from . import autocode_verification_commands as verification_commands
except ImportError:
    import autocode_evidence_events as event_log
    import autocode_package_scope as package_scope
    import autocode_receipt_auth as receipt_auth
    import autocode_reference_diagnostics as reference_diagnostics
    import autocode_run_base as run_base
    import autocode_test_environment as test_environment
    import autocode_util as util
    import autocode_verification_commands as verification_commands

ESTABLISHED, UNVERIFIED, CONTRADICTED = "established", "unverified", "contradicted"
COMPARISON = "diagnostics_comparison"
SPEC_KEY = "claim_context"
CLAIM_STAGES = ("tester", "review_checkpoint", "review_completion")
REPORT_FIELDS = ("agreed_limitations", "deferred_backlog")

_EXIT = re.compile(r"\bexit(?:s|ed)?(?:\s+(?:with\s+)?(?:code|status))?[\s:=-]+(\d+)\b", re.IGNORECASE)
_CITED = re.compile(r"(?<![A-Za-z0-9_./-])((?:\./)?[A-Za-z0-9_./-]*[A-Za-z0-9_-]\.json)\b")
# A word inside a route, qualified name or hyphenated identifier is not a prose noun or verb.
_PROSE_WORD = r"(?<![\w./-]){}(?![\w/-]|\.\w)"
_REFERENCE_NOUN = r"(?:cross-?)?(?:references?|x?refs?|links?)"
_REFERENCE = re.compile(_PROSE_WORD.format(rf"{_REFERENCE_NOUN}(?:/{_REFERENCE_NOUN})*"), re.IGNORECASE)
_RESOLVE = re.compile(_PROSE_WORD.format(r"resolve[sd]?"), re.IGNORECASE)
_CHECK = re.compile(r"check:(\d+)")
_SUITE_WORDS = re.compile(r"\bsuite\s+command\b", re.IGNORECASE)
# Definite success/failure assertions (#3904). Only verbs/adverbs that state the input's outcome bind;
# nouns and adjectives ("success", "successful", "failure", "failing") and "passes" are not triggers, so
# vague review prose ("a failure mode", "the suite passes") is never bound to a probe's exit code.
_SUCCESS = re.compile(r"\b(?:succeeds?|successfully)\b", re.IGNORECASE)
_FAILURE = re.compile(r"\b(?:fails?|failed)\b", re.IGNORECASE)
_NEGATION = re.compile(
    r"\b(?:not|never|no|nor|without|cannot|can't|won't|wouldn't|doesn't|don't|isn't|aren't|wasn't|weren't|"
    r"shouldn't|couldn't|hardly|barely)\b",
    re.IGNORECASE,
)
# File names and hyphenated identifiers, blanked before reading prose so a word inside one
# ("failed-events.jsonl", "re-fails") is never mistaken for a success/failure assertion (#3904).
_IDENT = re.compile(r"[A-Za-z0-9_./-]*[A-Za-z0-9_-]\.[A-Za-z0-9]+|[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+")


def _command_executable(workspace, command: str) -> Path | None:
    base = Path(workspace) if workspace else None
    inner = command
    if (entered := package_scope.entered(command)) is not None:
        package, inner = entered
        base = (base / package) if base is not None else Path(package)
    try:
        words = shlex.split(inner)
    except ValueError:
        return None
    index = 0
    if words and Path(words[0]).name == "env":
        index = 1
        while index < len(words):
            word = words[index]
            if word == "--":
                index += 1
                break
            if word in ("-u", "--unset", "-C", "--chdir", "-S"):
                index += 2
                continue
            if word.startswith("-"):
                index += 1
                continue
            if "=" in word:
                index += 1
                continue
            break
    else:
        while index < len(words) and "=" in words[index] and not words[index].startswith("-"):
            index += 1
    if index >= len(words):
        return None
    return reference_diagnostics._resolve_candidate(words[index], base)


def _sphinx_probe_inputs(state: RunState, workspace) -> tuple[list[Path], list[str], list[Path]]:
    settings = state.get("settings") or {}
    options = settings.get("regression") or {}
    project = state.get("project_workspace")
    bases: list[Path] = []
    for seed in (workspace, project):
        if seed and Path(seed).is_dir():
            path = Path(seed)
            if path not in bases:
                bases.append(path)
    roots: list[Path] = []
    pythons: list[str] = []
    tool_dirs: list[Path] = []
    for base in bases:
        roots.extend(test_environment.dependency_roots(base))
        if rec := test_environment.recorded_python(settings, base):
            pythons.append(rec)
    if isinstance(options.get("python"), str) and options["python"].strip():
        pythons.append(options["python"].strip())
    proof_python = ((state.get("regression_proof") or {}).get("framework") or {}).get("python")
    if isinstance(proof_python, str) and proof_python.strip():
        pythons.append(proof_python.strip())
    protected = settings.get("protected_tests")
    commands = [
        options.get("test_command"),
        options.get("regression_command"),
        protected.get("command") if isinstance(protected, dict) else None,
    ]
    for command in commands:
        if not isinstance(command, str) or not command.strip():
            continue
        for base in bases:
            if py := test_environment.python_for_test_command(base, command):
                pythons.append(py)
            exe = _command_executable(base, command)
            if exe is not None and exe.is_file():
                if reference_diagnostics._PYTHON.fullmatch(exe.name):
                    pythons.append(str(exe))
                else:
                    tool_dirs.append(exe.parent)
    return roots, pythons, tool_dirs


def context(state: RunState, workspace, run_dir=None, *, record=None) -> dict[str, Any]:
    """What the judge reads from a run: approved criterion texts, the run's base and evidence folders."""
    contract = (state.get("goal_contract") or {}).get("body") or {}
    rows = contract.get("acceptance_criteria") or state.get("acceptance_criteria") or []
    criteria = {
        str(row.get("id")): str(row.get("criterion") or row.get("text") or "")
        for row in rows
        if isinstance(row, dict) and row.get("id")
    }
    documents = reference_diagnostics.linked_sphinx_documents(workspace, criteria, state.get("changed_files"))
    if documents:
        roots, pythons, tool_dirs = _sphinx_probe_inputs(state, workspace)
        sphinx_ready: bool | None = reference_diagnostics.sphinx_available(
            workspace, roots=roots, pythons=pythons, tool_dirs=tool_dirs
        )
    else:
        sphinx_ready = None
    run_dir = run_dir or state.get("run_dir")
    base = state.get("base_commit")
    if not base and workspace and (documents or any(reference_claim(text) for text in criteria.values())):
        try:  # only a reference claim reads the base; recorded by the run, else its first stage's HEAD
            base = run_base.base_commit(state, workspace)
        except (OSError, ValueError):
            base = None
    return {
        "workspace": str(workspace or ""),
        "criteria": criteria,
        "linked_sphinx_documents": documents,
        **({"sphinx_available": sphinx_ready} if sphinx_ready is not None else {}),
        "base_commit": base or "",
        "source_revision": record.get("source_revision") if isinstance(record, dict) else None,
        "evidence_dirs": evidence_dirs(workspace, run_dir),
        "attempt": {key: record.get(key) for key in ("events", "output_mode", "capture_context")}
        if isinstance(record, dict)
        else {},
        "suite_answer": suite_answer(state),
    }


def suite_answer(state: RunState) -> dict[str, Any]:
    """The current regression proof's recorded suite command and ``suite_on_candidate.exit_code``.

    Read only from the receipt whose bytes still hash to the run's recorded ``receipt_sha256`` and whose
    verdict is PASS, as autocode_proof_recognition reads it; otherwise ``authentic`` is False with the reason.
    Empty when the run has no proof.
    """
    proof = state.get("regression_proof")
    if not isinstance(proof, dict) or not proof.get("path"):
        return {}
    path = Path(str(proof["path"]))
    answer: dict[str, Any] = {"path": str(path), "authentic": False, "command": "", "exit_code": None}
    receipt = _read(path) if path.is_file() else None
    if receipt is None:
        return {**answer, "reason": f"the current regression proof {path} could not be read"}
    commands, checks = receipt.get("commands"), receipt.get("checks")
    command = commands.get("suite") if isinstance(commands, dict) else None
    candidate = checks.get("suite_on_candidate") if isinstance(checks, dict) else None
    exit_code = candidate.get("exit_code") if isinstance(candidate, dict) else None
    revision = proof.get("source_revision") or receipt.get("source_revision")
    answer.update(command=command if isinstance(command, str) else "", source_revision=revision)
    try:
        digest = util.file_hash(path)
    except OSError:
        digest = None
    if proof.get("verdict") != "PASS":
        reason = f"the current regression proof {path} did not pass"
    elif digest is None or digest != proof.get("receipt_sha256"):
        reason = f"the current regression proof {path} changed after the run recorded its hash"
    elif not isinstance(exit_code, int) or isinstance(exit_code, bool):
        reason = f"the current regression proof {path} records no `suite_on_candidate.exit_code`"
    else:
        return {**answer, "authentic": True, "exit_code": exit_code}
    return {**answer, "reason": reason}


def evidence_dirs(workspace, run_dir) -> list[str]:
    folders = [Path(workspace) / ".autocode" / "evidence"] if workspace else []
    folders += [Path(run_dir) / "evidence"] if run_dir else []
    return list(dict.fromkeys(str(folder) for folder in folders))


def judge(stage: str, report: dict, claim_context: dict) -> tuple[list[str], list[dict]]:
    """Problems that refuse ``report`` and the rows recorded for it, for one stage's report."""
    problems: list[str] = []
    rows: list[dict] = []
    if stage in ("tester", "review_checkpoint"):
        target = report.get("validation") if stage == "review_checkpoint" else report
        if isinstance(target, dict):
            found, recorded = reference_claims(target, claim_context)
            problems += found
            rows += recorded
            recorded = suite_exit_claims(target, claim_context)
            problems += [row["reason"] for row in recorded if row["status"] == CONTRADICTED]
            rows += recorded
    if stage in ("review_completion", "review_checkpoint"):
        target = report.get("decision") if stage == "review_checkpoint" else report
        if isinstance(target, dict):
            recorded = exit_code_claims(target, claim_context)
            problems += [row["reason"] for row in recorded if row["status"] == CONTRADICTED]
            rows += recorded
    return problems, rows


# Exit-code statements (#3904) ------------------------------------------------------------------------


def _command_text(receipt: dict) -> str:
    text = receipt.get("command_text")
    if isinstance(text, str):
        return text
    command = receipt.get("command")
    if isinstance(command, list) and all(isinstance(word, str) for word in command):
        return shlex.join(command)
    return str(command or "")


def is_test_run(receipt: dict) -> bool:
    """Whether a receipt records a test run, whose exit code is its runner's rather than the product's."""
    if receipt.get("results") is not None or receipt.get("results_expected"):
        return True
    command = _command_text(receipt)
    return bool(command.strip()) and verification_commands.command_framework(command) is not None


def _find(name: str, claim_context: dict) -> Path | None:
    name = name.removeprefix("./")
    workspace = claim_context.get("workspace") or ""
    folders = [Path(folder) for folder in claim_context.get("evidence_dirs") or []]
    candidates = [Path(workspace) / name] if workspace and "/" in name else []
    candidates += [folder / name for folder in folders] + [folder / Path(name).name for folder in folders]
    return next((path for path in candidates if path.is_file()), None)


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _authenticated(path: Path, receipt: dict, claim_context: dict) -> bool:
    """The same attempt-bound capture check as Validator admission, never a model-written JSON alone."""
    workspace = claim_context.get("workspace") or ""
    attempt = claim_context.get("attempt") or {}
    events = attempt.get("events")
    try:
        if not workspace or not path.resolve().is_relative_to(Path(workspace).resolve() / ".autocode"):
            return False
        rows = event_log.events(events) if events else []
        outputs = [
            row["item"]
            for row in rows
            if row.get("type") == "item.completed"
            and row.get("item", {}).get("type") in ("command_execution", "tool_output")
        ]
        receipt_auth.authenticate(
            receipt,
            path,
            workspace,
            outputs,
            # A provider can see its report-file nonce. Reference sensitivity
            # requires an observed invocation as well as attempt binding.
            receipt_only=attempt.get("output_mode") == "report_file" and "sphinx_reference_control" not in receipt,
            capture_context=attempt.get("capture_context"),
        )
        if receipt.get("kind") == COMPARISON:
            base_output = Path(receipt["base_output"])
            if not base_output.resolve().is_relative_to(Path(workspace).resolve() / ".autocode"):
                return False
            if util.file_hash(base_output) != receipt["base_output_sha256"]:
                return False
        return True
    except (KeyError, OSError, TypeError, ValueError):
        return False


def prose_expectation(sentence: str) -> int | str | None:
    """The exit-code expectation a definite success/failure assertion implies, or None when ambiguous.

    Success (``succeeds``/``successfully``) implies exit 0; failure (``fails``/``failed``) implies a
    nonzero exit. None when the sentence states no definite assertion, mixes success and failure words,
    or negates the assertion ("does not fail"), so such prose is never bound to a probe (#3904). File
    names and hyphenated identifiers are blanked first, so a word inside one is not an assertion.
    """
    view = _IDENT.sub(lambda match: " " * len(match.group(0)), sentence)
    success = list(_SUCCESS.finditer(view))
    failure = list(_FAILURE.finditer(view))
    if bool(success) == bool(failure):  # neither assertion, or both -> ambiguous
        return None
    for match in success or failure:
        if _NEGATION.search(view[: match.start()]):  # a negated assertion is not definite
            return None
    return 0 if success else "nonzero"


def exit_code_claims(report: dict, claim_context: dict) -> list[dict]:
    """Rows for each limitation or backlog sentence that states one exit code, or a definite
    success/failure assertion, and cites captures."""
    rows = []
    for field in REPORT_FIELDS:
        entries = report.get(field)
        for index, sentence in enumerate(entries if isinstance(entries, list) else [], 1):
            if not isinstance(sentence, str):
                continue
            codes = {int(match.group(1)) for match in _EXIT.finditer(sentence)}
            cited = list(dict.fromkeys(match.group(1).removeprefix("./") for match in _CITED.finditer(sentence)))
            if not cited:
                continue
            if len(codes) == 1:
                rows.append(_exit_row(field, index, sentence, codes.pop(), cited, claim_context))
            elif not codes and (expectation := prose_expectation(sentence)) is not None:
                rows.append(_exit_row(field, index, sentence, expectation, cited, claim_context))
    return rows


def _exit_row(field, index, sentence, stated, cited, claim_context) -> dict:
    # ``stated`` is one explicit exit code (or 0 for a success assertion), or "nonzero" for a failure
    # assertion, which matches any nonzero exit rather than one code (#3904).
    nonzero = stated == "nonzero"
    description = "failure (a nonzero exit)" if nonzero else f"exit {stated}"

    def matches(code: int) -> bool:
        return code != 0 if nonzero else code == stated

    missing, unreadable, unauthenticated, tests, differing, matching = [], [], [], [], [], []
    for name in cited:
        path = _find(name, claim_context)
        receipt = _read(path) if path else None
        if path is None:
            missing.append(name)
        elif receipt is None or (not is_test_run(receipt) and not isinstance(receipt.get("exit_code"), int)):
            unreadable.append(name)
        elif not _authenticated(path, receipt, claim_context):
            unauthenticated.append(name)
        elif is_test_run(receipt):
            tests.append(name)
        elif matches(receipt["exit_code"]):
            matching.append((name, receipt["exit_code"]))
        else:
            differing.append(f"{name} recorded exit {receipt['exit_code']} (`{_command_text(receipt)}`)")
    row = {"source": field, "id": f"{field}[{index}]", "claim": sentence, "observation": ", ".join(cited)}
    if matching:
        observed = "; ".join(f"{name} recorded exit {code}" for name, code in matching)
        return {**row, "status": ESTABLISHED, "reason": f"{observed}."}
    if differing and not (missing or unreadable or unauthenticated or tests):
        return {
            **row,
            "status": CONTRADICTED,
            "reason": (
                f"{field} entry {sentence!r} states {description}, but every capture it cites recorded another "
                f"exit code: {'; '.join(differing)}. Correct the statement to what the cited capture recorded, "
                "or cite the capture that shows it."
            ),
        }
    reasons = []
    if missing:
        reasons.append(f"no recorded capture was found for {', '.join(missing)}")
    if unreadable:
        reasons.append(f"{', '.join(unreadable)} could not be read as a capture with an exit code")
    if unauthenticated:
        reasons.append(f"{', '.join(unauthenticated)} is not authenticated to this attempt")
    if tests:
        reasons.append(f"{', '.join(tests)} is a test run, whose exit code is its runner's, not the product's")
    if differing:
        reasons.append("; ".join(differing))
    return {
        **row,
        "status": UNVERIFIED,
        "reason": f"{field} entry states {description}, which AutoCode has not observed: {'; '.join(reasons)}.",
    }


# Suite-exit criteria (#3817) ------------------------------------------------------------------------------


def suite_exit_code(text: str, command: str = "") -> int | None:
    """The one exit code a criterion states for the suite command, or None when it is no such criterion.

    It states exactly one exit code and either quotes the proof's recorded suite command in backticks or
    says suite command.
    """
    codes = {int(match.group(1)) for match in _EXIT.finditer(text)}
    named = bool(command) and f"`{command}`" in text
    if len(codes) != 1 or not (named or _SUITE_WORDS.search(text)):
        return None
    return codes.pop()


def suite_exit_claims(report: dict, claim_context: dict) -> list[dict]:
    """Rows for Tester PASS results of approved criteria that state the suite command's exit code.

    Judged against the one recorded answer (``suite_answer``): contradicted when the current proof recorded
    another ``suite_on_candidate.exit_code``, unverified when no current authentic answer can be read. A FAIL
    or UNVERIFIED result is never judged, so it is never changed.
    """
    criteria = claim_context.get("criteria") or {}
    answer = claim_context.get("suite_answer") or {}
    capture = (claim_context.get("attempt") or {}).get("capture_context") or {}
    attempt_revision = capture.get("source_revision") or claim_context.get("source_revision")
    rows = []
    for result in report.get("criterion_results") or []:
        if not isinstance(result, dict) or result.get("status") != "PASS":
            continue
        cid = str(result.get("id") or "")
        text = criteria.get(cid, "")
        stated = suite_exit_code(text, str(answer.get("command") or ""))
        if stated is None:
            continue
        row = {"source": "criterion_results", "id": cid, "claim": text, "observation": answer.get("path") or ""}
        if not answer:
            why = "the run has no regression proof"
        elif not answer.get("authentic"):
            why = str(answer.get("reason") or "the current regression proof could not be authenticated")
        elif attempt_revision and answer.get("source_revision") != attempt_revision:
            why = f"the current regression proof {answer['path']} was made on another source revision"
        else:
            recorded = answer["exit_code"]
            command = answer.get("command") or "the suite command"
            if recorded == stated:
                rows.append(
                    {
                        **row,
                        "status": ESTABLISHED,
                        "reason": f"{answer['path']} recorded `suite_on_candidate.exit_code` {recorded}.",
                    }
                )
                continue
            rows.append(
                {
                    **row,
                    "status": CONTRADICTED,
                    "reason": (
                        f"Criterion {cid} states the suite command `{command}` exits {stated}, but the current "
                        f"regression proof {answer['path']} recorded `suite_on_candidate.exit_code` {recorded} "
                        f"(exit {recorded} on the candidate). That recorded answer decides {cid}: report it as "
                        f"FAIL, or fix the change so the suite exits {stated}."
                    ),
                }
            )
            continue
        rows.append(
            {
                **row,
                "status": UNVERIFIED,
                "reason": (
                    f"Criterion {cid} states the suite command exits {stated}, which AutoCode has not read from "
                    f"the proof's recorded `suite_on_candidate.exit_code`: {why}."
                ),
            }
        )
    return rows


# Reference-resolution claims (#3947) --------------------------------------------------------------------


def reference_claim(text: str) -> bool:
    """Keep qualified claims in either word order within a statement."""
    # Split at a period only before a capitalized word and never after an initial (e.g. API).
    statements = re.split(r"[!?;]\s+|(?<!\b\w)\.\s+(?=[A-Z][a-z])", text)
    return any(_REFERENCE.search(part) and _RESOLVE.search(part) for part in statements)


def _comparison_output(command) -> list[str]:
    """The receipt a listed `capture --compare-base ... --output FILE` check wrote, by its own --output."""
    try:
        words = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return []
    words = words[: words.index("--")] if "--" in words else words
    if not any(word == "--compare-base" or word.startswith("--compare-base=") for word in words):
        return []
    outputs = [words[i + 1] for i, word in enumerate(words[:-1]) if word == "--output"]
    return outputs + [word.split("=", 1)[1] for word in words if word.startswith("--output=")]


def _cited_observations(refs, checks, claim_context):
    """The comparison receipts and the other observations (single runs) a criterion result cites."""
    comparisons, single = [], []
    workspace = claim_context.get("workspace") or ""
    for ref in refs:
        if not isinstance(ref, str):
            continue
        match = _CHECK.fullmatch(ref.strip())
        listed = (
            [checks[int(match.group(1)) - 1]]
            if match and 0 < int(match.group(1)) <= len(checks)
            else [check for check in checks if check.get("evidence_ref") == ref]
        )
        paths = [check.get("evidence_ref") for check in listed if isinstance(check.get("evidence_ref"), str)]
        paths += [output for check in listed for output in _comparison_output(check.get("command"))]
        paths += [] if listed or match else [ref]
        found = None
        for path in paths:
            file = Path(path) if Path(path).is_absolute() else Path(workspace) / path
            receipt = _read(file) if workspace and not path.startswith("event:") and file.is_file() else None
            if receipt and receipt.get("kind") == COMPARISON and _authenticated(file, receipt, claim_context):
                found = (path, receipt)
        if found:
            comparisons.append(found)
        else:
            single += [str(check.get("command") or ref) for check in listed] or [ref]
    return comparisons, single


def reference_claims(report: dict, claim_context: dict) -> tuple[list[str], list[dict]]:
    """Problems and unverified rows for PASS results of approved criteria that claim references resolve."""
    criteria = claim_context.get("criteria") or {}
    documents = claim_context.get("linked_sphinx_documents") or {}
    checks = [check for check in report.get("checks") or [] if isinstance(check, dict)]
    base = str(claim_context.get("base_commit") or "")
    problems, rows = [], []
    for result in report.get("criterion_results") or []:
        if not isinstance(result, dict) or result.get("status") != "PASS":
            continue
        cid = str(result.get("id") or "")
        text = criteria.get(cid, "")
        linked = documents.get(cid) or []
        if not (reference_claim(text) or linked):
            continue
        subject = (
            f"Criterion {cid} delivers linked Sphinx documentation ({', '.join(linked)})"
            if linked
            else f"Criterion {cid} claims references resolve"
        )
        check = "COMMAND"
        control_options = ""
        if linked:
            control_options = " ".join(f"--reference-doc {shlex.quote(doc)}" for doc in linked) + " "
            check = "sphinx-build -E -a -n -W --keep-going -b html SOURCE .autocode/scratch/REFERENCE-HTML"
        comparisons, single = _cited_observations(result.get("evidence_refs") or [], checks, claim_context)
        if not comparisons:
            if linked and not reference_claim(text) and claim_context.get("sphinx_available") is False:
                rows.append(
                    {
                        "source": "criterion_results",
                        "id": cid,
                        "claim": text,
                        "observation": "",
                        "status": UNVERIFIED,
                        "reason": (
                            f"{subject}, but Sphinx (`sphinx-build` or `python -m sphinx`) is not installed in this "
                            "environment, so AutoCode could not run the base-versus-candidate reference comparison; "
                            "reference resolution remains unverified."
                        ),
                    }
                )
                continue
            cited = ", ".join(f"`{item}`" for item in dict.fromkeys(single)) or "no observation"
            problems.append(
                f"{subject}, but a single run cannot show what the change added. Its PASS cites {cited}. "
                "Run the base-versus-candidate comparison instead, "
                f"adding `--compare-base {base or 'BASE'} {control_options}--output .autocode/evidence/<name>.json "
                f"-- {check}` to the exact capture_command your handoff names, where COMMAND must be a build that "
                f"reports unresolved references, and cite that receipt for {cid}."
            )
            continue
        found = []
        checked_documents = set()
        for path, receipt in comparisons:
            recorded = str(receipt.get("base_revision") or "")
            new = [str(line) for line in receipt.get("new_diagnostics") or []]
            if base and recorded != base:
                found.append(
                    f"Criterion {cid} cites the diagnostics comparison {path} made against base "
                    f"{recorded or 'unknown'}, not the run's base {base}: the comparison was not made against the "
                    "run's base, so it cannot see the defect the change may have added."
                )
            elif new:
                found.append(
                    f"{subject}, but the diagnostics comparison {path} recorded new diagnostics the change added: "
                    + "; ".join(new)
                )
            elif reference_diagnostics.sphinx_cache_reused(receipt):
                found.append(
                    f"Criterion {cid} cites the diagnostics comparison {path}, but Sphinx reused "
                    "a cached reference environment. Repeat the comparison with fresh output directories and "
                    "Sphinx's `-E -a -n` flags so both builds check the current references."
                )
            elif linked and _sensitive_reference_check(receipt, claim_context):
                checked_documents.update(receipt["sphinx_reference_control"]["documents"])
        if found:
            problems += found
            continue
        path, receipt = comparisons[0]
        command = _command_text(receipt)
        reason = (
            f"The diagnostics comparison {path} of `{command}` against the run's base shows no new "
            "diagnostics, but a comparison with no new diagnostics does not show that the command reports "
            "unresolved references, so AutoCode has not observed that they resolve."
        )
        if linked:
            if not base:
                problems.append(f"{subject}, but the run's original base revision could not be verified.")
                continue
            if unchecked := sorted(set(linked) - checked_documents):
                problems.append(
                    f"{subject}, but the cited comparison did not demonstrate a fresh checker that detects a broken "
                    f"reference in {', '.join(unchecked)}. Use the exact capture_command with {control_options.strip()} "
                    f"and `{check}`, then cite its control receipt."
                )
                continue
            reason = (
                "The fresh Sphinx comparisons detected their injected controls and added no observed reference "
                "diagnostics. This evidence leaves the checker's executable and the validity of every link unverified."
            )
        rows.append(
            {
                "source": "criterion_results",
                "id": cid,
                "claim": text,
                "observation": path,
                "status": UNVERIFIED,
                "reason": reason,
            }
        )
    return problems, rows


def _sensitive_reference_check(receipt: dict, claim_context: dict) -> bool:
    capture = (claim_context.get("attempt") or {}).get("capture_context") or {}
    revision = capture.get("source_revision") or claim_context.get("source_revision")
    proof = receipt.get("sphinx_reference_control") or {}
    return (
        isinstance(revision, str)
        and bool(revision)
        and isinstance(proof, dict)
        and proof.get("source_revision") == revision
        and reference_diagnostics.sensitivity_passed(receipt, Path(claim_context["workspace"]))
    )


# Admission --------------------------------------------------------------------------------------------


def record_rows(record: dict, source_stage: str, rows: list[dict]) -> None:
    """Save the unverified rows on a stage record, replacing earlier rows from the same stage."""
    kept = [row for row in record.get("claim_checks") or [] if row.get("stage") != source_stage]
    added = [{**row, "stage": source_stage} for row in rows if row["status"] == UNVERIFIED]
    if kept or added:
        record["claim_checks"] = kept + added


def tester_problems(state: RunState, validation: dict, record: dict) -> list[str]:
    """The Tester rule at admission (changed-code preflight); rows are saved only when nothing is refused."""
    problems, rows = judge("tester", validation, context(state, state.get("workspace"), record=record))
    if not problems:
        record_rows(record, "tester", rows)
    return problems


def admit(state: RunState, stage: str, value: dict, record: dict, workspace, run_dir) -> None:
    """Refuse a contradicted completion statement, record unverified ones, then merge the backlog."""
    if stage == "review_completion":
        problems, rows = judge(stage, value, context(state, workspace, run_dir, record=record))
        if problems:
            raise ValueError("\n\n".join(problems))
        record_rows(record, stage, rows)
    for entry in value.get("deferred_backlog", []):
        if entry not in state.setdefault("deferred_backlog", []):
            state["deferred_backlog"].append(entry)
