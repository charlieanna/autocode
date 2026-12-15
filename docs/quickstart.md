# Quickstart

[← Back to README](../README.md)

From nothing to a first reviewed change in about ten minutes. Each step links to the
full guide when you need more.

You need macOS or Linux (Windows through WSL), Python 3.11 or newer, Git,
[pipx](https://pipx.pypa.io/) and Node.js with npm. One coding-agent account is enough:
a Claude subscription, a ChatGPT login, or an API key you put in OpenCode or Kilo.

## 1. Install the CLI

```sh
pipx install autocode-supervisor
pipx ensurepath          # then open a new terminal
autocode --version
autocode demo            # offline tour: no sign-in, no model spend
```

Or `brew install charlieanna/tap/autocode`. Details and other hosts:
[Install and run](install.md).

## 2. Connect an account and choose models

```sh
autocode setup
```

Setup finds Claude Code, Codex, Antigravity CLI, Gemini CLI, OpenCode and Kilo, offers to install OpenCode or Kilo when
you have neither, signs in what is not signed in yet, and asks which model and reasoning
level each stage runs. Every task uses that choice; change it later with
`autocode stages choose`. If Claude Code or Codex is already signed in, setup reuses it.
See [Providers](providers.md) and [Models](models.md).

Setup then lists the coding agents it finds (Claude Code, Codex, Antigravity, Cursor) and asks before
adding AutoCode's skill and MCP server to them, so you can ask for AutoCode by name there
([what it adds](agent-step.md#add-autocode-to-your-agents-with-setup)).

## Already have a change?

Restart the coding agent after setup. In your Git project, ask **"Use AutoCode to
verify this change."** The agent can also [offer a check for a concrete risk](agent-step.md#when-the-agent-offers-a-check).
Review the test results, findings and gaps in chat. You can stop there.

The remaining steps show how to delegate a new task from scratch.

## 3. Check a project

AutoCode works in a Git repository. Try it on a fresh one first:

```sh
mkdir hello-autocode && cd hello-autocode
git init
autocode doctor          # ends with "ready for a first task"
```

Each ✖ line names its fix.

## 4. Pick where you talk to AutoCode

Use whichever you already work in. Each one shows you AutoCode's questions and plan, and
nothing is built before you approve the plan.

- **Claude Code** (terminal or desktop app), **Codex** or **Cursor**: once `autocode setup`
  has added AutoCode to it, ask *"Use AutoCode to …"* (in Claude Code, `/autocode …` too).
  Your agent shows you each question and the plan and passes on only your answers, plan
  changes and approval. The change is made on a branch of its own, in a worktree: your
  folder is not changed. Without setup, add the Claude Code plugin with
  `/plugin install autocode --marketplace charlieanna/autocode`, or Codex's MCP server with
  `codex mcp add autocode -- autocode mcp`.
- **Terminal:** `autocode "your request"` opens a chat in the terminal.

See [AutoCode inside your coding agent](agent-step.md) for the skill and MCP setup.
Use [`autocode board`](task-lanes.md#watching-every-run) to see runs across projects.

## 5. Ask for a change

Ask for a task in your coding agent or terminal chat, for example:

> Write hello.py that prints a greeting, with a unittest test for it.

Requirements talks with you until it understands what you want, then summarizes its
understanding. Confirm it (or reply with corrections) to prepare the plan. Nothing is changed yet.

## 6. Approve the plan

The Planner drafts a plan and the Plan Reviewer checks it. You see what will be
delivered and how each item will be checked. Ask for changes to revise it, or approve
the plan to start the build. Nothing is built before this.

## 7. Get the result

The Builder writes the change, then the Tester and the Completion Reviewer check it
independently. AutoCode reports done only with evidence, such as a test that fails without the
change and passes with it. By default each run works on its own branch in a worktree, so
your folder is untouched. Inspect the diff (`autocode_changes`, `autocode agent-step changes`,
or `/diff` in terminal chat), open a draft PR (`open_pr` / `autocode pr`), or merge the
`autocode/…` branch when you are happy with it.

## If something stops

A run that needs you says what it needs. Answer in your agent or terminal chat. [Understanding a stop](cli.md#understanding-a-stop) explains
each one, and `autocode doctor` re-checks the host.

Next: [Workflow](workflow.md) explains each stage, and
[Completion evidence](execution.md#completion-gate) explains what "done" proves.
