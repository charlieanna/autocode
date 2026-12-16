"""A regression proof that does not pass becomes a runner-owned blocking finding (#2475).

A Tester can honestly report PASS while the runner's own regression proof refuses the change: a
named test missing, existing behavior unproven, a test that passes on base failing now. Before this
module a Completion Reviewer that still asked to complete stopped the run at the completion gate,
and resuming only repeated the same review, so the person was handed a stop about AutoCode's own
machinery. Instead, before a judge reviews a source, ``reconcile`` opens (or refreshes) one blocking
finding with source ``runner`` naming the proof's reasons, and closes it once the proof passes on a
source it has not failed on. The ordinary route then carries it: the reviewers and the Resolver see
it in ``open_findings``, and a correction task assigns it to the Builder (``actionable_findings``).

Before the Tester of a source whose proof does not pass, the finding goes straight back to the Builder once
(``builder_round``): the Tester could only relay what the runner already decided.

A reviewer that asks to complete while the finding is open is sent back once for that source with
SEND_BACK_NOTE (``send_back``); a second request for the same source pauses PAUSED_COMPLETION_REVIEW,
which the Investigator takes (autocode_stuck_job.RETRYABLE), never a person question. The same holds
when a test the original code passes failed on a source whose proof then passed (``intermittent``,
#2942): the finding stays open, and the request is sent back with INTERMITTENT_NOTE instead of stopping
at the completion gate. When every test that failed was one the flaky-test recheck saw pass again on that
source (``passed_again``), the passing proof settles the finding instead (``flake_settled``): the
Builder cannot change a test the change does not own.

Only this module writes or closes ``runner`` findings marked ``regression_proof``. Imports nothing
above the findings ledger; the caller passes whether the proof is owed and proven.
State: findings_ledger rows with source ``runner``, ``regression_proof``, ``failed_revisions`` and ``builder_rounds``;
``unresolved_findings``; ``completion_sent_back`` (shared with units.autoreview.completion_review:
one send-back per artifact).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_findings as findings_ledger
    from . import autocode_run_status as run_status
    from . import autocode_util as util
except ImportError:
    import autocode_findings as findings_ledger
    import autocode_run_status as run_status
    import autocode_util as util

SOURCE = "runner"
MARK = "regression_proof"
SEND_BACK_NOTE = (
    "The runner refused completion: its regression proof does not pass for this source, and its "
    "blocking finding stays open until the proof passes on new source. Return REWORK so the Builder "
    "can correct the change or its tests."
)
# The suite judgment's words for a test that passed on the original code and failed with the change
# (autocode_verify_judgment.judge_suite): a proof that failed only for this on a source and then passed on the
# same source saw that test fail intermittently with the change (#2942).
REGRESSED = "Tests that pass on base fail on the candidate"
INTERMITTENT_NOTE = (
    "The runner refused completion: its regression proof of this source failed because a test that passes on "
    "the original code failed with the change, and the same source then passed. A test that fails some of the "
    "time with the change counts as flaky only when it also fails on the original code, which the runner did not "
    "see, so its blocking finding stays open until the proof passes on new source. Return REWORK so the Builder "
    "can make the change, or the test, reliable."
)
STOP = (
    "The Completion Reviewer asked again to complete while the runner's regression proof does not pass "
    "for this source; the Investigator decides how the work continues"
)
# Direct Builder rounds for one open proof finding before the Tester launches (``builder_round``).
BUILDER_ROUNDS = 1
BUILDER_NOTE = (
    "The runner's regression proof does not pass on this source, so the Tester has not been started. Correct the "
    "change or its tests until the proof passes, keeping the approved criteria, their test names and the task's "
    "affected paths. Run the approved checks before you report."
)


def open_rows(state: RunState):
    return [row for row in findings_ledger.open_entries(state, SOURCE) if row.get(MARK)]


def reconcile(
    state: RunState, revision, *, required, proved, reason="", settle_same_revision_ids=(), settle_evidence=None
):
    """Open, refresh or close the proof finding for the source a judge is about to review; returns the open row.

    ``required`` and ``proved`` are autocode_regression.required/complete for final completion, and
    ``reason`` its rejection. Only a proof of ``revision`` opens one; a proved source the finding has
    not failed on closes it, as does a contract that no longer owes a proof. ``settle_evidence`` maps a
    settled id to its resolution evidence when the caller's exception names more than the new receipt.
    """
    at = util.now()
    rows = open_rows(state)
    proof = state.get("regression_proof") or {}
    if proved or not required:
        for row in rows:
            if (
                not required
                or revision not in (row.get("failed_revisions") or [])
                or row.get("id") in settle_same_revision_ids
            ):
                # Closed where the other runner findings are: by the receipt that settled it.
                findings_ledger.settle(
                    row,
                    "resolved",
                    resolved_at=at,
                    resolved_in=proof.get("path")
                    if required
                    else "The approved contract no longer owes a regression proof",
                    resolution_evidence=(settle_evidence or {}).get(row.get("id"))
                    or f"Runner regression proof passes on source {str(revision)[:12]}"
                    if required
                    else "The approved contract no longer owes a regression proof",
                )
        return None
    if proof.get("source_revision") != revision or not reason:
        return rows[0] if rows else None
    text = (
        f"The runner's regression proof does not pass on source {str(revision)[:12]}. {reason[:1500]}. "
        "Completion needs it to pass; correct the change or its tests."
    )
    evidence = f"Runner regression proof receipt: {proof.get('path')}"
    row = rows[0] if rows else None
    if row is None:
        row = {
            "id": findings_ledger.allocate_id(state),
            "source": SOURCE,
            "severity": "high",
            "finding": text,
            "evidence": evidence,
            "blocking": True,
            "status": "open",
            "opened_at": at,
            "opened_in": proof.get("path"),
            "scope": findings_ledger.report_scope(state),
            "times_reported": 1,
            "last_reported_at": at,
            "last_reported_in": proof.get("path"),
            "assigned_task": None,
            MARK: True,
        }
        findings_ledger.ledger(state).append(row)
    elif row.get("finding") != text or revision not in (row.get("failed_revisions") or []):
        row.update(
            finding=text,
            evidence=evidence,
            times_reported=row.get("times_reported", 1) + 1,
            last_reported_at=at,
            last_reported_in=proof.get("path"),
        )
    if revision not in row.setdefault("failed_revisions", []):
        row["failed_revisions"].append(revision)
    flaky = row.setdefault("flaky_revisions", {})
    flaky.pop(revision, None)
    if tests := passed_again(proof):
        flaky[revision] = {"tests": tests, "receipt": proof.get("path")}
    brief = {key: row[key] for key in ("id", "source", "severity", "finding", "evidence", "blocking")}
    state["unresolved_findings"] = [
        *[item for item in state.get("unresolved_findings") or [] if item.get("id") != row["id"]],
        brief,
    ]
    return row


def passed_again(proof) -> list[str]:
    """The tests a failing proof failed only because they then passed again on the same source, or [].

    The proof's one failure must be the suite judgment's REGRESSED line, with nothing unverified, and every
    test it names must be one the flaky-test recheck (autocode_suite_flakes) ran again on the candidate and
    saw pass: a suite test no due case names and no changed file mentions, which failed once with the
    change. Anything else (another failure, a test the recheck did not run, a rerun that failed or did not
    report it) is not this case.
    """
    failures = proof.get("failures") or []
    if proof.get("unverified") or len(failures) != 1 or not str(failures[0]).startswith(REGRESSED + ": "):
        return []
    named = set(str(failures[0])[len(REGRESSED) + 2 :].split(", "))
    rows = {row.get("test"): row for row in (proof.get("suite_flakes") or {}).get("tests") or []}
    for test in named:
        runs = (rows.get(test) or {}).get("candidate") or []
        if len(runs) < 2 or runs[0] != "fail" or any(run != "pass" for run in runs[1:]):
            return []
    return sorted(named)


def flake_settled(row, revision, proof) -> str | None:
    """Resolution evidence when ``row`` failed ``revision`` only on tests that then passed, else None.

    ``proof`` is the passing proof of the same source. A pre-existing suite test that failed once with the
    change, passed every rerun of the recheck and passes the runner's later full proof of the unchanged
    source is a flake, not a regression: the Builder cannot change a test the change does not own, so
    holding the finding open could only stop the run (#2942). The failing receipt stays named.
    """
    flaky = (row.get("flaky_revisions") or {}).get(revision)
    if not flaky or proof.get("source_revision") != revision or proof.get("verdict") != "PASS":
        return None
    return (
        f"Settled as a flaky test, not a regression: {', '.join(flaky['tests'])} failed once on source "
        f"{str(revision)[:12]} ({flaky.get('receipt')}), passed every rerun of the flaky-test recheck there, and "
        f"the runner's later proof of the same source passes ({proof.get('path')})"
    )


def intermittent(state: RunState, revision) -> bool:
    """Whether an open proof finding failed this source only because a test the original code passes failed.

    The caller asks once the proof of ``revision`` passes again: reconcile leaves such a finding open (a later
    pass must not hide a failure that comes and goes), so without this route the completion gate stopped
    the run on it at PAUSED_COMPLETION_GATE, a stop about AutoCode's own machinery.
    """
    return any(
        revision in (row.get("failed_revisions") or []) and REGRESSED in (row.get("finding") or "")
        for row in open_rows(state)
    )


def _non_abandoned_builders(state: RunState) -> int:
    return sum(
        1
        for row in (state.get("stages") or [])
        if isinstance(row, dict)
        and (row.get("original_stage") or row.get("stage")) == "builder"
        and not row.get("abandoned")
    )


def builder_round(state: RunState, revision) -> bool:
    """Before the Tester, return an open proof finding of ``revision`` to the Builder, BUILDER_ROUNDS times.

    A proof that does not pass already decides the review: completion needs it to pass, and the Tester could
    only relay it. In 204 saved runs, 23 of the 32 first returns to the Builder were such a proof, each relayed
    by a Tester and often a Completion Reviewer, Resolver and Investigator ($29.55 in all); the next Builder
    round alone fixed 11 of the 17 whose proof failed. So the Builder gets the finding (it is in
    ``unresolved_findings``) without a model call. A finding whose rounds are spent, or a proof the caller judged
    the Builder cannot change, keeps the existing route: the Tester runs and the finding stays blocking. True
    when the run was sent to the Builder and the Tester must not launch now. State: the finding row's
    ``builder_rounds``, the sources it was returned for.
    """
    proof = state.get("regression_proof") or {}
    if proof.get("source_revision") != revision or proof.get("verdict") not in ("FAIL", "UNVERIFIED"):
        return False
    row = next((row for row in open_rows(state) if revision in (row.get("failed_revisions") or [])), None)
    if row is None or len(row.get("builder_rounds") or []) >= BUILDER_ROUNDS:
        return False
    row.setdefault("builder_rounds", []).append(
        {
            "source_revision": revision,
            "receipt": proof.get("path"),
            "at": util.now(),
            "prior_builders": _non_abandoned_builders(state),
        }
    )
    flaky = (row.get("flaky_revisions") or {}).get(revision)
    flake_note = (
        " Note: "
        + ", ".join(flaky["tests"])
        + " already passed every rerun on this source; do not modify unrelated existing tests or timing waits to chase a baseline flake."
        if flaky and flaky.get("tests")
        else ""
    )
    # No review ran, so this is not a new iteration: the run's iteration limit counts review rounds.
    run_status.running(
        state,
        "EXECUTING",
        next_stage="builder",
        next_action=f"{BUILDER_NOTE} Finding {row['id']}: {row['finding']} Proof receipt: {proof.get('path')}{flake_note}",
    )
    return True


def _builder_ran_since(state: RunState, queued: dict) -> bool:
    if isinstance(queued.get("prior_builders"), int):
        return _non_abandoned_builders(state) != queued["prior_builders"]
    stages = state.get("stages") or []
    receipt = queued.get("receipt")
    if receipt:
        proof_idx = next(
            (
                idx
                for idx in range(len(stages) - 1, -1, -1)
                if isinstance(stages[idx], dict) and stages[idx].get("output") == receipt
            ),
            None,
        )
        if proof_idx is not None:
            return any(
                isinstance(row, dict)
                and (row.get("original_stage") or row.get("stage")) == "builder"
                and not row.get("abandoned")
                for row in stages[proof_idx + 1 :]
            )
    at = queued.get("at")
    return bool(
        at
        and any(
            isinstance(row, dict)
            and (row.get("original_stage") or row.get("stage")) == "builder"
            and not row.get("abandoned")
            and bool(row.get("started_at"))
            and str(row["started_at"]) >= str(at)
            for row in stages
        )
    )


def owns_builder_round(state: RunState, revision) -> bool:
    """True when the next Builder round is the one ``builder_round`` queued for this failing proof."""
    proof = state.get("regression_proof") or {}
    if not revision or proof.get("source_revision") != revision or proof.get("verdict") not in ("FAIL", "UNVERIFIED"):
        return False
    for row in open_rows(state):
        rounds = row.get("builder_rounds") or []
        last = rounds[-1] if rounds else None
        if (
            isinstance(last, dict)
            and last.get("source_revision") == revision
            and last.get("receipt") == proof.get("path")
            and not _builder_ran_since(state, last)
        ):
            return True
    return False


def builder_rounds_taken(state: RunState) -> int:
    """How many Builder stages of this run were builder_round's, which no review sent back."""
    return sum(
        len(row.get("builder_rounds") or [])
        for row in state.get("findings_ledger", [])
        if row.get("source") == SOURCE and row.get(MARK)
    )


def send_back(state: RunState, revision, note=SEND_BACK_NOTE):
    """The fields for a completion request refused while the proof finding is open.

    The first time for this source the Completion Reviewer reviews again with ``note`` (SEND_BACK_NOTE, or
    INTERMITTENT_NOTE when the proof failed and then passed on it); the second pauses
    PAUSED_COMPLETION_REVIEW for the Investigator.
    """
    if state.get("completion_sent_back") == revision:
        return run_status.pause({}, "PAUSED_COMPLETION_REVIEW", STOP)
    state["completion_sent_back"] = revision
    return {"status": "RUNNING", "stop_reason": note}
