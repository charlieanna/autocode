"""A planned check that fails identically on the base is the base's failure, not the change's (#3160).

The runner's clean replay (autocode_check_replay) runs every check the approved plan names on the
current source, and a failure there used to count against the change whatever its cause. Three
self-fix runs planned repository-wide checks (a linter over the whole tree, the repository's own test
selector) and ended as their change's failure on a lint error the base revision already had, in a file
the change never touched (#3160). Before such a failure counts, the runner runs the same command once
in a clean copy of the base revision (autocode_base_command.run) and ``judge`` compares the two.
The failure is attributed to the base only when every one of these holds; anything else keeps it the
change's, as before:

- the command is one the approved plan names, never one a Validator reported (the replay decides that);
- it is not a test runner the runner recognizes (autocode_verification_commands.command_framework).
  Tests are judged by name: the regression proof needs the change's own tests to fail on the base and
  pass on the candidate, and preservation compares every named outcome with the base;
- both runs completed, without a runner error or a time limit, and exited with the same nonzero code;
- their whole output is the same once each copy's own directory is replaced by one placeholder.
  A change that moves the failure at all (another message, another line, another file) is the change's.

A planned step that declares a test runner's nonzero exit ("Before production edits, run `go test ./pkg -run
X` and assert exit 1") states a fail-first observation: the change's tests fail on the original code. On the
change it can only fail, and the base revision alone lacks those tests, so comparing outputs says nothing
(#4559). ``judge_fail_first`` takes it instead: the step's own test command, run once on the change, passes
with its source established, and the regression proof, passed on the same source, saw at least one of the
tests it ran fail on the original code with the change's tests and pass with the change. That is the
observation the step declared, and it is recorded as ``fail_first``; anything short of it is the change's.

The decision and its reason are recorded on the check's replay row (``base_attribution``), which is
shown with the replay's evidence and in the evidence report. It is AutoCode's own decision; a person is
never asked (AGENTS.md "What a person is asked"). The caller supplies the base runner, so this module
imports nothing from the runner.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

try:
    from . import autocode_command_receipt as command_receipt
    from . import autocode_scratch_location as scratch_location
    from . import autocode_verification_commands as verification_commands
    from . import autocode_verification_expectations as verification_expectations
except ImportError:
    import autocode_command_receipt as command_receipt
    import autocode_scratch_location as scratch_location
    import autocode_verification_commands as verification_commands
    import autocode_verification_expectations as verification_expectations

BASE, CHANGE, FAIL_FIRST = "base", "change", "fail_first"
PLACEHOLDER = b"<clean-copy>"


def eligible(command) -> bool:
    """Whether a planned command's failure may be compared with the base: any plain command except a
    test runner the runner recognizes, whose tests are judged by name instead."""
    return (
        isinstance(command, str) and bool(command.strip()) and verification_commands.command_framework(command) is None
    )


def candidate_root(row):
    """The clean copy the replay ran ``row`` in: autocode_verify.scratch_run writes its log beside the
    ``scratch/tree`` it runs in. A guess that is wrong only leaves the outputs different."""
    output = row.get("output")
    return (
        str(scratch_location.scratch_root(Path(output).parent) / "tree") if isinstance(output, str) and output else None
    )


def _output(path, root):
    """The run's whole output with its copy's directory replaced, or None when it cannot be read."""
    try:
        data = Path(path).read_bytes()
    except (OSError, TypeError, ValueError):
        return None
    if root:
        for spelling in dict.fromkeys((str(Path(root).resolve()), str(root))):
            data = data.replace(spelling.encode(), PLACEHOLDER)
    return data


def _failed(row):
    return bool(row.get("error") or row.get("timed_out") or row.get("exit_code") != 0)


def judge(candidate, base, *, normalize=None):
    """Attribute ``candidate`` (the failed replay row) to the base revision or to the change.

    ``base`` is the same command's receipt from a clean copy of the base revision, naming its copy as
    ``tree``. Returns the record saved as the row's ``base_attribution``: ``kind`` is BASE or CHANGE,
    with the reason and the base run's exit code, output and digest.

    ``normalize`` optionally rewrites both outputs after each copy's directory is replaced, before they
    are compared. The protected-test replay (#3944) uses it to erase a test runner's own timing summary
    (``Ran N tests in 0.001s``), which varies between runs but is not a failure detail; it never touches
    failure-message content, so a changed assertion, value or exception still moves the output."""
    record = {
        "kind": CHANGE,
        "base_exit_code": base.get("exit_code"),
        "base_timed_out": bool(base.get("timed_out")),
        "base_error": base.get("error") or "",
        "base_output": base.get("output"),
        "base_output_sha256": base.get("output_sha256"),
        **{"base_" + name: value for name, value in command_receipt.project(base).items()},
    }
    if candidate.get("error") or candidate.get("timed_out") or not command_receipt.completed(candidate):
        return {**record, "reason": "The check did not complete on the change, so the base cannot explain it."}
    if base.get("error") or base.get("timed_out") or not command_receipt.completed(base):
        return {**record, "reason": "The check could not be completed on the base revision."}
    if not _failed(base):
        return {**record, "reason": "The check passes on the base revision, so the change broke it."}
    if base.get("exit_code") != candidate.get("exit_code"):
        return {
            **record,
            "reason": f"The check exits {base.get('exit_code')} on the base revision, not "
            f"{candidate.get('exit_code')}, so the change altered how it fails.",
        }
    before = _output(base.get("output"), base.get("tree"))
    after = _output(candidate.get("output"), candidate_root(candidate))
    if before is None or after is None:
        return {**record, "reason": "The output of one of the two runs could not be read, so they cannot be compared."}
    if normalize is not None:
        before, after = normalize(before), normalize(after)
    if before != after:
        return {
            **record,
            "reason": "The check fails on the base revision too, but its output differs, so the change "
            "altered how it fails.",
        }
    return {
        **record,
        "kind": BASE,
        "normalized_output_sha256": hashlib.sha256(after).hexdigest(),
        "reason": f"The check fails identically on the base revision (exit {base.get('exit_code')}, the same "
        "output): the failure was already there before this change, so it is attributed to the base and "
        "not counted as the change's.",
    }


def fail_first_step(command):
    """``(test command, declared exit)`` when a planned check declares a nonzero exit of a test runner the
    runner recognizes (verification_expectations.wrapped), else None."""
    declared = verification_expectations.unwrapped(command)
    if declared and declared[1] != 0 and verification_commands.command_framework(declared[0]) is not None:
        return declared
    return None


def judge_fail_first(step, proof, source_revision, source_reason=""):
    """Whether a failed fail-first step (``fail_first_step``) is the observation it declared, not the change's
    failure. ``step`` is its test command's receipt on the change, ``proof`` the run's regression proof and
    ``source_reason`` why the step run's source could not be established, if it could not."""
    results = step.get("results") if isinstance(step.get("results"), dict) else {}
    passed = [name for name in results.get("passed") or [] if isinstance(name, str)]
    proof = proof if isinstance(proof, dict) else {}
    proved = sorted(set(passed) & set(proof.get("fail_to_pass") or []))
    record = {
        "kind": CHANGE,
        "step_command": step.get("command"),
        "step_exit_code": step.get("exit_code"),
        "step_output": step.get("output"),
        "step_output_sha256": step.get("output_sha256"),
        "proved": proved,
    }
    if step.get("error") or step.get("timed_out") or not command_receipt.completed(step):
        return {**record, "reason": "The step's test command did not complete with the change."}
    if source_reason:
        return {**record, "reason": f"The step's test command ran source that is not established: {source_reason}"}
    if step.get("exit_code") != 0:
        return {**record, "reason": f"The step's test command exits {step.get('exit_code')} with the change."}
    if not passed or results.get("failed") or results.get("collection_errors") or results.get("complete") is not True:
        return {**record, "reason": "The step's test command names no passing test with the change."}
    if proof.get("verdict") != "PASS" or not source_revision or proof.get("source_revision") != source_revision:
        return {
            **record,
            "reason": "The regression proof has not passed on this source, so nothing shows the "
            "step's tests failing on the original code.",
        }
    if not proved:
        return {
            **record,
            "reason": "The regression proof saw none of the tests the step runs fail on the original code.",
        }
    return {
        **record,
        "kind": FAIL_FIRST,
        "reason": f"A fail-first step: its tests ({', '.join(proved[:3])}{', ...' if len(proved) > 3 else ''}) "
        "fail on the original code with the change's tests, as the regression proof observed, and pass with "
        "the change, so it is not the change's failure.",
    }


def unavailable(reason):
    """The record of a comparison that could not run: the failure stays the change's."""
    return {"kind": CHANGE, "reason": reason}
