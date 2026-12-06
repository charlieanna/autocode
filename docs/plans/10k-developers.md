# Reaching 10,000 Weekly Active Developers

**First milestone — 5 of 10 pilot developers come back with a second ticket.** Recruit 10 developers who
each bring a real bug from their own repository. At least 5 must voluntarily hand AutoCode a second,
distinct real ticket within 14 days of their first pilot attempt, starting at setup. Count each person
once. All 10 stay in the denominator, including developers blocked at setup or on their first ticket.

Tracking issue: `#4548`. Companion architecture plan: [`clean-core-v2.md`](clean-core-v2.md) (`#4549`).

## 1. Target and core value proposition

- The long-term goal is **10,000 weekly active developers** who use AutoCode in Claude Code, Codex or
  Cursor on their own repositories and introduce it to teammates through pull requests.
- A developer hands off one GitHub issue, keeps working in chat, and returns to a verified draft PR.
  Its receipt shows the reviewer which test failed on the original code and passed on the fix.
- Use the configured workflow for pilot deliveries. Before choosing a long-term default, compare the full
  pipeline with planning, one agent build and independent verification on pilot bugs. In the matched-Builder
  comparison on 28 catalog tasks, the two workflows correctly reported completion on 22 and 24 tasks,
  respectively. Each task ran once per workflow. [Comparison](../bugs/stage-ablation-paired-runs.md)
  · [Single-agent proposal](single-agent-use.md)

## 2. Product work by scope

### 2.1 Background handoff and plan approval (`tools/agent_skill/SKILL.md`, `tools/autocode_agent_step.py`)

- **Problem today:** `SKILL.md` instructs the host agent to loop on `autocode agent-step status --wait 25`
  in the foreground, tying up the user's active Claude/Cursor chat while pausing twice (Requirements, then
  Plan—often 10 to 20 minutes) before unattended building even starts.
- **Phase 1.** `agent-step start` already returns while the run works in the background, and `#4546`
  (`84d62a79c3`) already ends `SKILL.md`'s foreground wait for `--issue` handoffs. Remaining Phase 1 work:
  end the foreground wait on non-issue handoffs, notify the developer when the plan is ready, show the plan
  in chat, and use the public approval action for the exact revision displayed. Route genuine product
  questions to the developer. A clear ticket should need one plan approval.
- **Later decision.** Revisit the proposed `--autopilot` delegation for overnight and batch tickets after
  observing where pilot runs need a human decision.

### 2.2 Actionable `autocode board` + OS notifications (`tools/autocode_board.py`)

- **Problem today:** `autocode board` is strictly read-only (`docs/task-lanes.md` — developers must copy-paste
  backslash-wrapped token commands out of curses into another terminal), and AutoCode emits no desktop
  notifications when a background run stops or finishes.
- **Later options for developers handling several runs**
  - Upgrade `autocode board` to invoke public `TaskRun` / `agent-step` actions directly with single keys:
    approve the displayed plan (`a`), select numbered question answers (`1`–`9`), inspect the diff (`d`),
    open/update a Draft PR (`p`), and file a redacted stop report (`r`)—never showing raw internal tokens.
  - Emit native macOS and Linux desktop notifications whenever a background run needs a decision or finishes
    a Draft PR, while also supporting conversational triage (`/autocode` inbox) inside Claude Code, Codex and
    Cursor.

### 2.3 Checking the task worktree (`tools/autocode_workspaces.py`, `tools/autocode_pull_request.py`)

- A new Git worktree can be missing dependencies or generated files that the project tests need.
- **Phase 1.** Check that the project's own tests collect from the task worktree before spending build
  budget. If collection fails, show the failed check and what the runner reported. If verification stops
  later, show the saved branch and exact evidence gap. Open the draft PR after the approved fix passes
  independent verification.
- **Later options.** Use observed failures to prioritize declarative `[worktree]` setup or support for
  installed dependencies such as `.venv` and `node_modules`. Publication of an explicitly labeled
  `[Unverified] Draft PR` would require a separate product decision.

### 2.4 Daily habit triggers and URL intake (`tools/agent_skill/SKILL.md`, `tools/autocode_github.py`)

- **Problem today:** `SKILL.md` forbids ever suggesting AutoCode unless named, and tasks require typing prose
  briefs rather than pointing at existing tickets or PRs.
- **Phase 1 (landed in `#4546`, `84d62a79c3`).** Accept an explicit request such as “Use AutoCode for #412”
  or a GitHub issue URL in the developer's current repository via `--issue` across `agent-step`, `mcp`,
  `taskrun`, and `SKILL.md`.
- **Later options.** Extend intake to PR review comments (`autocode fix-pr 89`) and failing GitHub Actions
  URLs. Evaluate a contextual handoff offer when someone asks to work on something else in parallel.

### 2.5 "Spare My Active Editor" offload routing (`tools/autocode_setup.py`, `tools/autocode_connected_engine.py`)

- **Problem today:** `autocode_quota_fallback.py` switches tools only *after* exhausting the primary
  subscription to 0%, so parallel background runs on Claude Code can rate-limit the developer's foreground
  Claude session mid-workday.
