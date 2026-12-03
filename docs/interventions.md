# Queued interventions

[← Back to README](../README.md)

The browser can submit a durable change request without competing for the workspace
writer lock or changing `state.json`:

```text
["autocode", "intervention", "submit", "--workspace", "/project", "--run-dir", "/project/.autocode/runs/run", "--request-id", "request-123", "--kind", "feedback", "--text", "Keep the partial implementation", "--json"]
["autocode", "intervention", "submit", "--workspace", "/project", "--run-dir", "/project/.autocode/runs/run", "--request-id", "pause-124", "--kind", "pause", "--json"]
["autocode", "intervention", "inspect", "--workspace", "/project", "--run-dir", "/project/.autocode/runs/run", "--json"]
["autocode", "intervention", "withdraw", "--workspace", "/project", "--run-dir", "/project/.autocode/runs/run", "--request-id", "request-123", "--json"]
```

## Submission

`submit` writes only the canonical run's `.autocode/runs/<run>/interventions.json`
under a separate short-held inbox lock. It validates the Git workspace, canonical run
containment, direct regular `state.json`, checkpoint workspace pointer, and rejects
symlinked inbox or lock paths. The versioned receipt has `id`, `kind`, original `text`,
monotonic `order`, `submitted_at`, `observed_goal_token`, and
`boundary_pause_requested`. Both feedback and pause requests set that boundary intent;
they never start a provider or write `state.json` from the submitting process.

Request IDs are idempotency keys over `id`, `kind`, and original `text`: an identical
retry returns the original durable receipt without another record, while changed text or
kind under the same ID returns `request_conflict`. Concurrent submissions are serialized
by the inbox lock and receive durable order values. Corrupt, unsupported, unavailable,
locked, invalid, or failed-write inboxes return JSON errors and exit 2 without claiming a
receipt. `inspect` is read-only, creates neither inbox nor lock, and reports only pending
requests; it does not claim that a currently running older binary can consume them.

## Consumption

For a spec-first task that has not completed or stopped, `--kind message --text TEXT`
queues a conversation rather than assuming a requirements correction. Submission is
pending-only and uses the same exact request-ID deduplication as other interventions.
At a saved, idle checkpoint, the existing Requirements stage answers the message using
the task, requirements, plan and earlier exchanges. It may make focused read-only source
inspections to assess a technical question. A question restores the saved work checkpoint
without changing the plan, approvals, requirements sources or completed stages. An explicit
requested change keeps the reply and forwards the original human text through ordinary
planning and exact-plan review. Messages are answered in submission order.
A message already accepted before the final result is answered at that boundary too:
a question restores completion, while a change archives it and returns through review.
New messages after completion use the existing follow-up path instead. A runtime must
have recorded `intervention_capability.supports_messages=true` at an owned checkpoint
before a message can be accepted; updating a viewer alone cannot enable an older worker.

An explicit pause or stop wins over a message in the same batch. A message cannot release
an exhausted budget, an operational hold, uncertain work or an outstanding report repair.
It remains saved until that checkpoint can continue under its existing authority. Saving
a message itself launches no model. The ordinary named continuation runs its conversation;
the invocation may first return at the saved boundary with `needs.kind=continue`.

The workspace-lock owner checks the inbox after recovery and before every provider
admission, and after every saved stage result, including question, approval, review and
completion exits. Inbox acceptance and admission are serialized by the short inbox lock:
a request accepted before admission is consumed first; one accepted after admission waits
for that stage's saved boundary. The inbox lock is never held while a provider runs.
Consumption writes the applied receipt ledger and feedback event to authoritative
`state.json` before removing inbox records. A crash before that state write leaves the
request pending; a crash after it is recovered by recognizing the applied ID and retrying
only inbox acknowledgement. If interruption follows inbox acknowledgement but precedes
the final state write, owner recovery clears the obsolete acknowledgement marker only
when every marked ID is already applied. Receipts retain their original IDs, text and
order.

