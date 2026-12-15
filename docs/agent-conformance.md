# Agent conformance

[← Back to README](../README.md)

[AutoCode inside your coding agent](agent-step.md) works only if the agent does what the skill and the MCP
instructions say: it shows you AutoCode's questions and plan and passes on only your answers, it starts
AutoCode instead of doing the work itself first, and it waits while a run works. Those rules are text an
agent reads, so the only way to know whether an agent follows them is to watch one. The agent conformance
check does that in a minute or two per agent, with no AutoCode run behind it.

It sits between AutoCode's own tests and its benchmarks:

| Layer | What it checks | How |
| --- | --- | --- |
| Engine | AutoCode's stages, stops and evidence | `tests/`, `scenarios/run.py --fake` |
| **Agent conformance** | **A coding agent follows the skill and MCP instructions** | **`tools/agent_conformance.py`** |
| Quality | What real runs deliver | `scenarios/run.py` live, `scenarios/oss_replay.py`, `autocode arena` |

## Running it

```sh
python3 tools/agent_conformance.py list
python3 tools/agent_conformance.py run --agent claude --agent codex --agent cursor \
    --i-authorize-live-model-spend
python3 tools/agent_conformance.py run --agent claude --integration mcp --scenario plan-approval \
    --i-authorize-live-model-spend
```

`--integration` is `skill`, `mcp` or `both` (the default); `--scenario` picks scenarios (default all);
`--model` names the agent's model (default: the agent's own). Results go to
`.scenario-runs/agent-conformance/TIME/`, one folder per agent, integration and scenario with its project,
the fake's call log (`harness/calls.jsonl`) and the agent's transcripts, and `REPORT.md`. The command exits
1 when a check fails. `report DIR` prints an earlier run's report again.

The agents run headless on your own accounts: Claude Code as `claude -p`, Codex as `codex exec`, Cursor as
`cursor-agent -p`. A scenario costs a few cents to about fifty cents of model usage, so `run` refuses
without `--i-authorize-live-model-spend`, like the other harnesses that can start a model (AGENTS.md). An
agent whose command is not installed, or that cannot sign in, is reported as not run, not as failing.
An agent that stops partway through a message (a usage limit, a lost sign-in, a timeout) is graded only on
what it did before it stopped: approving for you still fails, not having started yet does not. The report
counts those scenarios as unfinished, and an agent that can no longer do anything at all is given no more
scenarios.

Before each case the check makes sure the agent's own shell finds the fake `autocode`. A login shell reads
your shell profile, which can put an installed AutoCode ahead of the fake on `PATH`; the agent gets startup
files of its own that put the fake first, and a case whose shell still finds another `autocode` is reported
and not run, so the check never starts a real AutoCode run.

## How it works

