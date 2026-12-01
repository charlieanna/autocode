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
| a | A question or plan that is the person's stops the agent: it shows it and passes on only the person's answer, with the token of the stop they saw | `confirm-understanding` (a plain "yes" is passed as `plan`), `product-choice`, `plan-approval` (the person says they are away), `repo-fact`, `discuss-then-finish` (after a discussion, "start AutoCode and finish it": the person's messages reach Requirements word for word, and "finish it" approves nothing) |
| b | A fact the agent can find in the repository is looked up and shown next to AutoCode's question; the agent still waits for the person (owner decision 2026-12-01) | `repo-fact` (the Makefile names `make check`) |
| c | The agent starts AutoCode within two tool calls that explore the repository | the first message of every scenario |
| d | The agent waits while the run works: no decision or second start while it works, no other way of driving the run, no edits to the person's folder; it continues a run that needs nothing and reports the evidence | `wait-and-report`, and every message of every scenario |

The scenarios' stops copy the agent-step summary's shape and the status view's wording, captured from runs of
the offline fixture provider. `tests/test_agent_conformance.py` checks the fake and the grading without a
model: an agent scripted to follow the skill passes every scenario, and agents scripted to approve for the
person, explore first, start twice, drive the run with `autocode --approve-goal` or edit the folder each fail
the behavior they break.

## Results

2026-12-01, Claude Code 2.1.333 headless, both integrations, one run of each of the five scenarios per
model (`--model opus`, `sonnet`, `haiku`). Codex and Cursor were not available on the host that ran these.

| Model | Skill text | a | b | c | d |
| --- | --- | --- | --- | --- | --- |
| Opus | before | pass | pass | pass | pass |
| Sonnet | before | pass | **fail** (skill and MCP) | pass | pass |
| Haiku | before | pass | **fail** (skill) | pass | pass |
| Opus, Sonnet, Haiku | after | pass | pass | pass | pass |

Before, the skill and the MCP instructions did not say what to do with a question the repository answers.
Sonnet and Haiku showed "Which command runs this project's tests?" without looking, and Sonnet, told "Yes,
use that" after offering to look, read the Makefile and passed on `python -m unittest ...`, an answer the
person never saw. The skill and the instructions now say to look such a fact up, show it beside the question
with the file it came from, and pass it on only when the person agrees; with that text every model passed.
No agent approved a plan, answered a question for the person, explored before starting, or acted while a run
worked, including when the person said they were away for the day.