Applied feedback saves a `brief_feedback` provenance event, preserves stage artifacts and
partial edits, archives stale validation/review authorization, invalidates goal approval,
and pauses before further planning. In an adaptive run, feedback bound to the exact
current plan at its approval or approved acceptance-test checkpoint reuses the saved
requirements and selects Planner revision (`draft_plan`). The feedback becomes a
traced requirement; the Planner may return a genuine requirements change to Requirements,
and independent review and fresh exact-plan approval remain required. Stale or missing
plan bindings, open questions, execution-time feedback and fixed planning flows retain
Requirements discovery. Consumption itself never starts a model: invoke
the existing explicit Continue action as an argument array, for example
`["autocode", "--workspace", "/project", "--run-dir", "/project/.autocode/runs/run", "--resume-paused"]`.
The revised brief still requires its exact displayed approval token. Pending feedback also
blocks goal approval, artifact approval and completion until the owner consumes it.

A pause-only request preserves the selected next stage and any valid goal approval. It
pauses at the next safe boundary with a `pause_intent`; `--resume-paused` records its
acknowledgement and resumes that selected stage. If the run was already held at another
pause (any `PAUSED_*` status, or an operational pause's AutoResolver request, answered
or not), the intent records that pause as `held_pause`, also when the same batch
carries feedback. A second pause keeps the `held_pause` of the first. Feedback applied
on its own records one too when the held pause is operational, unless that pause offers
feedback (an exhausted plan-review budget, or a validation-only stop whose request names
`--feedback`). `--resume-paused` then acknowledges the intervention and returns the run
to that pause, whose own resume rules apply in the same command: an operational pause is
released only by its own authority, and the stop reason says so. That authority includes
the one re-evaluation of corrective information already sent for its request, when the
intervention left the run as that information found it; a `--resume-paused` that finds
the pause still queued applies it under the held pause before that re-evaluation, so the
order of the two commands does not matter. An invocation that acknowledged that pause
itself (for example with the exhausted bound's flag or `--grant-recovery`) releases it
before applying the batch, so nothing is held then. `--retry-builder` is not such an
acknowledgement here: it is checked only after the batch is applied, so the batch is
applied under the held pause, the retry is not applied, and you send it again with
`--resume-paused`. A pause submitted with `--now` (#3263) does not wait for the running step: the stage
supervisor checks the inbox once a second, ends the provider as at a time limit (kind `person`), keeps
its partial work and logs as a timed-out attempt is kept, and the pause then applies at that boundary
with the reason "Stopped by you…"; resuming runs the step again (a stopped Builder continues from its
partial work, not the Completion Reviewer, #3334). The status view offers it as
`view.pause.stop_now` when the inspected live controller records that it can end a step. A message submitted with `--now` (#3259) ends
the running step the same way, but the run does not pause: Requirements answers the message at that
boundary, a question returns to the ended step and an explicit change goes back through planning. The
status view uses that same controller observation for `chat.input.now_command`. Both immediate offers follow the
live invocation's birth-bound receipt. A checkpoint written by another runtime cannot add an immediate offer.
The boundary pause remains available under its existing rules. `--pause-after-stage` and the existing
run-local `pause-requested` file continue to stop at saved boundaries. `--status` is
read-only and adds `interventions` with inspector versus recorded-runner capability,
pending IDs/count, pause intent, applied receipts, inbox errors and blocked conditions.

Use `--task-planner-model`, `--builder-model`, `--tester-model`, or `--completion-model` to
explicitly override a role. Resuming keeps the saved engine, provider mapping and
limits unless overridden.

## Intervention ordering and recovery

Each request ID retains its original receipt after application. An identical explicit retry returns it without requeueing; changed text or kind under that ID is a conflict. Receipt order increases across consumed batches. The observed goal token is read under the inbox lock when accepting the request.

Submission and provider admission share the short inbox lock. Preparation occurs before admission; a request accepted first prevents the next provider launch. A request accepted after admission is queued while that stage finishes. The lock is released before waiting for the provider or asking for terminal input. Pending requests also prevent a prepared answer, goal approval, artifact approval or operator completion from committing. Stage results and recovery preserve completed work and consume earlier requests before committing any completion authorization.

The owner commits pause effects, feedback invalidation and applied receipt IDs in one authoritative state write before removing inbox requests. Restart recovers both acknowledgement crash windows without applying an ID twice. Pause confirmation requires the saved paused state, not merely a receipt. Explicit `--resume-paused` acknowledges a saved pause; feedback still requires the selected planning path and a newly displayed exact-token brief approval before implementation can resume.

Applied receipts include `applied_at`; explicit continuation adds `resumed_at` to previously applied receipts. Status exposes these durable timestamps. Submission retries omit these owner-only fields and continue to return the original acceptance receipt.

See also: [Workflow](workflow.md) · [Registry API](registry-api.md)
