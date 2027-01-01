# AutoCode inside your coding agent

[← Back to README](../README.md)

Keep working in Claude Code, Codex, Cursor or another coding agent. Once you have
a change, ask **"Use AutoCode to verify this change."** In Claude Code you can
also type `/autocode verify my changes`. The agent can reuse the goal, files and
base revision from the conversation. For a committed branch, name the target
branch if it is unclear. No prior AutoCode task or plan is required.

[Verification](#verify-a-change-you-made) replays the tests on the base and the
change and requests a read-only review. Look for the failing example, which
tests demonstrate the fix, any lost tests and what the reviewer could not check.
Ask for fixes separately. If you want AutoCode to plan and build a new change or
do a longer review, you can still delegate that explicitly.

## When the agent offers a check

After doing its own work, an agent can point out a concrete risk and ask once.

> Retrying a payment could charge the customer twice, and the tests only cover
> the first attempt. Would you like AutoCode to verify this change using your
> model account?

A clear **yes** to this offer authorizes one check of that same change. There's
no need to say AutoCode again. Decline or ignore it to leave things there.
A generic request to check the code gives the agent its usual review task.
A suggestion alone starts no tests, model review, edits or publication.

For automatic suggestions, enable the MCP server in [setup](#add-autocode-to-your-agents-with-setup)
and restart the agent. The host decides when to read MCP instructions or load a
skill. There is no background watcher. If your harness loads skills only by name,
put this rule in the project's agent instructions (for example `AGENTS.md` or
`CLAUDE.md`) alongside an installed skill or MCP server.

```text
After coding or a pre-merge review, finish your own checks first. If the diff
leaves a concrete risk or a missing regression test, name it and ask once
"Would you like AutoCode to verify this change using your model account?"
Make this the only question. Skip routine work, questions and changes already
checked or declined. Make no AutoCode call to offer a check. Only on an
explicit request for AutoCode or a clear yes to that offer, verify the same
diff with autocode_verify or autocode agent-step verify. Reuse the goal, files,
authoring tool and base. Poll the same check to completion. Report findings and gaps. Do not start a build or edit files.
```

## Available actions

| Operation | Claude Code plugin (`autocode agent-step`) | MCP server (`autocode mcp`) |
| --- | --- | --- |
| Check a change already made: its tests and another vendor's review, with no plan | `verify [--base REF] [--producer TOOL] [--files PATH ...] [--goal TEXT] [--no-review] [--check ID] [--wait SECONDS]` | `autocode_verify` |
| Start a run; it works until it needs you or completes | `start "REQUEST" [--conversation FILE] [--context TEXT \| --context-file PATH] [--workflow KIND] [--mode ID] [-- FLAGS]` | `autocode_start` |
| Every project's runs, finished ones with `show all`, to find a task from an earlier conversation (reads only) | `runs [--show active\|needs\|all]` | `autocode_runs` |
| Where the run stands (reads only), waiting up to a limit for its next stop | `status [--full] [--wait SECONDS]` | `autocode_status` |
| Pass on your decision, or continue | `answer`, `approve`, `revise`, `continue`, `follow-up` | `autocode_respond` |
| Pause a working run, or resume a paused run | `pause [--now]`, `resume [--max-seconds SECONDS \| --max-milestone-seconds SECONDS] [--expected-recovery-token TOKEN]` | `autocode_respond` (`pause`, `stop_now`, `resume`) |
| What the run has changed so far, as a diff (reads only) | `changes [--working]` | `autocode_changes` |
| Open or update a finished run's pull request | `pr` | `autocode_respond` (`open_pr`) |
| The completed run's evidence report | `evidence [--markdown]` | `autocode_evidence` |

Both reach a run only through the [task-run interface](task-run.md) (`TaskRun`
and its status view), and a check only through `autocode verify --json`, like any other integration, and use only the Python
standard library: installing AutoCode is all either needs, and neither adds a
dependency.

## What the agent may and may not decide

Your decisions stay yours. Every operation returns the status view's own fields
that say what happens next, unchanged: `status`, `done`, `pause_category`,
`pause_category_label`, `needs`, `next_command`, `workflow`, `stop_reason`,
`worktree` (where the run changes files), `pause` (the pause a working run
offers), `pull_request` (a finished run's pull request step) and `second_vendor`
(the second vendor checking the run, with its `line`), with the `progress` line, the `explanation`, the `run_dir`, and, while a plan
waits for approval, the `plan`: the plan's own terms as the status view's
`displayed_plan.review_markdown` holds them (what it delivers, each criterion and the test that
proves it, the tests it replaces, scope and limits), with none of the runner's records. The run
directory, request ids, hashes and the contract diff that `autocode --show-goal` also prints stay
there and in `status --full` (#4363). The agent shows you these at each stop.

The summary's `token` is the token the stop's step takes, whichever the stop (`needs.token`
for an approval, `needs.resolver_token` for an answer, `needs.job_retry_token` when a stopped
workflow job carries `needs.route`, or `recovery.token` when a recovery-bound `resume` such as
`PAUSED_TIME_LIMIT` or `PAUSED_MILESTONE_BUDGET` takes `AUTOCODE_EXPECTED_RECOVERY_TOKEN`), and `token_variable` names the
environment variable a `-` reads it from; both are null while the run works or needs no token.
`answer` also takes `QUESTION_ID=TEXT` and `--resolver-token` or `--job-retry-token`, the shapes the view's
`next_command` writes; `approve` accepts either positional `TOKEN` or `--token TOKEN`
(alias `--approve-goal`).

- **Plan approval** (`needs.kind` `approve_plan`) takes `needs.token` from the view
  whose plan you approved. Approval authorizes AutoCode to change files, so the
  agent approves only when you say so; a token from an older plan is refused before AutoCode is asked, with
  a plain message that the plan was revised since and that the agent shows you the current plan. Sending
  the approval of the plan in force again (a dropped connection) returns the current summary with
  `already_done` (`action`, `revision`, `approved_at`) and launches nothing, whether the run is working,
  stopped later or finished.
- **Plan changes** (`revise_plan`, at `approve_plan` or a pause whose chat input offers
  `--feedback` to revise the plan, such as `PAUSED_ACCEPTANCE_TESTS`,
  `PAUSED_DESIGN_CONFLICT`, `PAUSED_PLANNING_STALLED`, `PAUSED_PLANNING_BUDGET` or a
  repairable `PAUSED_COMPONENT_PLAN`) take your words for what to change; AutoCode
  drafts a revised plan for a new approval.
- **Tester assistance** uses the same answer action with `needs.audience = outer_agent`.
  When a rejected check needs fresh execution, the calling agent can give procedural guidance
  once per stage and milestone before the existing retry. The Tester or review checkpoint
  must run the check and supply authenticated evidence. This decision cannot go to the person.
- **Builder assistance** is an `answer` with `needs.audience = outer_agent`. Before a corrective
  Builder attempt the calling agent gets the failure, approved task and file scope once per
  milestone. Use `agent-step answer assist "CORRECTION" --token TOKEN` or MCP `autocode_respond`
  with action `answer`. The advice goes to the Builder only. The existing retry budget, plan,
  independent checks and spending cap still apply. To clarify requirements or scope send
  `ask-human: QUESTION` as the answer. Relay the resulting `human` question to the person and
  pass their reply as `clarification` with the new token. This returns to planning for approval.
- **Connection help** is an `answer` with `needs.request_kind = connection` (owner decision 2026-12-31).
  When two calls in a row on one connection (engine and provider) got no response before the provider's
  first event, AutoCode launches no third call and asks the calling agent; with no agent attached it asks
  the person (`needs.audience = human`). Answer `assist "retry"` once the provider should work, or
  `assist "ask-human: QUESTION"` when only the person can fix the network, VPN or sign-in, then pass their
  reply under the new token. Either answer launches the next call; two more silent calls ask again.
- **A question** (`answer`) takes your answer and `needs.resolver_token` from the
  view you answered. Several answers to questions of the same request go in one
  call (`answer ID TEXT --and ID TEXT`, MCP `answers`), under that one token; the
  questions left return under a new token. When none are left, the run continues on
  its own. When the person takes the recommended answer, or only says yes to the
  question that confirms what Requirements understood, the agent passes the question's
  `proposed_default` (`plan` for that confirmation): any other words are read as a change,
  so Requirements runs again and asks once more.
  When a question asks something the repository shows (the test command, where a setting lives), the
  agent looks it up and shows what it found beside the question as a suggestion; the answer is still yours
  (owner decision 2026-12-01). [Agent conformance](agent-conformance.md) checks that agents do these things.
- **A published blocker** also takes `answer`. Pass the person's choice for the single
  question with its current `needs.resolver_token`. AutoCode records the choice as
  corrective information and returns the new status. The reply alone never changes
  an approved plan or authorizes a retry.
- **Continue** works only when `needs.kind` is `continue`: the run needs nothing
  from anyone.
- **Pause** (`pause`, or `stop_now` to end the running step at once) works only
  while the run works, and only when you ask: it takes the pause the status view
  offers (`pause.next_command`, or its `stop_now`). The current step finishes and is saved (or, with `stop_now`, ends now), then
  the run stops at `PAUSED_INTERVENTION`.
- **Resume** (`resume`) works at a resumable `PAUSED_INTERVENTION` or `PAUSED_INVALID_OUTPUT`
  pause whose `next_command` resumes the run, and at `PAUSED_TIME_LIMIT` or
  `PAUSED_MILESTONE_BUDGET` when given `--max-seconds SECONDS` or `--max-milestone-seconds SECONDS`
  (MCP `max_seconds` or `max_milestone_seconds`) with `--expected-recovery-token TOKEN` (or `--token TOKEN`;
  `-` reads `AUTOCODE_EXPECTED_RECOVERY_TOKEN`, MCP `token` or `expected_recovery_token`). Any other
  pause is refused with its command.
- **A follow-up** (`follow_up`) works only once the run has finished: your next
  request is planned and approved like the first, on the same branch.
- **A pull request** (`open_pr`) works only for a finished run whose view offers
  `pull_request` (one that worked on its own branch, in a project whose remote is on
  GitHub), and only when you ask: it takes that step's `next_command`, which pushes the run's branch and opens, or updates, its draft
  pull request with the run's evidence. The step refuses unless the branch holds what
  the run's validation checked, and nothing is merged.
- **The run's changes** (`changes`) read only, so they work while the run works too:
  the view's `code_checkpoints.all_changes` diff of everything the run changed, from
  the code it saved, or with `--working` (MCP `working`) its `code_checkpoints.working`
  diff of what the running Builder has changed. Each is offered only once there is
  something to show.
- **Every other stop** (a human review, a recovery, a budget, an operational
  request from the Resolver) is refused with the command you run yourself:
  `next_command`.

A new run takes its start flags from the core's own lists: with the start flags of the run mode you chose (`--mode`,
MCP `mode`, an id from `autocode modes list`: `auto`, the default, where AutoCode picks
the lane from the first plan; `full`, the Slow lane; `fast`, the Fast lane; `plan`, Plan
only; `review`, Review only), and of the default place a new chat in the folder works (`autocode worktrees list`): in a Git checkout,
a worktree and branch of its own. When you ask your coding agent to delegate a task to AutoCode, the skill and MCP
instructions have it dispatch at once, with your request, the conversation that led to it and the terminal output
or stack trace already visible, without exploring or reading the repository first or attempting a preliminary
fix (Requirements inspects the repository itself) and without editing files in the workspace before starting a run
or while a run is working. Requirements checks your request against the repository:
when open questions, unconfirmed assumptions, approach alternatives or cross-repository
scope need your decision, the run stops at `answer` so you can still discuss codebase tradeoffs
with your coding agent and reply (including saying *"default"* or *"use the recommended defaults"* for
questions that carry a `proposed_default`: a reply of *"default"* is expanded into each question's
`proposed_default` in one call, and the agent asks you for any question whose `proposed_default` is empty);
when nothing is left open, it moves straight
into its own worktree, prepares the plan and stops at `approve_plan`, keeping spec-first
protected acceptance tests. If you already discussed the task in chat before starting AutoCode,
the agent passes that conversation as it happened (`start --conversation`, MCP
`conversation`): your messages word for word and its own replies in short, not a summary.
Your messages join the request, as yours; the whole conversation, the agent's replies with
them, joins the advisory context (`--context`, below), so no suggestion of the agent's is
recorded as something you asked for. Requirements reads both, takes what you decided,
counts the agent's suggestions only where you agreed to them, and asks you about what is left open (owner decision 2026-12-01: the
agent you talk with may not tell your decisions from its own suggestions). Saying
*"start AutoCode and finish it"* (or *"take it as far as you can"*) settles AutoCode's
questions with their recommended answers, which the agent names for you, and stops at
the plan: the plan, and any question without a recommended answer, stay yours (owner
decision 2026-12-01).
A review (`--workflow review` with `--mode` omitted or `review`, or the `review` mode;
`--workflow review` refuses any other `--mode`) runs in the Review only mode and
works in the folder itself (the core keeps a Review only run there): it judges the
folder as it is, uncommitted changes included, and writes only its findings. When you
ask AutoCode to review something (a change, a pull request, a branch, an issue or a design
document), the skill and the MCP instructions have the agent pass `--workflow review` (MCP
`workflow`) with no conflicting mode, and resolve a bare issue number (`#N`, `issue N` or
`OWNER/REPO#N`) against `origin` into its full GitHub URL in the request (`AgentStep.start`
resolves short `origin` issue/PR references too, keeping the request framed as a review so
`linked_issues` carries the issue text): without `--workflow review` Requirements may still
name a review, but the run is planned as a build and no stage reads the review's rule (seen
reviewing issue #4549, 2026-12-04). A finished review exposes `review_result` through the step
and MCP. Its outcome is `approve`, `request_changes` or `requirements_unverified`. The last
means the review completed but a material requirement remains unknown, so approval is withheld.
Its summary includes the checked evidence and remaining work. A confirmed blocker takes precedence.
For a PR, `freshness` also checks its current base and head. An unavailable or changed PR cannot
be reported as current.

A refused call changes nothing. Engine, model and budget flags are set when a run
starts (the skill's `start -- FLAGS`, the MCP server's own command line); later
calls use the run's saved settings. Each call is recorded in the run's
[activity log](execution.md#activity-log) with the caller `agent-step` or `mcp`.

No call waits for the work (#3984). A start, an approval, an answer or a continue
saves what it was given, hands the work to the run's next stop to a background
process, and returns at once with `working: true`. While `working` is true the
other fields describe a run still at work: there is nothing to decide yet. Read
the status again, with a wait (`--wait SECONDS`, MCP `wait_seconds`) shorter than
the agent's own tool time limit, until `working` is false, then act on that stop.
`working` is also true, with no `needs`, while a controller another process started
holds the run (the person's terminal, another client): the status view's
`controller` names it running or its lock held, and a decision sent meanwhile is
refused until it stops (#4446).
For example, Cursor moves a shell command to the background after 30 seconds, so
`--wait 25` there; Claude Code's Bash tool allows two minutes by default, so up to
`--wait 100`. The MCP route is free of the shell's limit, and one MCP call waits at
most 50 seconds whatever `wait_seconds` asks, under the 60-second tool limit of Claude
Code and Codex (#4360). After a call that timed out, failed or was interrupted, read
the status before saying anything about the run: the decision may have gone through.
Every advancing call takes the same wait, so a short task can still finish in one
call. While a run works, a call that would advance it again, its evidence, and a
new start in the same workspace are refused, never queued. The background process
outlives the agent's call and the MCP server; if it ends without recording how,
`background.state` is `lost` and the run's own status says what follows.

The background work's records and output are in `.autocode/agent-step/` in the
workspace (`RUN.log` holds the process's output).

Over MCP, a call that waits and carries a `progressToken` in its request's `_meta`
gets `notifications/progress` every few seconds while the run still works: its
`message` is the run's progress line (for example `Builder working · 1 of 3 tasks
done`) and `progress` counts up from 1, with no `total`, since how long the work
takes is unknown. A client that resets its tool timeout on progress can then wait
longer than that timeout in one call; any client can show the line to the person.
A call without a token gets no notifications.

## Set up AutoCode from an agent

A person driving AutoCode through a coding agent should not be asked which tool or model a
stage runs: the agent sets AutoCode up and reports the result. The skill tells it to read
one command, which asks nothing, launches no model and changes nothing:

```sh
autocode setup --json
```

`backends` says which tools are installed and signed in (Claude Code, Codex, Antigravity CLI,
Gemini CLI, OpenCode, Kilo), with each signed-out tool's sign-in command, which the person
runs in their own terminal. `new_runs_use` names the tool a new run takes, by the rule the
runner itself uses (#4440), and `routes` gives each stage's `tool`, `model`, `effort` and
`source`: `default` (AutoCode's default stage models), `second_vendor` (a checking stage that
another vendor's signed-in tool takes) or `chosen` (a choice saved with `autocode stages`). On
a machine with Claude Code and Codex signed in that is Opus 5.5 for Requirements and the
Planner, Sonnet 5.5 for the Builder, and GPT-6.2 Astra (Plan Reviewer) and GPT-6.2 Sol (Tester
and Completion Reviewer) on Codex; without Codex the checks go to Gemini 4 Neon on a signed-in
Antigravity CLI, and with Claude Code alone Fable 5.2 reviews the plan and Opus tests and
completes ([Default models](models.md#default-models)). The agent keeps these defaults, which
need no flag, and changes a stage only when the person names a model for it.

A stage whose model runs out of quota during a run first moves by itself to another
subscription model it can take ([When a role's quota runs out](models.md#when-a-roles-quota-runs-out)).
When AutoCode cannot move it, the run asks a `route-ROLE` question (at `answer`, or on
`needs.route` of a stopped workflow job's `retry_job`). The skill has the agent answer it
itself, through `autocode agent-step answer` (which saves the route and, at a stopped workflow
job, retries the job under the rotated token in the background), with the first model `autocode stages list
--run-dir RUN --json` offers on a signed-in subscription in the same order, never a model billed
per token through an API key; when none is left, the stage waits for its quota to reset.

## Add AutoCode to your agents with setup

`autocode setup` does this once for every coding agent it finds. In a terminal it lists
Claude Code, Codex, Antigravity and Cursor where it finds them, says whether each already has
AutoCode, then lists every change it would make and asks once before making any:

- **Claude Code:** the skill in `~/.claude/skills/autocode` (`$CLAUDE_CONFIG_DIR/skills`
  when that is set; nothing when the plugin below already carries it), and the MCP server
  at user scope, through Claude Code's own `claude mcp add --scope user autocode -- autocode mcp`.
- **Codex:** the skill in `~/.agents/skills/autocode`, the user skills folder Codex and other
  agents read, and the MCP server, through `codex mcp add autocode -- autocode mcp`.
- **Antigravity:** the skill in `~/.gemini/config/skills/autocode` (nothing when an `autocode`
  plugin in `~/.gemini/config/plugins` already carries it), and the MCP server in
  `~/.gemini/config/mcp_config.json`, through `agy mcp add autocode -- autocode mcp` when `agy`
  is on `PATH` or merged directly otherwise.
- **Cursor:** the MCP server in `~/.cursor/mcp.json`, keeping every other entry there. A file
  that is not a JSON object is reported and left as it is.

The MCP entries name `autocode` by its full path, since an app opened from the desktop may not
have your shell's `PATH`. The skill written is the one your installed AutoCode ships, so after an
upgrade `autocode setup` offers to replace an older copy. Restart an agent that was already open
so it loads AutoCode. `autocode setup --json` and a setup run outside a terminal change nothing in
your agents; `--json` reports each change as `agents`. `autocode doctor` shows whether each agent
it finds has AutoCode (its `agents` line) and names `autocode setup` when one does not.

Installation lets the agent offer verification. It does not authorize a check or a run.

## Claude Code plugin

Install the `autocode` CLI once (`pipx install autocode-supervisor`, then
`autocode setup`; see the [quickstart](quickstart.md)), then add the plugin in
Claude Code, in the terminal or the desktop app:

```text
/plugin install autocode --marketplace charlieanna/autocode
```

or from a shell:

```sh
claude plugin marketplace add charlieanna/autocode
claude plugin install autocode@autocode
```

Other agents that read skills can install the same skill from this repository with
`npx skills add charlieanna/autocode` ([skills.sh](https://skills.sh)) or
`gh skill install charlieanna/autocode autocode` (GitHub CLI 2.90 or later, which installs from the
latest GitHub release). Both find it through the repository's `skills.sh.json` and its
`examples/agent-step/skills/autocode` directory.

The plugin adds the AutoCode skill
([`examples/agent-step/skills/autocode`](../examples/agent-step/skills/autocode/SKILL.md)).
Ask for verification as above. To delegate a new feature, ask "Use AutoCode to
add a --json flag to the report command." Claude starts the run, shows you its
questions and plan, and passes on only your answers and approval. Without the plugin,
copy that directory to `.claude/skills/autocode` in a project or `~/.claude/skills/autocode`.

The skill runs `autocode agent-step`, so it needs only `autocode` on `PATH`. It adds no
engine or model flags: the run uses the account and models `autocode setup` saved. The
steps can also be run by hand. Each prints one JSON summary; a refusal exits 1 with
the reason on stderr:

```sh
autocode agent-step start "Add a --json flag to the report command"
autocode agent-step status --wait 25
autocode agent-step answer QUESTION_ID "Use snake_case keys" --token TOKEN
autocode agent-step revise "Keep the old text output as the default"
autocode agent-step approve TOKEN
autocode agent-step continue
autocode agent-step pause
autocode agent-step resume
autocode agent-step evidence --markdown
autocode agent-step follow-up "Also document the flag in the README"
```

`--workspace PATH` (default: the current directory) selects the repository and
`--run-dir RUN` the run when the workspace has more than one. The skill passes a token
as the step's argument, so each of its commands starts with `autocode agent-step` and
one Claude Code permission rule, `Bash(autocode agent-step:*)`, covers them; `autocode
setup` offers to add it with `mcp__autocode` (#4359). A token is the lock on what the
person was shown, not a secret: a token argument of `-` is still read from the variable
the view's `next_command` names (or from standard input when that variable is unset).
Engine and model flags for a new run follow `--` on `start`
(`autocode agent-step start "..." -- --engine codex`). `python -m autocode_cli.autocode_agent_step`
runs the same command line.

A run started this way works in a worktree and branch of its own, named in the summary's
`worktree` (`path`, `branch`): Requirements reads your folder as it is, and from the
Planner on the run works in the worktree, so your folder is not changed. Review the
branch and merge it when it is done.

`revise` passes the person's requested changes to a plan that waits for approval;
AutoCode drafts a revised plan, which comes back for approval under a new token.
`follow-up` asks a finished run for the next change: it goes back through
Requirements and the plan on the same branch, like the first request.
When earlier turns in your coding session already investigated a bug or inspected
code before calling AutoCode, `--context TEXT` or `--context-file PATH` on `start`
and `follow-up` (MCP `context`) hands those reproduction outputs, stack traces,
`path:line` notes and root-cause hypotheses to Requirements and the Planner, and
after approval to the Builder, the Tester and the Completion Reviewer (the Resolver
through the Completion Reviewer handoff), where the approved plan wins over it; the
acceptance-test writer and the Investigator do not receive it. It is passed
separately from `brief`, so AutoCode saves the rediscovery without recording
unconfirmed outer-agent hypotheses as requirements you stated.

## MCP server

```sh
autocode mcp --workspace /path/to/project -- --engine claude
```

The server speaks MCP over standard input and output. It serves the workspace it
starts on and, when a call names one as `workspace`, any other project you have run
AutoCode in (a folder `autocode_runs` lists runs of); a folder you have not used
AutoCode in is refused, so an agent never starts a run somewhere you did not.
Everything after `--` is the engine, model and budget flags for runs it starts, in
every project: the agent cannot change them. With no flags, runs use the
account and models `autocode setup` saved.

For Codex, add it once:

```sh
codex mcp add autocode -- autocode mcp
```

Use the MCP server from Codex rather than the skill. The skill's steps start and supervise
model processes, which Codex's sandbox refuses ("Cannot enumerate provider processes"), so
each step would have to run outside the sandbox; the MCP server runs outside it already.
One call waits at most 50 seconds, below Codex's tool timeout for the server (`tool_timeout_sec`,
60 seconds unless you set it). To try it without changing Codex's configuration:

```sh
codex exec -c 'mcp_servers.autocode.command="autocode"' \
  -c 'mcp_servers.autocode.args=["mcp","--workspace","."]' "Use the autocode tools to ..."
```

For Claude Code (`.mcp.json`) or Cursor (`.cursor/mcp.json` in the project, or `~/.cursor/mcp.json` globally), add:

```json
{
  "mcpServers": {
    "autocode": {
      "command": "autocode",
      "args": ["mcp", "--workspace", "."]
    }
  }
}
```

The tools return the summary as JSON text and as `structuredContent`. A refusal is
a tool result with `isError` and the reason, so the agent can read it. Tool
arguments are checked against each tool's schema, and an argument it does not
name, such as `options`, is refused. `autocode_respond` takes the same decisions as
the steps above: `approve_plan`, `revise_plan`, `answer` (one `question_id` and `text`,
or several `answers`), `continue`, `follow_up`, `pause`, `stop_now`, `resume` and
`open_pr`; `autocode_start` takes the run `mode` the person chose, and `autocode_changes`
the run's diff.

### Every project's runs

The server has a sixth tool, `autocode_runs`, so you can ask the agent "what is AutoCode
running?" from any project. It returns what `autocode runs --all --json` prints: `counts`
of every run by bucket (`needs you`, `working`, `settled`, `unreadable`) and one row per
run with its `workspace`, `title`, `branch` (the run's own worktree branch, or null), `approved_plan` (`{revision, approved_at}` of the plan in force, or null), `status`, `pause_category_label`, `phase`, `updated_at`
and `next_command`. `show` selects the rows: `active` (the default: runs that need you or
are still working), `needs` (only runs that need you) or `all` (finished runs too).

It reads only. The other tools act on the server's own workspace unless a call names a
listed project as `workspace`, or a listed row's own `workspace` (a run in its task worktree names that
worktree). With the skill, the `runs` step (`autocode agent-step runs [--show active|needs|all]`) prints the
same rows, and `--workspace PATH` on a step acts in that project.

When you ask about a task from an earlier conversation, the agent lists the runs with `show all` (the skill:
`autocode agent-step runs --show all`, which takes no `--run-dir`), matches your words against each row's
`title`, asks you which one when more than one matches, reads that run's status with the row's `run_dir`
(and its `workspace` for another project) and tells you its `branch`, the plan you approved
(`approved_plan`) and what it needs next. Listing and reading starts, approves and continues nothing.
Launch records of a run in a task worktree live under the project that owns the worktree, so a read
through the project or through the worktree finds the same working run.

## Verify a change you made

To check a change the agent or the person already made, uncommitted or on a branch, the agent runs
[`autocode verify`](cli.md#entry-points) for you: no run, no plan and no approval (owner decision
2026-11-30). It compares everything that differs from `HEAD` (or `base`), untracked files included,
runs the project's tests on the base and on the change in scratch copies, then has one model of another
vendor review the diff and those results. It writes nothing in your folder but its evidence under
`.autocode/verify/`.

- skill: `autocode agent-step verify --producer claude --files calc.py --goal "Make sub return a - b" --wait 50`, then, while `working` is true,
  `autocode agent-step verify --check CHECK --wait 50`;
- MCP: `autocode_verify` with `{"producer": "codex", "files": ["calc.py"], "goal": "Make sub return a - b", "wait_seconds": 50}`, then with `{"check": CHECK}`.

`producer` is the tool that wrote the change: the agent passes its own when it made it, so the review
is by another vendor (Codex, agy, Gemini CLI and Claude Code are also recognized without it, by the environment markers each sets), and `person` when you made it. When no
tool of another vendor is signed in, the first signed-in tool reviews it anyway and the report says it is
the same vendor (`review.same_vendor`), so a machine with only Claude Code still gets a review (#4362).
`files` are the paths you changed (a directory takes the changed files under it): the review reads only their diff, the tests still run whole, and a path the change does not touch fails the check. `goal` is one line of what the change is for, shown to the reviewer as the requirement; a goal of several lines fails the check. Never paste your reasoning: nothing else reaches the reviewer. The check works in a process of its
own, like a run, so no call waits longer than `wait`. It ends `done` with `report` (the tests the change
breaks as `regressions`, changed tests that fail, tests that passed before and are now removed, renamed or
skipped as `lost_tests`, whatever else the tests fail the change for as `other_failures`, the review's
`findings`, and what it could not establish as `unverified`) and `defects`, its count of the tests it breaks,
failing changed tests, lost tests, other failures and blocking findings, and `outcome`: `defects`, `no_defects`
when a model reviewed the change, `no_defects_tests_only` (`review_ran: false`) when tests show the change
without a model review, `requirements_unverified` when a material requirement remains unknown, or
`not_checked`, with `defects` then null rather than 0. `not_checked` has two
reasons: no test or review established the change (no test shows it and no model reviewed it), or the
checkout changed, or could not be snapshotted again, while it was checked. A check ends `failed` with `error`
when it could not check (not a Git checkout, an unknown base, a bad `--files` or `--goal`, a snapshot Git refused).

The result also says exactly what was checked, the same through the CLI, the agent step and MCP:

- `change`: `base` (the commit compared with), `snapshot` (the Git tree id of the working tree as the check
  saw it: committed, staged, unstaged and untracked files that are not ignored, taken without touching your
  index, `HEAD` or files), `files` (each changed path with its `status`, `added`, `modified` or `deleted`,
  and whether it is `untracked`) and `check_id`;
- `test_outcome`: `defects` (a test regressed, a changed test fails, a test was lost or the suite failed),
  `shown` (a test shows the change), `not_shown` (tests ran and none shows it) or `not_run` (no test
  command);
- `review_outcome`: `blocking`, `approved`, `requirements_unverified`, `skipped` (`--no-review`), `unavailable` (no reviewer could be
  chosen) or `failed` (a reviewer ran but gave no usable answer). A favorable review never hides a failing
  test, and green tests never hide a blocking finding;
- `gaps`: what the check could not show even when it found no defect (no test shows the change, no or a
  same-vendor review, a reviewer of unknown independence, each unverified item). With no defect and gaps,
  the text describes what remains unverified, and the agent reports the gaps to you;
- `check_id`: the name of the saved report under `.autocode/verify/`; `autocode verify --show CHECK_ID`
  prints it again without running anything, with its original snapshot;
- `next`: structured continuation directive (`action` is `fix_and_reverify` with `files`, `ranges` and
  `command`, `escalate_to_run` after two failed re-checks on the same base and `--files` scope with the
  `autocode agent-step start` `command`, or `none`).

The agent tells you the defects and the gaps and fixes the defects only when you ask, following `next.action`
and stopping after `escalate_to_run`.

A longer, planned review of a change is still a review run: `start "Review the uncommitted change ..."
--workflow review` (MCP: `autocode_start` with `"workflow": "review"`). It takes the same path as every
task (#3010) and starts in the Review only mode, which writes nothing but `review/findings.json`.

## Inside an AutoCode stage: no second AutoCode

AutoCode's own stages (Requirements, Planner, Builder, Tester and the rest) run your coding agent in
the workspace, and a stage process may hold repository instructions that ask it to run AutoCode
itself. It cannot: every process AutoCode launches as a stage is marked with `AUTOCODE_STAGE` in
its environment, and each start entry point checks that marker and refuses with one plain message
before anything is written or started:

> AUTOCODE_STAGE is set: this process runs inside an AutoCode stage, so it refuses to start another AutoCode run or check. Reading status is still allowed; start it outside a stage.

The refusal covers the bare `autocode` run (including `autocode resume` and a `--run-dir`
continuation), `autocode agent-step start` (this skill's `start`), the MCP `autocode_start` tool,
and `autocode verify` through the CLI, `autocode agent-step verify` and the MCP `autocode_verify`
tool when it would start a new check: no run directory, worktree or check record appears, and the
exit is the entry point's own refusal code (2 for the CLI and `autocode verify`, 1 for
`agent-step`, an `isError` tool result over MCP). Reads and standalone migration stay allowed:
`status`, `changes`, `evidence`, `autocode --status`, `autocode status`, `autocode explain`,
`autocode --dry-run`, `autocode runs --json`, `autocode report-check`, `verify --check ID` reading
a saved check, and standalone `autocode --migrate-only --run-dir RUN` all answer as they do outside
a stage. A person, or your agent outside an AutoCode stage, starts the run or the check as usual.


A GitHub issue handoff can use `autocode agent-step start "Fix this issue" --issue "#42"`. The issue must belong to the workspace origin. AutoCode reads it in the background and reports a failed lookup through status. The agent returns to the conversation after starting and reads status when asked for an update.
