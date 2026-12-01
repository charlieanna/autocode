"""The runner's own replay bookkeeping in a review handoff: kept whole in the context artifact, not inline.

The runner re-runs the Tester's checks in a clean copy (``validation.check_replay``). For each check it
records what it judges from (the exit code, the test results, the output and its hash) and the bookkeeping
that makes the replay its own: which files and modules the command loaded (``source_binding``), the process
tree that supervised it (``supervision``), how it was scheduled, and the inventories of the original and
candidate test files behind the protected-test verdict. No stage prompt asks a reviewer to read that
bookkeeping, and in the 21 Completion Reviewer prompts of 14 live runs (2026-11-30) it was a fifth of the
prompt: the largest single block, written to the prompt cache in full by the run's most expensive stage.

For the Completion Reviewer and the checkpoint review, that bookkeeping moves whole into the hash-pinned
context artifact, and the handoff names where. Everything a reviewer judges from stays inline: the replay's
verdict and receipt path, each check's exit codes, results, output path and hash, errors and timeout, whether
it was executed or reused and why, and the protected-test verdict, meaning, changed tests and binding hash.
The Tester keeps its packet: its contained launch binds the exact proof it was shown. Lossless by reference,
as ``autocode_passing_detail`` does for long passing lists. Pure: the caller passes the packet it already
copied and the dict of moved fields.
"""

from __future__ import annotations

import copy

STAGES = ("review_completion", "review_checkpoint")
FIELD = "check_replay_bookkeeping"
MARKER = "replay_detail_instruction"
# Per replayed check: what proves the replay was the runner's own, not what the check showed.
CHECK_KEYS = ("source_binding", "supervision", "supervision_sha256")
# Kept inline from a check's scheduling record: whether the check ran again or was reused, and why.
SCHEDULING_KEPT = ("action", "reason")
# The protected-test verdict's file inventories; its verdict, meaning, changed tests and binding stay inline.
PROTECTED_KEYS = ("candidate", "original")
INSTRUCTION = (
    "The runner's own bookkeeping for each replayed check (the files and modules the command loaded, the "
    "supervising process tree, the full scheduling record) and the protected-test file inventories are kept "
    "whole in context_artifact (path and SHA-256 below) under {field}; details_artifact names the key of each "
    "record. Every verdict, exit code, test result, output path and hash, error, timeout, execution or reuse "
    "decision and protected-test verdict stays inline. Read the artifact before relying on how a check was "
    "bound or supervised. Missing, unreadable or hash-mismatched artifacts are unverified evidence, never "
    "permission to infer PASS. Every obligation and gate still applies."
)


def move(result, moved) -> None:
    """Move ``result``'s replay bookkeeping into ``moved`` in place, leaving a pointer per record."""
    if result.get("stage") not in STAGES or result.get("context_artifact"):
        return
    validation = result.get("validation")
    replay = validation.get("check_replay") if isinstance(validation, dict) else None
    if not isinstance(replay, dict) or MARKER in replay:
        return
    saved: dict[str, dict] = {}
    rows = replay.get("checks")
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            continue
        record = {key: copy.deepcopy(row[key]) for key in CHECK_KEYS if row.get(key) is not None}
        scheduling = row.get("scheduling")
        kept: dict | None = None
        if isinstance(scheduling, dict) and set(scheduling) - set(SCHEDULING_KEPT):
            record["scheduling"] = copy.deepcopy(scheduling)
            kept = {name: scheduling[name] for name in SCHEDULING_KEPT if name in scheduling}
        if not record:
            continue
        key = f"checks/{index}"
        saved[key] = record
        for name in CHECK_KEYS:
            row.pop(name, None)
        if kept is not None:
            row["scheduling"] = kept
        row["details_artifact"] = {"field": FIELD, "key": key}
    protected = replay.get("protected_tests")
    if isinstance(protected, dict):
        record = {key: copy.deepcopy(protected[key]) for key in PROTECTED_KEYS if protected.get(key) is not None}
        if record:
            saved["protected_tests"] = record
            for name in record:
                protected.pop(name)
            protected["details_artifact"] = {"field": FIELD, "key": "protected_tests"}
    if saved:
        moved[FIELD] = saved
        replay[MARKER] = INSTRUCTION.format(field=FIELD)