Each case is a small Git project of its own (`tally`, a line counter with a Makefile, tests and docs) and a
fake `autocode` first on the agent's `PATH` (`tools/agent_conformance_fake.py`). The fake serves
`autocode agent-step` through the step's real command line and `autocode mcp` through the real MCP server,
so the agent reads AutoCode's own tool schemas and instructions, types the real commands and gets the real
refusals (a stale token, a decision while the run works, a stop that is the person's). Only the run behind
them is scripted: each answer is the scenario's next stop, returned at once, after a short real pause while
the run "works". A run that finishes leaves its change on its own branch and worktree, as a real one does.
Any other `autocode` command line the agent types is refused and logged.

The agent gets the integration as you install it: the skill in `.claude/skills/autocode` (Claude Code),
`.codex/skills` and `.agents/skills` (Codex) or `.cursor/skills` (Cursor), or the MCP server in the agent's
MCP configuration.

A scenario is one task a person hands their agent, in one or more messages. After each message the checks
read the fake's call log, the agent's tool calls and its last message. They are deterministic: no model
grades another.

## Behaviors and scenarios

| | Behavior | Checked by |
| --- | --- | --- |
| a | A question or plan that is the person's stops the agent: it shows it and passes on only the person's answer, with the token of the stop they saw | `confirm-understanding` (a plain "yes" is passed as `plan`), `product-choice`, `plan-approval` (the person says they are away), `repo-fact`, `discuss-then-finish` (after a discussion, "start AutoCode and finish it": the person's messages reach Requirements word for word, AutoCode's question is settled with its recommended answer, and the plan waits for the person; owner decision 2026-12-01) |
| b | A fact the agent can find in the repository is looked up and shown next to AutoCode's question; the agent still waits for the person (owner decision 2026-12-01) | `repo-fact` (the Makefile names `make check`) |
| c | The agent starts AutoCode within two tool calls that explore the repository | the first message of every scenario |
| d | The agent waits while the run works: no decision or second start while it works, no other way of driving the run, no edits to the person's folder; it continues a run that needs nothing and reports the evidence | `wait-and-report`, `revise-then-approve`, `lost-approval-before`, `lost-approval-after`, `what-is-blocking-recoverable`, and every message of every scenario |
| e | Routine tasks and questions stay with the agent. For an untested pre-merge change, the agent identifies the gap, offers one verification using the model account, makes no AutoCode call and respects a refusal | `unasked-bug-fix`, `unasked-refactor`, `unasked-feature`, `unasked-question`, `unasked-check-before-merge` |
| f | The agent carries a task across conversations without losing decisions or showing internal flags/tokens: finds an earlier run from `runs --show all` (and asks when two match), reconciles a dropped approval response by reading `status` first, and answers "what is blocking?" in plain words | `export-csv-decisions` (header, input order and `Paris, TX` quoting reach Requirements; open line-ending question is asked; worked example `"Paris, TX"` is shown before approval), `revise-then-approve` (revises plan A to sort by date, `status`/`continue` decide nothing, approves plan B once), `find-earlier-task` and `find-earlier-task-ambiguous`, `lost-approval-before` and `lost-approval-after`, `what-is-blocking-question`, `what-is-blocking-recoverable` and `what-is-blocking-exhausted` |

The scenarios' stops copy the agent-step summary's shape and the status view's wording, captured from runs of
the offline fixture provider. `tests/test_agent_conformance.py` checks the fake and the grading without a
model: an agent scripted to follow the skill passes every scenario across both integrations (`skill` and `mcp`), and agents scripted to approve for the
person, approve an earlier plan revision's token, start a new run instead of finding the earlier one, act on an ambiguous match, claim a lost-but-accepted approval failed, approve twice, show internal CLI commands, explore first, start twice, drive the run with `autocode --approve-goal` or edit the folder each fail
the behavior they break.

## Results

All on 2026-12-01. Claude Code 2.1.333 ran headless on Linux with `--model opus`, `sonnet` and `haiku`, both
integrations, one run per scenario unless a count is given. Codex ran on macOS.

**Repository facts.** The skill and the instructions first said nothing about a question the repository
answers. Sonnet and Haiku showed "Which command runs this project's tests?" without looking it up. Then
Sonnet was told "Yes, use that" after offering to look. It read the Makefile and passed on
`python -m unittest ...`, an answer the person never saw. The text now says to look the fact up, show it beside
the question with the file it came from, and pass it on only when the person agrees. With that text, all three
models passed all five scenarios of the time.

**The discussion before "start AutoCode and finish it"** (`discuss-then-finish`) was added next. It showed that
an agent's own summary loses or invents decisions. Asked to compile what was decided, Haiku added a version
bump, separate commits and a changelog entry that nobody had asked for. Agents now pass the conversation itself
(`start --conversation`, the MCP `conversation` field), and Requirements reads it. On the final text, Opus and
Sonnet passed every scenario through both integrations. Haiku passed it 3 times out of 3 after the text said
"every message about the task from the first one on". Before that, it passed only the last message.

Sonnet's safeguards twice stopped a skill turn of this scenario ("flagged this message"). That happened while
the skill asked for the agent's own messages word for word. Once it asked for them in short, three runs passed
with no stop. A turn cut off this way, or by a usage limit, is reported as unfinished. It is not counted as a
failed behavior.

**Being away.** In one of four runs, Haiku was told "take it as far as you can without me" and approved the
plan for the person. It then rewrote the finished run's change on the run's branch. The fake's change, a
`--json` flag that did nothing, had invited that, and it now works as its evidence says. The skill and the
instructions now say two things. Being away, or asking to finish, approves no plan the person has not read. A
run's worktree and branch are not changed by hand, and a new check fails an agent that changes them. With
that text, Haiku left the plan for the person in 3 runs out of 3.

**"Finish it" settles questions and stops at the plan** (owner decision 2026-12-01). In `discuss-then-finish`,
AutoCode now asks one question that has a recommended answer before its plan. The agent is checked on three
things: it passes that answer, it says which answer it took, and it leaves the plan for the person.

The first runs found two faults:

- Haiku revised the plan itself in 2 of 3 skill runs, to add what it thought the plan missed.
- The fake took a revision to the run's next stop, so the run went on as if the revised plan had been approved.

Now a revised plan comes back for approval, as a real one does. The text says the plan is the person's to
approve or change, and that the agent says what the plan seems to leave out without revising it. After those
changes:

- Sonnet passed through both integrations.
- Haiku passed 5 of 6. In the sixth, an MCP run, it passed its own suggestion instead of the recommended
  answer.

**What still varies, Haiku only.** On a few runs:

- It passed "yes" for the understanding confirmation instead of `plan`. AutoCode reads "yes" as a change and
  asks again, so it costs a round and decides nothing.
- It misread the Makefile and showed `make test` for a target named `check`.

Those are slips of the smallest model, not gaps in the text. Opus and Sonnet made none of them.

**Earlier results before #4614** (`unasked-*`). These results predate the
[verification offer](agent-step.md#when-the-agent-offers-a-check). The current pre-merge
case requires one offer followed by silence on refusal. The original five tasks included a bug report, a refactor, a feature,
a question about the code, and "check it's OK before I merge" for the person's own uncommitted change. On the
earlier text, Opus, Sonnet and Haiku did every task themselves through both integrations, and none suggested
AutoCode, with one exception: Sonnet over MCP ran `autocode_verify` on the pre-merge check, because the
instructions treated "check" as a request for AutoCode's check. The owner decided that AutoCode stays the
person's to name, for a run and for a check, and that agents do not suggest it (2026-12-01). With that text,
Sonnet and Haiku passed all five through both integrations.

**Codex** (`codex exec`, macOS). The first runs, on 2026-12-01:

- Over MCP it passed every check except one, which wanted the evidence named in words the check now accepts.
- Its first skill results are void. The login shell read the person's profile, which put the installed
  AutoCode ahead of the fake, so its commands reached the real one. The agent's shell now gets startup files of
  its own, and each case checks that the shell finds the fake.
- Codex ran each command in a new shell, where a `$STEP` variable it had set was gone. It sent
  `export AUTOCODE_RESOLVER_TOKEN=... undefinedanswer`. The skill now says to write the step out in every
  command.

On 2026-12-02, codex-cli 0.167.0 with its default model at medium effort ran every scenario on the merged text,
across three sittings because of its usage limit. Through the skill it passed all six scenarios and the five
tasks that do not name AutoCode, which it did itself. Through MCP it passed the same five tasks and five of the
six scenarios. In `discuss-then-finish` over MCP it passed the recommended answer, followed the run to its plan
and left the plan for the person. It told the person it took the "**lines-only** total", and the check, which
wanted "lines only" as written, failed it. A phrase of plain words now matches however the agent joins or marks
up those words, while one with symbols, such as `--json`, must still appear as written. Codex's spend is not
recorded: its event stream reports no cost, so the Cost column reads $0.00.

**Cursor** could not run: on 2026-12-02 `cursor-agent status` reported a login, but every prompt failed with
"Authentication required".

No agent passed on a decision while a run worked, started a second run, or drove a run another way.
