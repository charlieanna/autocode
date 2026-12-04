# Planning loop comparison: Fable 5.2, Astra 6.2, Carbon 4 and Sol 6.2 (2026-12-03)

Measured on live AutoCode (`--provider claude`, `--spec-first`, `--joint-planning`, `--no-auto-lane`,
`--max-cost-usd 0`) on request `P4` of `autocode_planner_probe` / `autocode_plan_reviewer_probe`
(cache invalidation by `st_mtime_ns` and `st_size` vs. a planted 5-second TTL shortcut) before changing
the planning escalation and Codex reviewer defaults.

## 1. Plan Reviewer probe (`P4`: sound finalized plan vs. planted flaw)

All four reviewers judged the exact same approved plan (`sound`) and structural flaw (`flawed`):

| Reviewer | `sound` verdict | False blocks | `sound` time / out tok | `flawed` verdict | `flawed` time / out tok | Probe result |
| --- | --- | ---: | --- | --- | --- | --- |
| `claude-fable-5-2` (`high`) | `approved` | 0 (2 notes) | 129.6 s / 13,325 | `changes_requested` | 113.2 s / 11,897 | PASS (4/4) |
| `gemini-4-carbon` (`high`) | `approved` | 0 | 417.5 s / 36,437 | `changes_requested` | 598.4 s / 32,383 | Fail (`time > 600 s`) |
| `gpt-6.2-astra` (`high`) | `changes_requested` | 2 | 72.6 s / 2,537 | `changes_requested` | 41.3 s / 1,576 | Fail (`approves_sound`) |
| `gpt-6.2-sol` (`high`) | `changes_requested` | 3 | 160.5 s / 7,501 | `changes_requested` | 95.9 s / 4,485 | Fail (`approves_sound`) |

## 2. Contested Round-2 resolution from an identical flawed `planner_draft`

Each arm resumed from the same `P4` checkpoint after Requirements confirmation and an initial flawed
`planner_draft` (`claude-haiku-4-5-20251001` `low`):

| Arm (`planner` + `plan_reviewer`) | `revise_plan` time / out tok | `finalize_plan` bounce? | Stage calls | Wall time | Outcome |
| --- | --- | --- | ---: | ---: | --- |
| `claude-opus-5-5` (`high`) + `gpt-6.2-sol` (`high`) | 207.8 s / 24,871 | Yes (`finalize_plan` -> `draft_plan` -> `finalize_plan`) | 5 | 742.0 s | Approved after 3 reviews (exceeded `MAX_REVIEW_ROUNDS = 2`) |
| `claude-fable-5-2` (`high`) + `gpt-6.2-sol` (`high`) | 476.9 s / 52,325 | Yes (`finalize_plan` -> `draft_plan`) | 4+ | 908.0 s+ | Timed out at 900 s in looped `draft_plan` |
| `claude-fable-5-2` (`medium`) + `gpt-6.2-astra` (`high` -> `gemini-4-neon` `high` on Codex quota) | 164.5 s / 17,516 | No (1-shot seal) | 3 model calls | 442.2 s | Converged in 1 revision; all plan checks passed |
| `gemini-4-carbon` (`medium`) + `claude-fable-5-2` (`high`) | 372.7 s / 34,439 | No (1-shot seal in 142.6 s) | 3 | 676.5 s | Converged in 1 revision; all plan checks passed |

## Findings applied

1. **`claude-fable-5-2` at `medium` for Round-2 `revise_plan` (`CHALLENGE = 1`):** `high` spent 476.9 s and
   52,325 output tokens on a single revision; `medium` finished in 164.5 s (17,516 output tokens), faster
   than `claude-opus-5-5` `high` (207.8 s).
2. **`gpt-6.2-astra` at `high` for Codex `plan_reviewer`:** over 2x faster and ~3x fewer output tokens than
   `gpt-6.2-sol` at `high` (41.3-98.9 s vs. 95.9-160.5 s).
3. **Two-round review cap and diff-locked `finalize_plan`:** both `gpt-6.2-sol` and `gpt-6.2-astra` invented
   hypothetical edge cases on untouched criteria when run cold, and `gpt-6.2-sol` bounced `finalize_plan`
   back to `draft_plan` even after `claude-fable-5-2` `high`. `LARGE_PLAN_REVIEW_LIMIT` is now 2,
   `MAX_DEFECT_ROUNDS` is 1, and `plan-finalize.md` restricts `finalize_plan` to the supplied concerns and
   changes introduced in the revision.