- **Later routing option**
  - Record the user's primary foreground editor/tool (`foreground_tool`) and offer a **"Spare my active
    editor"** routing preset that places heavy background Builder/rework stages on signed-in secondary
    subscriptions first (`codex`, `agy`, `gemini`, `opencode`/`kilocode` plans) while keeping cross-vendor
    verification intact. Checks routed to the primary subscription would still consume its quota.

### 2.6 Day-0 install and 10-second `autocode setup` (`tools/autocode_setup.py`, `docs/install.md`)

- **Problem today:** installing requires Python 3.11+ and `pipx` (unfamiliar to many TS/Go/Rust developers),
  tagged PyPI releases lag `SKILL.md` on `master`, and interactive `autocode setup` prompts already-signed-in
  Claude/Codex users to install OpenCode/Kilo via `npm` and pick models for all 7 stages before run #1.
- **Later packaging and setup options**
  - Provide a zero-Python-prerequisite 1-line installer (`curl -fsSL ... | sh` via standalone/`uv`-managed
    bundle and `brew install`, targeting `homebrew-core`) and automated release tagging synced with `SKILL.md`.
  - Streamline `autocode setup` (`#4551`, `347a93e25c`, already added Antigravity `agy` skill/MCP wiring
    alongside Claude Code, Codex, and Cursor): when at least one native engine (`claude`, `codex`, `agy`,
    `gemini`) is signed in, skip the OpenCode/Kilo install prompt and skip the 7-stage model picker—confirming
    only agent skill/MCP wiring, `foreground_tool`, and the opt-in outcome ping in ~10 seconds.

### 2.7 Reviewer-friendly viral PR format (`tools/autocode_pull_request.py`)

- **Problem today:** `autocode pr` writes the entire raw `evidence --markdown` report (up to 60 KB) directly
  into the PR body, creating review fatigue instead of winning over teammates.
- **Phase 1 deliverable.** Summarize the problem, cause and fix at the top of the verified draft PR. Add a
  short **Verification Receipt** naming the regression test and its before/after result, the changed-line
  mutation results, the reviewer and verdict, and any evidence gaps. Put the full audit under `<details>`.

### 2.8 Privacy-safe WAU measurement and 1-key stop reporting

- **Problem today:** `usage.jsonl` is local-only, giving zero visibility into weekly active users or field
  failure rates across languages and runners.
- Use pilot notes and existing run evidence to measure the first milestone.
- **Later opt-in reporting options**
  - Ask once during `autocode setup` for an **explicit opt-in** anonymous outcome ping (never silent; sends
    no code, file paths or prompts—only `{anon_id, version, runner, outcome, stop_code, duration_bucket}`).
  - Add a 1-key `r` action in `autocode board` (`autocode report-stop`) that generates a redacted GitHub
    issue report when a run hits an unexpected stop.

## 3. Execution and growth sequence

### Phase 1 — One GitHub issue to a verified draft PR

1. Take one issue number or URL and hand it to the background run. Release the foreground chat.
2. Check test collection in the task worktree. Notify the developer when the plan is ready and accept
   their approval of the displayed revision through the existing agent interface.
3. Build and independently verify the fix. Deliver the draft PR with its short verification receipt,
   or surface the exact blocker and saved work in the run.
4. For each pilot developer, record their start date, first ticket and outcome, and the date and issue of
   any second handoff they initiate. The first milestone is reached when **at least 5 of the original 10**
   return voluntarily with another real ticket within their own 14-day window.

Alongside repeat use, record time to the first verified PR, how many of the ten get one without an operator
repairing AutoCode (target 7 of 10), and observed false completions (target zero). Track separately whether
a teammate who reviewed the receipt starts a task. These measures help explain the pilot result.

### Phase 2 — Address friction observed in the pilot

After the repeat-use milestone, prioritize by where the ten developers stalled or asked for help. Use the
options above to choose among easier installation and setup, worktree bootstrapping, additional intake
channels, board controls, subscription offload and opt-in outcome reporting.

### Phase 3 — Seed Acquisition (0 → 1,000 ICs) & Team Expansion (1,000 → 10,000 WAU)

1. For the “Caught Lying” launch, publish reproducible `arena/` comparisons on 30–50 real open-source bugs and a 90-second demo.
   Show correct deliveries, honest stops and false completions for each workflow. Share the results on
   Hacker News, X and Reddit.
2. **Ecosystem directories:** publish listings in the Claude Code Plugin Marketplace, Cursor MCP directories,
   `skills.sh` and `homebrew-core`.
3. Contribute fixes welcomed by open-source maintainers. Track whether people who review a verification
   receipt go on to use AutoCode in their own repositories.

## 4. Implementation boundaries

Phase 1 uses the public task-run interface to show the plan, accept approval for that revision, and
offer the existing draft PR action after verification. The plan-ready notification takes the developer
back to that decision in their agent.

Proposals for delegated approval, board actions, setup defaults, contextual suggestions and publishing
unverified work can be considered individually after the pilot. Record any adopted change in the
corresponding section of `AGENTS.md` when it lands.
