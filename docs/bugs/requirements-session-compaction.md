# A long Requirements conversation paused on its own session's size (#4279)

**Seen:** a live grill-me csvcheck run, 2026-11-29 (`grill-me-eval/csvcheck-context-run.tar.gz`).
Every Requirements round resumed one Claude Code session, and each round's prompt carried the whole
handoff again (about 90 KB), so the session's largest request grew by about 30k tokens a round:
27,552 in round 1, 353,638 in round 12. In round 13 Claude Code auto-compacted the conversation at
384,080 tokens (its `autocompact_state` threshold was 384,000). AutoCode rightly refused the
compacted answer, then paused `WAITING_FOR_USER` and asked the person to `--abandon-stage` or name a
model with a larger window: a question about AutoCode's own machinery.

**Shared cause:** nothing bounded a resumed session by the window it actually runs in. The one
rotation bound, `--rotate-after-input-tokens` (default 1,000,000 cumulative input), knows nothing
of the session's window, so any role that resumes its session round after round reaches the
provider's summary first. Requirements is the role that resumes most, not the only one.

**Fix:**

- The Claude Code translator reports the session's limit from Claude Code's own `autocompact_state`
  row and each call's largest request (`context_window` on the terminal row); OpenCode and Kilo give
  the size a detected compaction happened after. `autocode_event_metrics` records it as the stage's
  `metrics.context_window`.
- `autocode_session_rotation` also retires a role's saved session when its next resume would reach
  that limit: the latest call's largest request plus the largest growth one resume has shown. On the
  csvcheck run that rotates before round 13 (353,638 + 35,281 = 388,919 >= 384,000) and not before
  round 12. Launch rotation and report repairs read the same answer.
- When a resumed session runs out of context anyway (a provider that reports no limit, or one round
  that grew more than any before it), `autocode_resumed_context_recovery` sets the attempt aside
  through the existing abandonment boundary and runs the stage again in a fresh session on the same
  model, once per session, recorded in `session_rotations`. A fresh session that does not fit still
  pauses with the model question: then the task or the window really is too small.

The refusal of a compacted answer is unchanged. Tests: `tests/test_resumed_context_recovery.py`.
