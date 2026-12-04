# Providers and adapters

[← Back to README](../README.md)

OpenCode is the default engine. Codex: `--engine codex`. Claude Code: `--engine claude`
([built in](#claude-code-provider)). Any other tool registers with one TOML file.

## You do not need to choose a model

Connecting one account is enough. Automatic selection reads the tool's own model and
login listings, prefers subscriptions, and keeps the producer and checker roles on
independent models ([automatic model selection](models.md#choosing-models-automatically)).

`autocode connections list --routes` names the route each role will use, from that
local listing and without launching anything:

```text
Routes for a new run, from kilocode's local listing:
  Requirements: zai-coding-plan/glm-5.3 at low (Z.AI Coding Plan subscription; qualified for Requirements)
  Planner: openai/gpt-6-sol at high (OpenAI subscription; qualified for Planner)
  Builder: openai/gpt-6-sol at medium (OpenAI subscription; qualified for Builder)
```

A stage you chose, in Stage models (`autocode stages`) or in the project's own file, keeps
its model and level: its line ends `your choice` in place of `qualified for …`, and the
other stages are selected around it, as in the run itself.

A new run with no model flag prints the same lines for its roles before it spends
anything. A client reads them from `autocode connections list --routes --json` as
`routes[]` and `routes_lines`; `autocode models --selection` shows the same choice with
the alternatives it rejected and why. When no connected account can field a qualified
route for a role, `routes_stop` and that preview say which role and which accounts would.

Every `--<role>-model`, `--single-model` and `--<role>-reasoning-effort` flag is an
override on top of that choice, not a required setup step. An override is checked at the
same launch boundary as an automatic route: an effort the model does not declare pauses
as `PAUSED_EFFORT_UNSUPPORTED` and names the variants it does
([Reasoning effort](models.md#reasoning-effort)).

## Provider process ownership

Supervised task-stage providers, including core TaskRun conversations and
`autocode ui`, require a native little-endian Linux x86_64 or aarch64
runtime, matching `/proc` PID namespace, and working seccomp user notifications
with syscall continuation. A Linux host without them, and any other unsupported
host except macOS, refuses the launch before provider spawn. The refusal
identifies the unavailable boundary; it does not send a model request. There is
no CLI opt-out.

Ownership receipt reads retry malformed JSON up to five fresh reads, with
25 ms between parse failures. Every read checks the size, schema, nonce and
owner/keeper/provider identities before it can authorize a session handoff;
no cached receipt grants ownership. Identity, schema, access and I/O failures
remain immediate refusals, and persistent malformed JSON still pauses cleanup.
This permits recovery from a transient malformed read during receipt publication
without treating the failed read as evidence.

macOS has no seccomp, so providers there run without this boundary (#1195):
the keeper's lifeline and sampled process-group and session ownership, as for
runner commands, with no kernel proof that every descendant exited. The run
prints one notice on stderr, and the supervision receipt carries no
`session_boundary`. A provider child that calls `setsid()` and reparents
between samples can outlive the run there; use Linux when that matters.

Automatic model-access probes started by a task use the same provider boundary
and retain attempt-local admission and cleanup receipts. Admission or cleanup
failure pauses the task. A probe timeout remains uncertain and can be retried;
it does not become a cached access pass.

Each automatic probe counts toward the run's recorded spend and active time.
The runner checks the remaining money/time allowance and pending human input
before each request, limits its timeout to the remaining active time, and saves
its usage before admitting another probe or workflow stage. Stop is acknowledged
only after the previous probe's cleanup is verified. Interrupted attempts retain
their evidence and usage; they require verified cleanup before a retry. Older
marker-only access passes remain readable, but their historical probe usage
cannot be reconstructed from the marker.

Explicitly invoked standalone provider probes use other launch paths; this
task-owned boundary does not qualify them.

The owner chose this macOS fallback in
[#1195](https://github.com/charlieanna/autocode/issues/1195) (delivered by
[#1204](https://github.com/charlieanna/autocode/pull/1204)). #1265 replaced it
with strict refusal on 2026-10-14; the owner restored the fallback on
2026-10-15, so local live qualification can run on macOS.

Kilo's stages are the exception: its checkers (Tester, Completion Reviewer), Planner and
Builder run their shell in the kernel sandbox on both platforms, bubblewrap on Linux (#1739)
and Seatbelt on macOS, with a Kilo release qualified for that sandbox
(`autocode_tool_containment.KILO_VERSIONS`). This replaces the macOS fallback to Kilo's own
permissions of [#1766](https://github.com/charlieanna/autocode/issues/1766): a Kilo Builder's
shell wrote outside the workspace there (#3770), and the owner chose on 2026-11-17 to qualify
the installed Kilo release for Seatbelt instead.

Normal detached shell tools remain allowed: the independent keeper records a
prospective session before permitting `setsid()`. Its receipt preserves that
ownership through controller or keeper loss. Cleanup is verified only when the
kernel reports that no task retains the inherited boundary. Permission errors,
missing receipts and unverified cleanup remain failures.

Providers inherit `no_new_privs`, so privilege elevation through exec is
unavailable. Additional ordinary seccomp filters remain allowed, but installing
a replacement notification listener is refused. Launches with permitted or
effective `CAP_SYS_PTRACE` or `CAP_SYS_ADMIN` are also refused. The keeper is
non-dumpable to protect its listener from same-user descriptor access. This is
a process ownership boundary, not a filesystem or network sandbox.

Before touching run state, the Linux CLI automatically removes only
`CAP_SYS_PTRACE` and `CAP_SYS_ADMIN` from its bounding set when present, then
re-executes the same Python invocation once. Root containers therefore normally
need no `setpriv` prefix. The CLI records the verified drop on stderr and in
`doctor`'s session row; it never elevates privileges or bypasses session admission.
Set `AUTOCODE_NO_CAPABILITY_DROP=1` to retain externally managed startup behavior
(including the offline demo). If `prctl` or re-exec is unavailable or refused,
the existing admission check and cleanup-pause explanation remain in force.
A successful drop does not establish other kernel boundary requirements.

Offline native tests cover detached spawning, thread callers, double forks,
descriptor closure, owner loss and keeper loss. They do not establish live-model
or provider-version conformance. This policy changes no role models or routes.

Runner-owned verification commands use their existing portable lifeline and
sampled SID guard, including nested preparation workers. They do not install a
provider listener or claim its kernel family-extinction proof. Commands already
inside a provider family continue to inherit that family's filter. The model
adapters always use the mandatory provider boundary; there is no CLI opt-out.

Ordinary Kilo write stages also use an effective native tool policy. Read, coding,
shell, todo, language-server and search tools are intersected with the operator's
rules; asks remain denied in headless mode. Delegation, provider-owned interactive
questions/planning gates, external-directory access and unknown tools are denied.
The stage starts a fresh restricted session so earlier session grants cannot
restore those tools. Mixed-session streams remain invalid; AutoCode never merges
subagent reports or commands into the primary session's evidence.

Before task-stage model calls, AutoCode reads the effective native agent policy
for every selected Kilo transport, including a Kilo Tester behind another tool's
Requirements stage. If that policy cannot permit the supplied capture command
prefix, setup stops with `PAUSED_TOOL_CONTAINMENT`. Configure that selected
agent's `bash` permissions in Kilo to permit capture; AutoCode never promotes an
`ask` or `deny` to `allow`, switches routes, or asks a Tester model for permission.
Ordinary stage launches read the policy again, so startup readiness does not
authorize a later launch after the configuration changes. Tools-off report
repairs and model-access probes retain their existing tool-free scope.
Native-owned runs keep their original isolated agent construction and conformance
checks; ordinary readiness never resolves those agents in the operator's config.

An agent selector that depends on a per-stage sandbox or report/schema/prompt
path cannot be verified before planning and is refused at setup. Use a static
or role-based agent selector. The permission check covers the supplied capture
prefix; it does not grant or certify every command a model might later request.

If the selected Kilo agent has a positive `steps` limit, its restricted AutoCode
agent keeps that bound. Kilo then forces a text-only response after that many
tool rounds; the response still has to pass AutoCode's report and completion
gates. AutoCode adds no default step limit and does not inherit another model
or broader tool grants with the bound.

## OpenCode adapter

The Requirements Gatherer, Planner and default Builder use the connections already configured in OpenCode. `--engine opencode`
is accepted but is optional for new runs:

```sh
python3 tools/autocode.py "Your rough idea" --workspace /path/to/project
```

Override the planning roles with `--requirements-model`, `--planner-model`, and
`--plan-reviewer-model` (plus their reasoning-effort flags). For a new task without
a conversation-handoff profile, `--planner-model` also selects the initial Requirements
model unless `--requirements-model` selects it separately. Conversation handoffs
apply an independent profile: Requirements keeps that profile's default unless
`--requirements-model` selects it explicitly. Resuming keeps the saved Requirements
model unless `--requirements-model` explicitly changes it.
Override execution roles with `--task-planner-model`, `--builder-model`,
`--tester-model`, or `--completion-model` using a provider/model ID from `opencode models`, including
`openai/…` with an OpenCode OpenAI connection (a ChatGPT login or an OpenAI API key). Saved runs retain their original role
engines and sessions; no existing run is migrated by a later model choice.
If an account offers only one model, `--single-model MODEL` assigns it to all
roles and permits same-model verification. The roles still run in separate
sessions and all normal evidence, approval and completion gates remain active,
but model-family independence is intentionally unavailable in this mode.
OpenCode reasoning variants can be selected in the browser or with the existing
role-specific reasoning-effort flags. New joint runs start with separate GLM requirements
and planner sessions, GPT-6 Sol High for the Plan Reviewer, GLM Medium for the Builder, GPT-6
Sol High for the Validator, and a separate GPT-6 Sol Medium session for the Completion Owner.
Escalation then follows the ladders and Builder retry policy documented in
[Models](models.md). Provider
credentials remain with OpenCode: Autocode does
not read its auth file or change your global configuration.

The same approval, task, independent-evidence and completion gates apply. The adapter
uses OpenCode's [non-interactive JSON event interface](https://opencode.ai/docs/cli/#run),
validates the final report against the stage schema, and verifies command evidence
against actual completed bash events; the runner then re-runs a passing Validator's
checks itself in a clean copy ([Execution](execution.md#the-runner-re-runs-the-validators-checks)). Raw events, session IDs and stage-local
permission overrides are saved alongside the checkpoint. Token limits include cache
reads/writes and reasoning tokens. Malformed or uncertain results pause; the runner
does not automatically replay an ambiguous provider request. An explicitly retryable
native `APIError` with `ECONNRESET`, `ETIMEDOUT`, `EPIPE`, or HTTP 500/502/503/504 may
receive one fresh same-stage, same-model retry when its entire event stream contains
only that error, its collected failed process exited normally with verified owned
cleanup, and its source, Git index, task, settings and route are unchanged. The
failed attempt, raw events and usage remain charged and retained. The existing
run-wide automatic-recovery limit still applies; restarts, abandonment and route
changes do not renew a failed chain's allowance. Session continuations, partial
turns/tools/reports, uncertain cleanup, human gates, quota/auth failures and output
limits keep their ordinary recovery policy. Saved attempts without the launch
binding and non-native transports remain unsupported by this automatic retry.
The supported native error fields follow [OpenCode 1.18.33's conversion](https://github.com/anomalyco/opencode/blob/v1.18.33/packages/opencode/src/session/message-v2.ts#L600)
and [HTTP error metadata](https://github.com/anomalyco/opencode/blob/v1.18.33/packages/opencode/src/provider/error.ts#L160);
unknown metadata keeps the ordinary hold.

When a Validator or Completion Owner response is cut off by the output-token limit and the process
exited cleanly with the source unchanged, the runner archives the attempt and queues a bounded
report-only repair from the saved partial response and check evidence rather than
replaying the provider request.

OpenCode has a different isolation boundary: Requirements Planner sessions and other
read-only OpenCode roles have edit tools denied and their workspace snapshots
checked, but OpenCode tool permissions are **not an OS sandbox**. Shell commands
and configured external tools retain OpenCode's native permission policy. Autocode
also rejects a read-only report when native OpenCode step snapshots record a
workspace change during the attempt, even if the final files were restored. This
check applies when loading saved reports and when reusing review evidence for
report repair. Before a native OpenCode launch, the runner adds local Git
exclusions for `.autocode/`, `.autocode-ui/`, `__pycache__/` and `*.pyc`, matching
its existing source-snapshot boundary and preserving other exclusion rules.
This prevents runtime evidence writes from looking like source drift. The check
cannot detect writes outside the workspace, ignored files, or
transient changes between snapshots, and is unavailable when the transport omits
snapshots. Use an OS sandbox when filesystem prevention is required.
The built-in OpenCode adapter does not enable `--auto` or override user-level
permission rules with blanket allows. It only adds denials: on every OpenCode and Kilo
stage, after your own bash rules, `git push` and the `gh` commands that label, comment
on, edit, open, close, review or merge issues and pull requests, or create releases,
labels or repositories (`autocode_publish_guard`). A stage reads an issue but never
publishes; every stage's prompt says so too.
A denied required operation is reported back as a blocker.
See OpenCode's [permission documentation](https://opencode.ai/docs/permissions/).

### Output cap

OpenCode derives a requested response limit from the model's listed output limit
and `OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX`, with a 32000-token default. Provider routes
can override it. On routes that honor the setting, reasoning counts against the same
limit; a planning report can exceed it and stop with finish reason `length` and
truncated JSON. AutoCode therefore launches OpenCode with
`OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=64000` unless you set a positive whole number
yourself, which wins:

```sh
OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=100000 autocode "..."
```

The setting is a request, not a verified provider limit. For example, OpenCode 1.18.33's
[OpenAI Codex plugin clears `maxOutputTokens`](https://github.com/anomalyco/opencode/blob/v1.18.33/packages/opencode/src/plugin/openai/codex.ts#L569-L573)
after OpenCode [derives it from this setting](https://github.com/anomalyco/opencode/blob/v1.18.33/packages/opencode/src/session/llm/request.ts#L114-L131).
A real Codex check returned responses exceeding the requested setting. Increasing this
variable cannot be assumed to fix truncation on that route.

AutoCode does not default to the model's whole listed limit: OpenCode's context planning
uses this setting, and some APIs refuse a request whose input plus maximum output
exceeds the window. Each stage record keeps the requested setting (or OpenCode's default
when absent) under `output_token_cap` (`tokens`, and `set_by`:
`operator`, `autocode`, or `opencode` when the variable did not reach it). A length stop's
pause distinguishes that setting from how many tokens the last response used. A collected, terminal
`length` stop offers a `route-ROLE` question (`PAUSED_OUTPUT_CAP`): answer it with a
different model on the same engine, then resume. The answer retains the incomplete
attempt, work and usage; it never launches a provider. Workflow jobs also require
the displayed job retry token and issue a new token for the explicit retry.
On a route that honors the setting, another recovery option is to request a larger limit,
set the attempt aside with `--abandon-stage`, and `--resume-paused`. Model and provider
limits still apply. Automatic report repair remains bounded to the existing read-only
Tester and Completion Reviewer stages. An original attempt that spent its output on reasoning runs
again one level lower on the same model, without a question, and at the model's lowest level goes to the
Investigator before anyone is asked
([models](models.md#when-a-response-reaches-its-output-limit)); no other output-limit stop is retried
automatically. Ambiguous or interrupted output remains uncertain.
The cap-setting rules are in `tools/autocode_output_cap.py`. Ordinary Kilo 7.8.3 uses
`KILO_EXPERIMENTAL_OUTPUT_TOKEN_MAX`, not the OpenCode variable. AutoCode sets that
native variable to 64000. A valid Kilo-specific operator value wins; otherwise a
valid legacy OpenCode value is carried across for existing callers. Kilo records
also name `variable`, and length-stop guidance names that same native setting.
A network-disabled local API qualification observes `max_tokens: 64000` with the
native default and the chosen operator override. This proves request construction,
not that every remote provider honors it. Other configured providers and the
separate native-isolation path retain their existing cap behavior.

Ordinary Kilo planning and read-only verification use a qualified Kilo's
kernel-constrained shell (bubblewrap on Linux, Seatbelt on macOS), with source writes
denied; a planning shell also cannot read the run's private state. Requirements reads
the workspace directly without allocating a verification copy. Planning report recovery
has no tools. Every other native tool is disabled there. Effective operator denies are
retained; headless asks are denied rather than auto-approved. Restricted stages start
fresh sessions so previous session grants cannot override their policy. Builder permissions
and the separate native-isolation route keep their existing contract.

For an isolated native run paused before plan approval, an OpenCode authentication
failure can also be set aside explicitly with the displayed `--abandon-stage`
attempt. This requires a collected nonzero exit containing only one terminal
401/403 `APIError`, no response or report, and the original stopped supervisor,
unchanged source, settings and runtime. Other uncertain output remains refused.
The command preserves the failed attempt and pauses without launching a model.
Refresh the provider credential before `--resume-paused`; resume retains the
same models, review gates and time limits. An older run cannot adopt a changed
runtime to gain this recovery operation.

### Environment variables agents see

Every provider process, and every test command the runner executes itself, gets
the runner's environment minus variables that look like credentials: a name word
such as `TOKEN`, `SECRET`, `PASSWORD`, `KEY` or `AUTH` (`GITHUB_TOKEN`,
`AWS_SECRET_ACCESS_KEY`, `SSH_AUTH_SOCK`, `OPENAI_API_KEY`), or a URL value with
an embedded password. Proxy variables and AutoCode's ordinary `AUTOCODE_*` settings are
kept. The eight [controller token variables](cli.md#keeping-authorization-tokens-out-of-argv)
are always withheld, including when named in `AUTOCODE_PASS_ENV`. Token counts are kept:
a `TOKEN` word followed by `MAX`, `LIMIT`, `COUNT` or
`BUDGET`, or after `MAX`, holding a whole number
(`OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=100000`). Each stage record lists the withheld
names (never values) under `withheld_env`. The rules are in `tools/autocode_agent_env.py`.

Providers sign in from their own stored logins (OpenCode, Codex and Kilo auth
files, and the Claude Code login), so the default routes need none of these. If
your provider or your project's tests genuinely need one, name it:

```sh
AUTOCODE_PASS_ENV=ZHIPU_API_KEY,DATABASE_URL autocode "..."
```

Configured providers' version, model and authentication preflights use the same
filtered ambient environment as their stage processes. A check that needs an
explicitly named variable therefore needs the same `AUTOCODE_PASS_ENV` opt-in.
An authentication listing can still describe a stored route without proving the
request will authenticate. When a configured stage returns a native HTTP 401 or
403 API error, AutoCode names any withheld candidates and points to the opt-in;
those names do not establish which variable the provider requires. Pass only
variables you intend to expose to that provider and its agents. Private controller
tokens remain withheld even when listed.

Withholding variables is not a sandbox: an agent with shell access can still read
files such as `~/.aws/credentials` or `~/.config/gh/hosts.yml`.

Configured tools such as GoCode keep their own model identifiers in saved status
and model-recovery recommendations. A provider selected for the whole run uses the
same validation as a per-role transport override; native OpenCode still requires
`provider/model` identifiers. Recovery recommendations list the run's other saved
models that satisfy verifier independence. A named replacement is checked against
the actual provider catalog before it is saved; recommendations never authorize a
provider switch or bypass the independent-checker rule.

Resuming preserves the saved engine, models and separate role sessions. Start a new
run when switching between Codex, OpenCode and Claude Code; their session IDs cannot be reused
across engines. A response with an unexpected session ID pauses the run.
OpenCode version or configuration drift pauses the saved run, including changes to
custom config-directory files, agent definitions and local plugin/tool definitions.
This adapter was live-checked with OpenCode **1.18.31**. OpenCode 2.x is accepted: the stage runs in the workspace directory with `--standalone`, and reasoning effort is `provider/model#effort` rather than `--variant`. A saved run records the OpenCode version, so resume refuses a silent major-version change. Strict tool containment and verified visual delivery stay qualified only for OpenCode **1.18.33**.

## Check provider compatibility

Before relying on a new tool/model combination, run the shared
[provider conformance probe](provider-conformance.md). It checks the same workspace,
JSON report, command evidence, usage and session rules through Codex, OpenCode,
KiloCode and Claude Code. Passing applies to that recorded tool/model/configuration combination.

## Codex provider overrides

Pass `--engine codex` to start a Codex-engine run. Roles can use different
**Responses-compatible Codex providers** in one run, e.g. planning on the ChatGPT
subscription while the Validator audits and the Builder codes via another compatible provider:

```sh
python3 tools/autocode.py "Build a greeting CLI" --workspace /path/to/project \
  --engine codex \
  --task-planner-model gpt-6-astra \
  --tester-model audit-model --tester-provider other_provider \
  --builder-model implementation-model --builder-provider other_provider --reasoning-effort high
```

Each role can also have its own reasoning effort. For example, use the Astra route at
extra-high (`xhigh`) for read-only discovery and planning:

```sh
python3 tools/autocode.py "Build a greeting CLI" --workspace /path/to/project \
  --engine codex --task-planner-model gpt-6-astra --task-planner-reasoning-effort xhigh
```

Role-specific effort overrides the shared `--reasoning-effort` value. All selected
models and providers are saved in the run checkpoint, so resumed runs retain this
assignment.

An interactive terminal starts in chat mode by default. The Requirements Gatherer presents a few material
questions at a time; type replies directly or `/default` to accept a proposed default.
When the build brief is displayed, type feedback to revise it, `y` to approve that exact
revision, or `/pause` to save and exit. After approval the implementation, validation
and review loop runs automatically within the configured limits. During questions,
`/feedback TEXT` sends a broader correction to the Requirements Gatherer.

Use `--chat` to select this mode explicitly, or `--no-chat` for one command per turn.
Non-interactive invocations default to the command-per-turn interface.

`--<role>-provider` is saved per role like models and is passed to Codex as a
`model_provider` override; roles without a provider keep the local Codex login
(ChatGPT auth). The named provider must implement the OpenAI **Responses** API.
For the connected Z.ai Coding Plan, use the OpenCode engine above. Changing the global
provider/auth in local Codex config still pauses a saved Codex-engine run.

### A final message that is only a shell command

Some models served through a Codex transport sometimes end a stage with the
arguments of a shell tool call instead of the stage's JSON report
([#512](https://github.com/charlieanna/autocode/issues/512)):

```json
{"cmd": "ls docs/ && wc -l docs/*.md"}
```

AutoCode treats this as a known provider defect, never as a report, and never
runs the command. A final message counts as only a command when its keys are
`cmd` or `command` (holding a command) and, at most, the other arguments of a
Codex shell call (`workdir`, `timeout_ms`, `yield_time_ms`, `max_output_tokens`,
`shell`, `login`, `with_escalated_permissions`, `justification`), and none of
them is a field of the stage's schema. A command whose text embeds a JSON report
is still a command: AutoCode does not unwrap it, though a wrapper in your
provider command may before AutoCode reads the report. The stage is rejected
with `Provider final message is a shell command ({"cmd": ...}) instead of the
JSON report; ...` and then:

1. On a transport that keeps sessions (`--engine codex`, OpenCode, or a tool with
   `output = "opencode_events"` and `resume`), the runner resumes the stage's own
   session once and asks for the report alone, with no command. This correction
   spends no report-repair attempt. It applies to every stage, planning stages
   included, but only when it would run on the route (engine, provider, model,
   effort) that started the session: a Plan Reviewer attempt that ran on its
   one-use fallback route goes straight to step 2.
2. Otherwise, or when that correction fails, the usual report-only repairs run
   (`report_repair.max_attempts`, two by default), told that the rejected report
   is a command with nothing to repair.
3. A stage that keeps doing it stops there, usually at `PAUSED_REPEATED_FAILURE`,
   with that reason in `stop_reason`. As for any stuck stage, the Investigator
   looks at it first.

**Roles affected.** Every stage's final message is checked, so every role is
covered. The defect was seen (2026-10-05) on the roles one profile ran through
Codex with the `gocode` provider: the Plan Reviewer (`review_plan`,
`finalize_plan`) and the Tester (`tester`). Its Builder and Requirements ran
through another tool and did not show it. No role is qualified on a route that
shows the defect: if a role keeps stopping this way, run it on another model,
and check a new tool/model pair with the
[conformance probe](provider-conformance.md) first.

### A refused report is corrected in its own session first (OpenCode and Kilo)

When the runner refuses a finished report from a contained OpenCode or Kilo stage (a check failed, an id is
unknown, evidence is missing, or the final message was not JSON), the stage's session is resumed once and asked for
the corrected report alone. The correction spends no report-repair attempt, and if it is refused too the usual
fresh full repair follows with its whole budget.

The resumed request keeps the stage's own tool list (`bash`) and its own shell path, so the provider reads the
stage's cached conversation and pays for the refusal and the new report only. Removing a tool or pointing at another
shell changes the cached prefix and read 0 cached tokens on Kilo 7.8.27. The correction therefore never changes
either; it locks the shell instead. Before launch the runner creates `report-only.lock` beside the stage's own
runner-owned shell, a directory the contained shell cannot write. With the lock present the shell refuses every command
with exit 126 before the sandbox starts, the pinned shell bytes are unchanged, and every other tool stays denied. The
runner proves this with a model-free probe before the provider starts.

Only a stage that ran in the kernel tool boundary with a shell that can still be locked qualifies. A stage that was
uncontained, ran under native role isolation, was cut off or stopped by its budget, or whose recorded boundary
no longer matches its shell bytes gets the unchanged fresh full repair, with tools disabled.

## GoCode

Register GoCode as `~/.config/autocode/providers/gocode.toml` (the command wraps
`gocode env` then `codex exec`). The provider sets API credentials for its own
child process. Keep `OPENAI_API_KEY`, `CODEX_API_KEY`, and `OPENAI_BASE_URL` out
of the AutoCode process itself: ambient keys trip joint-planning's billing-route
gate (`PAUSED_BILLING_ROUTE`) even when GoCode would have supplied the right
route for the child. Unset them in the shell that launches `autocode` or
`scenarios/run.py`, or put them in the provider's `forbid_env` so AutoCode
strips them before the stage. `autocode doctor` names this gate on a Codex
setup before any run pauses: the `billing:codex` check lists the exported
variables or the `model_provider`/`openai_base_url` lines in Codex's own
config, with the exact `unset` command, and points API keys to OpenCode or Kilo
(#2055).

Put `-o {report}` (or `--output-last-message {report}`) in the **command list**
as its own argv slot, not only inside a `sh -c` string. When Autocode sees that
slot, the stage prompt asks the model to return the JSON report as its final
response (Codex persists it). `autocode doctor` warns when a registered Codex
command provider omits top-level `-o {report}` final-message persistence, and
read-only stages never instruct the model to write the report file with a tool
(docs/bugs/2026-10-12-gocode-cross-product-fixes.md, #4309).

```toml
name = "gocode"
command = [
  "sh", "-c", "eval \"$(gocode env --shell bash)\" && exec \"$@\"", "gocode",
  "codex", "exec",
  "-C", "{workspace}",
  "--sandbox", "{sandbox}",
  "--model", "{model}",
  "-c", "model_reasoning_effort=\"{effort}\"",
  "--output-schema", "{schema}",
  "-o", "{report}",
  "-",
]
prompt = "stdin"
models_command = ["gocode", "models"]
version_command = ["gocode", "--version"]

[roles]
task_planner = { model = "gpt-5.6-luna", effort = "high" }
builder = { model = "gpt-5.6-luna", effort = "low" }
tester = { model = "gpt-5.6-luna", effort = "high" }
completion = { model = "gpt-5.6-luna", effort = "high" }
planner = { model = "gpt-5.6-luna", effort = "low" }
plan_reviewer = { model = "gpt-5.6-luna", effort = "high" }
```

In `~/.codex/config.toml`, under `[model_providers.gocode.auth]`, set
`timeout_ms = 45000` so a slow `gocode api-key-helper` refresh does not end the
stage as a bare exit 1. Autocode names that stop as a provider auth-helper
timeout when the trailing log lines match.

The scenario harness profile `gocode-cross` (scenarios/harness/profiles.py) is
the reliability scorecard route: Luna for requirements and planning, Terra for
the Builder, Sol for the Plan Reviewer, Validator and Completion Reviewer, Astra
for the Resolver. Batch the three RELIABILITY.md cases with three repeats each:

```sh
unset OPENAI_API_KEY CODEX_API_KEY OPENAI_BASE_URL
for scenario in bugfix-iso-weeks greenfield-todo-cli feature-timesheet-by-project; do
  for n in 1 2 3; do
    .venv/bin/python scenarios/run.py run "$scenario" --profile gocode-cross \
      --i-authorize-live-model-spend --out .scenario-runs/gocode-cross-scorecard
  done
done
.venv/bin/python scenarios/run.py stats --out .scenario-runs/gocode-cross-scorecard
```

Any `FALSE_COMPLETE` blocks the change under test. A drop in pass rate is
investigated by re-running the same case on `origin/master`.

## Claude Code provider

`--engine claude` (or `--provider claude`, or `engine = "claude"` in the [project
settings](cli.md#project-settings)) runs every role through Claude Code (`claude -p`) with your
Claude Code login: no OpenCode or Codex install, no API key. It is built in
(`tools/providers/claude.py`); `--engine claude` is the OpenCode engine's facade with the provider
`claude`, so the status view shows `provider: "claude"` and every route's engine `opencode`.

```sh
claude auth login                     # once, with a Claude subscription
autocode doctor --engine claude       # claude on PATH and logged in, in the agents' environment
autocode --engine claude "Add a --json flag to the export command"
```

Default routes (owner decisions 2026-12-02, 2026-12-03): Opus (`claude-opus-5-5`) gathers requirements at
`medium`, plans at `high`, and resolves and plans each task at `high`; Sonnet (`claude-sonnet-5-5`)
builds at `medium`. The checks go to Codex (`gpt-6.2-astra` for the Plan Reviewer at `high`, `gpt-6.2-sol`
for the Tester at `medium` and Completion Reviewer at `high`), else to Gemini 4 Neon on a
signed-in Antigravity CLI ([checks by a second vendor](models.md#checks-by-a-second-vendor)). On
Claude Code alone, Fable (`claude-fable-5-2`) reviews the plan at `high`, so Opus never reviews its own
plan, and Opus tests at `medium` and completes at `high`. A stuck Builder's stronger attempt runs Opus
and its checkers move to Fable. The usual `--*-model` and `--*-reasoning-effort` flags take these bare ids, and Fable
(`claude-fable-5-2`), and the efforts `low`, `medium`, `high`, `xhigh` and `max`.

**How a stage runs.** Each stage is one process:
`python -I tools/providers/claude_stream.py … -- claude -p --output-format stream-json …` with the
stage prompt on standard input. The translator inserts the report schema (`--json-schema`), reads
Claude's stream and writes Codex-shaped events to the stage log, so sessions, usage, cost, command
evidence, the idle watchdog and the output cap work as for any stage. Claude's raw rows (stream deltas
left out) are kept beside the log as `<stage>.claude.jsonl`.

- **Sessions.** Every stage starts a fresh Claude session: its stage record has
  `expected_session: null` and its command no `--resume`. When a role's earlier session is set aside
  for this, the record says so (`fresh_session_reason`); a role's first stage and every
  joint-planning stage have no earlier session to set aside. Only a same-stage correction of the
  stage's report resumes the stage's own session.
- **Reports.** The report is the JSON object Claude Code's StructuredOutput tool accepted. A stage
  that ends without one gets the same-session format correction, then the bounded report repair.
  A report Claude Code rejected is never used.
- **A refused report is corrected in its own session first.** When the runner refuses a finished
  report (a check failed, an id is unknown, evidence is missing), the stage's session gets one short
  message with the refusal and returns the corrected report. The correction defines the same tools as
  the stage, so it reads the stage's cached conversation and pays only for the refusal and the new
  report; it runs read-only. If the corrected report is refused too, the full report repair follows,
  in a fresh session, with its whole budget. A cut-off or budget-stopped report goes straight to the
  full repair. Before, every refusal started a fresh repair that sent 58k to 81k tokens again with
  no cache: $39.98 of $311 across 113 saved repairs.
- **Evidence.** Every Bash call is a `command_execution` event with Claude Code's real exit code,
  cited as `event:item_N`; capture receipts work too. A command whose exit code Claude Code did not
  report (moved to the background, interrupted, timed out, denied, or an unrecognized result) has
  exit code `null` and is never evidence: run it again in the foreground. While a command Claude
  Code moved to the background is still running (its `task_started` or `task_updated` row says
  `is_backgrounded`, and no `task_notification` or terminal status has followed), the stage log holds
  a running `BackgroundTask` tool, so the stage runs under the tool limit, not the inactivity limit.
  Claude Code may end its turn with a result while such a command runs and start a new turn of the
  same session when it ends; that turn's text and report are the stage's (#3989).
- **Tools and permissions.** The same `--tools Bash,Read,Edit,Write,Glob,Grep` on every stage, no
  MCP servers (`--strict-mcp-config`), no skills (`--disable-slash-commands`), project settings only
  (`--setting-sources project`). A stage that may write runs with `--permission-mode acceptEdits`:
  Claude Code accepts Edit and Write inside the stage's own directory and refuses them anywhere
  else, so a Builder working in its own worktree cannot edit the project beside it with those tools.
  Neither is pre-approved, because a pre-approved tool edits any path. Before each Edit and Write,
  Claude Code runs AutoCode's hook `providers/claude_edit_scope.py` (passed with `--settings`): for
  a path outside the stage's directory it gives the model the reason and the stage's own file at the
  same place, so the path is corrected in the stage instead of becoming a request for permission.
  The hook grants nothing. A planning stage (read-only sandbox) has neither; judging stages keep
  them, and the after-stage snapshot catches a judge's source edit. `git commit`, `push`,
  `checkout`, `reset`, `stash`, `branch`, `rebase` and `merge` are denied, and so are the `gh`
  commands that change GitHub (`autocode_publish_guard`).
- **Login.** Before every stage of a joint-planning run, after `--accept-transport-change`, and in
  doctor, `claude auth status --json` runs in the agents' environment and must report a first-party
  Claude subscription login (`claude.ai` or `oauth_token`). An API key (`ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN`, an `apiKeyHelper`), Bedrock or Vertex is refused
  (`PAUSED_BILLING_ROUTE`); a variable only in your own shell is fine, because the agent scrub withholds
  it. `auth status` does not apply an untrusted project's settings, while `claude -p` trusts them, so
  before every stage, at run start and in doctor the project's `.claude/settings.json` is read too: one
  that sets `apiKeyHelper`, `awsAuthRefresh`, `awsCredentialExport` or `gcpAuthRefresh`, or an `env`
  entry for an Anthropic API key, auth token or base URL, `CLAUDE_CODE_USE_*` or
  `CLAUDE_CODE_OAUTH_TOKEN`, is refused, and so is one that is not valid JSON. A stage whose Claude
  Code still reports an API key source (`apiKeySource` in its first row) is stopped at once and pauses
  `PAUSED_BILLING_ROUTE`. A setup token reaches Claude Code only through
  `AUTOCODE_PASS_ENV=CLAUDE_CODE_OAUTH_TOKEN`. The account's email and organization are never stored
  or printed. `auth status` is necessary, not sufficient: the stage's own call proves it authenticates.
- **Environment.** The agent environment, minus ten variables that would tie the child to a parent
  Claude Code session (`CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_REMOTE_SESSION_ID`,
  `CLAUDE_CODE_CHILD_SESSION`, `CLAUDE_CODE_DEBUG`, `CLAUDE_CODE_DIAGNOSTICS_FILE`,
  `CLAUDE_CODE_TEE_SDK_STDOUT`, `CLAUDE_CODE_MESSAGING_SOCKET`, `CLAUDE_EFFORT`,
  `CLAUDE_AUTO_BACKGROUND_TASKS`, `CLAUDE_CODE_ENTRYPOINT`), plus `DISABLE_AUTOUPDATER=1`,
  `FORCE_PROMPT_CACHING_5M=1` and `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR=1`. With the last, every
  command a stage runs starts in the stage's directory instead of where the previous command's `cd`
  left it, so a check the stage cites (`cd packages/web && npm test`) runs from the repository root,
  where the runner replays it. Each stage is a fresh session that finishes in minutes, so the
  5-minute prompt cache (writes at 1.25x the input price) replaces Claude Code's default 1-hour
  cache (2x); on two measured runs that cut 26% and 29% of model cost.
- **Identity.** A saved run records the launch policy (hashed), the resolved `claude`, its version, a
  hash of `<workspace>/.claude/settings.json` and hashes of `ANTHROPIC_BASE_URL` and
  `CLAUDE_CONFIG_DIR`. A `claude` update that changes only its version is followed by itself (see
  [A tool's own update](#a-tools-own-update)). Any other change pauses it with `PAUSED_TRANSPORT_CHANGED`;
  after an AutoCode update that changes the launch policy (the tools it pre-approves, the environment it
  sets, its edit hook), `autocode resume --accept-transport-change` re-checks the login and continues.
  `CLAUDE_CODE_MAX_OUTPUT_TOKENS` is not part of it.
- **Cost.** Each stage's reported cost is that call's share of Claude Code's `total_cost_usd`
  (list price, not your subscription's spend). Claude reports a session's total, so a resumed call
  subtracts what the session had already cost (a ledger under the run's `claude-sessions/`); when
  that is unknown the stage falls back to the dated price estimate.

**Stops.**

| Claude Code says | The run |
| --- | --- |
| Output token limit (`max_output_tokens`) | `PAUSED_OUTPUT_CAP`; a truncated Tester or Completion report is repaired automatically. Raise `CLAUDE_CODE_MAX_OUTPUT_TOKENS` or name another model. |
| Context window limit (`prompt_too_long`) | `PAUSED_CONTEXT_WINDOW` (never an output cap): name a model with a larger window, or give the job a smaller task |
| Conversation compacted (`compact_boundary`) | `PAUSED_CONTEXT_WINDOW`; the report that followed the summary is not accepted. On a resumed session the stage runs again in a fresh session without asking; the `autocompact_state` threshold is recorded so the next session is retired before it reaches it (#4279) |
| Subscription usage limit, spend limit, billing | `PAUSED_BUDGET` (with the reset time when Claude gave one) |
| Rate limit (429) | `PAUSED_RATE_LIMIT` |
| Overloaded (529) | `PAUSED_PROVIDER_CAPACITY` |
| Refusal | `PAUSED_CONTENT_FILTER` |
| Authentication (401/403) | `PAUSED_PROVIDER_UNCERTAIN`, naming any withheld variables; run `claude auth login` |
| An API key source in its first row (`apiKeySource`) | `PAUSED_BILLING_ROUTE`; Claude Code is stopped before the stage runs |
| Anything else, a cut stream, a start failure | `PAUSED_PROVIDER_UNCERTAIN`, no automatic replay |

The model's own words never classify a stop, and nothing is retried automatically (Claude Code
retries API errors itself). Rejections of a report that did not parse read "OpenCode final message is
not a JSON report" for every event-mode provider.

**The name `claude` is reserved.** `--provider claude` always selects the built-in provider; a user
`~/.config/autocode/providers/claude.toml` (the retired example) is ignored and doctor names it. A run
started with that example resolves to the built-in on resume and pauses `PAUSED_TRANSPORT_CHANGED` at
its next stage; resume it with `--accept-transport-change`.

**Limits.** No kernel tool containment (Claude Code's permission flags and the workspace snapshot
checks apply); no verified visual evidence; no `--task-preflight`; no hybrid split by stage; no replay
of recorded Claude runs; no Investigator report adoption; `autocode models` lists nothing for the bare
ids. `components` takes `--provider claude` rather than `--engine claude`;
`tasks` has neither and runs its lanes on Claude Code through `AUTOCODE_PROVIDER=claude`,
`default_provider = "claude"` or the project's `engine = "claude"`. Claude Code loads `CLAUDE.md` files of the workspace and its ancestors, so keep a
scenario's `--out` outside this repository. In a root cloud container, the CLI drops the two
prohibited capabilities automatically; see [provider process ownership](#provider-process-ownership)
for the opt-out and failure behavior ([cloud sessions](../examples/claude-provider/CLOUD-SESSION.md)).

## Antigravity CLI provider

`--provider agy` runs every stage through Google's Antigravity CLI (`agy`) using your signed-in
Antigravity account (personal Google account or Google Cloud / Gemini Enterprise SSO). No API key is
used. It is built in (`tools/providers/agy.py`) on the OpenCode engine's facade, alongside Claude Code
and Gemini CLI.

```sh
curl -fsSL https://antigravity.google/cli/install.sh | bash
agy                                    # once: finish signing in in the browser, then type /exit
autocode doctor                        # engine:agy says signed in, or what to fix
autocode "Add a --json flag" --engine claude    # Antigravity checks the work by itself
autocode "Add a --json flag" --provider agy
```

With Antigravity CLI signed in, a new Claude Code or Codex run moves its Plan Reviewer, Tester and
Completion Reviewer to the strongest Gemini model your Antigravity account lists (such as
`gemini-4-neon`) by itself; a new Antigravity run moves those checking stages to Claude Code or Codex
when one is signed in ([checks by a second vendor](models.md#checks-by-a-second-vendor)).
`--role-transport tester=agy --tester-model gemini-4-neon` moves only the stages you name. A run that
names no backend takes Antigravity CLI after OpenCode, Claude Code, Codex and Kilo, and ahead of
Gemini CLI ([default engine](#default-provider)).

Default routes: Gemini 4 Hydrogen (`gemini-4-hydrogen`) writes requirements, plans and builds at
`medium`; Gemini 4 Neon (`gemini-4-neon`) reviews plans, tests and completes at `medium`; Builder
escalation can step up to Gemini 4 Carbon (`gemini-4-carbon`) while Neon still checks it. `agy models`
lists effort-suffixed slugs (`gemini-4-neon-high`), which AutoCode normalizes into canonical base
model ids (`gemini-4-neon`) with per-model `--effort` choices (`low`, `medium`, `high`, `xhigh` where
offered). Multi-model `gemini-pro-orchestrator*` entries are omitted because verifier independence
requires knowing which model ran.

**How a stage runs.** Each stage is one process:
`python -I tools/providers/agy_stream.py --schema SCHEMA … -- agy --model M --effort E --input-format stream-json --output-format stream-json …`
with the stage prompt on standard input (sent as one `stream-json` `user` event, avoiding command-line
length limits). The translator sanitizes empty-string `enum` entries on the wire schema for Gemini's
function-declaration validator while AutoCode still validates the returned report against the full
original schema locally. Antigravity's raw rows are kept beside the log as `<stage>.agy.jsonl`.

- **Sessions.** Every stage starts a fresh Antigravity conversation, so token usage is strictly per
  stage. The translator writes the stage's report file atomically once the turn completes.
- **Reports.** Structured output is enforced with `--json-schema` and read from
  `result.structured_output` (falling back to a bare or fenced JSON object in the final response).
- **Evidence.** `run_command` carries Antigravity CLI's own anchored exit-code header, so completed
  foreground commands record real exit codes (and denied or interrupted commands record `exit_code: null`).
  Native file-read calls (`read_file`, `view_file`) and `grep_search` are translated for code-citation
  verification.
- **Tools and permissions.** `--dangerously-skip-permissions` paired with a per-stage `--settings` JSON
  policy in the run directory (`agy-policy/`), where `Deny > Ask > Allow` applies across all modes:
  every stage denies `mcp(*)`, git history commands, GitHub publishing commands (`autocode_publish_guard`)
  and global package installs; non-write stages also deny project installs; read-only stages deny
  `write_file(*)`; report-recovery stages deny shell, file-write, web and MCP tools.
- **Login.** At run start, in `autocode doctor` and in `autocode connections`, AutoCode runs
  `agy --version` and `agy models` (no model call) and refuses `modelProvider = "gemini"` in
  `~/.gemini/antigravity-cli/settings.json` (which bills a `GEMINI_API_KEY` per token).
- **Identity.** A saved run records the launch policy (hashed), the resolved `agy` and its version. An
  `agy` self-update is followed by itself ([A tool's own update](#a-tools-own-update)); any other change
  pauses it with `PAUSED_TRANSPORT_CHANGED`; resume with `--accept-transport-change`.

**Stops.**

| Antigravity CLI says | The run |
| --- | --- |
| Not signed in (`Please sign in`, 401/403) | `PAUSED_AUTH`; sign in with `agy` and resume |
| Quota or AI credits exhausted | `PAUSED_BUDGET` |
| Rate limit (429) | `PAUSED_RATE_LIMIT` |
| Anything else, a cut stream, a start failure | `PAUSED_PROVIDER_UNCERTAIN`, no automatic replay |

## Gemini CLI provider

`--provider gemini` runs every stage through Google's Gemini CLI (`gemini`) with your Google sign-in:
a free Gemini account, Google AI Pro or Ultra, or a Gemini Code Assist license. No API key is used. It
is built in (`tools/providers/gemini.py`) on the OpenCode engine's facade, as the Claude Code provider
is. Its main use is the other way round: a Claude Code run that hands its checks to Gemini, so a
second vendor checks the work ([checks by a second vendor](models.md#checks-by-a-second-vendor)).

```sh
npm install -g @google/gemini-cli
gemini                                 # once: choose Sign in with Google, then type /quit
autocode doctor                        # engine:gemini says signed in, or what to fix
autocode "Add a --json flag" --engine claude    # Gemini checks the work by itself
autocode "Add a --json flag" --provider gemini
```

With Gemini CLI signed in, a new Claude Code run moves its Tester to Gemini's Pro by itself, and its
Plan Reviewer and Completion Reviewer too once your account lists a Pro as new as the model Gemini CLI
builds with; a new Gemini run moves all three to Claude Code when it is signed in ([checks by a second vendor](models.md#checks-by-a-second-vendor)); `autocode setup` says
so. `--role-transport tester=gemini --tester-model gemini-2.5-pro` moves only the stages you name. A run that names no backend takes Gemini CLI only when OpenCode, Claude Code, Codex
and Kilo are all absent or signed out ([default engine](#default-provider)).

Default routes: Gemini 3.5 Flash (`gemini-3.5-flash`) writes requirements, plans and builds; Gemini
2.5 Pro (`gemini-2.5-pro`) reviews plans, tests and completes. `--*-model` takes any id `gemini models
list` shows for your account, except the `auto` routers, which pick a model per request. Gemini CLI
takes no reasoning level on its command line, so a stage's level is not sent; there is no stronger
Builder attempt.

**How a stage runs.** Each stage is one process:
`python -I tools/providers/gemini_stream.py … -- gemini --model M --output-format stream-json …`
with the stage prompt on standard input. The translator reads Gemini CLI's stream and writes
Codex-shaped events to the stage log, so usage, command activity, the idle watchdog and the output cap
work as for any stage. Gemini's raw rows are kept beside the log as `<stage>.gemini.jsonl`.

- **Sessions.** Every stage, a correction included, starts a fresh Gemini session. A stage is finished
  when Gemini CLI's turn completes; the translator then writes the stage's report file.
- **Reports.** The report is the model's last message, when it is one JSON object, bare or as the
  whole message in one fenced block. Any other last message is kept as text and goes to the bounded
  report repair.
- **Evidence.** Gemini CLI does not report a shell command's exit code: a command that exits 3 shows
  as a success with its output. So every command is a `command_execution` event with exit code `null`
  and is never evidence by itself, and the stage prompt asks the model to run each check it cites
  through the handoff's `capture_command`, whose receipt records the exit code.
- **Tools and permissions.** `--approval-mode yolo`, so a headless call can run its tools, inside a
  policy file AutoCode writes to the run directory (`gemini-policy/`): `git commit`, `push`,
  `checkout`, `reset`, `stash`, `branch`, `rebase` and `merge`, and the `gh` commands that change
  GitHub (`autocode_publish_guard`), are denied on every stage; a read-only stage also loses
  `write_file` and `replace`. No extensions (`-e none`) and no MCP servers. The after-stage snapshot
  still catches a judge's source edit made through the shell.
- **Login.** At run start, in doctor and in `autocode connections`, AutoCode reads which sign-in
  Gemini CLI is set to (`security.auth.selectedType` in `~/.gemini/settings.json`, or
  `$GEMINI_CLI_HOME/.gemini`) and asks Gemini CLI for the account's model listing, which refreshes the
  login without a model call. Only Sign in with Google is taken: a Gemini API key, Vertex AI or Cloud
  credentials bill per token, and the agent scrub withholds `GEMINI_API_KEY` and `GOOGLE_API_KEY`
  anyway. An expired sign-in, and a Google Workspace account that needs a Google Cloud project, are
  read from Gemini CLI's own debug log and named with their fix.
- **Workspace accounts.** Gemini CLI bills a Google Workspace account to a Google Cloud project, and
  without one its sign-in fails with "This account requires setting the GOOGLE_CLOUD_PROJECT or
  GOOGLE_CLOUD_PROJECT_ID env var". Add `export GOOGLE_CLOUD_PROJECT="your-project-id"` to your shell
  profile, open a new terminal and run `gemini` once to sign in. Doctor, setup and a stage that stops
  on it all say this.
- **Environment.** The agent environment, plus `GEMINI_CLI_NO_RELAUNCH=true` (one process per
  stage), minus `GEMINI_DEBUG_LOG_FILE`, `GEMINI_SYSTEM_MD` and `GEMINI_CLI_SYSTEM_SETTINGS_PATH`.
  `GOOGLE_CLOUD_PROJECT` passes through.
- **Identity.** A saved run records the launch policy (hashed), the resolved `gemini` and its version.
  A version-only update is followed by itself ([A tool's own update](#a-tools-own-update)); any other
  change pauses it with `PAUSED_TRANSPORT_CHANGED`; resume with `--accept-transport-change`.
- **Cost.** Gemini CLI reports tokens, not prices; a stage's cost is the dated price estimate, which
  for a Google sign-in is list price, not your plan's spend.

**Stops.**

| Gemini CLI says | The run |
| --- | --- |
| No usable login (exit 41), a Workspace account without a project | `PAUSED_PROVIDER_UNCERTAIN` with the fix; sign in with `gemini` and resume |
| Quota (`quota`) | `PAUSED_BUDGET` |
| Rate limit (429) | `PAUSED_RATE_LIMIT` |
| Anything else, a cut stream, a start failure | `PAUSED_PROVIDER_UNCERTAIN`, no automatic replay |

**Limits.** No kernel tool containment (the policy file and the workspace snapshot checks apply); no
session resume, so a report correction is a fresh call; no verified visual evidence; no hybrid split
by stage; no replay of recorded Gemini runs. Gemini CLI loads `GEMINI.md` files of the workspace and
its ancestors.

## Add a tool

OpenCode and Claude Code are built in. Any other tool registers with one TOML file, not a Python
package. `--provider <name>` loads `~/.config/autocode/providers/<name>.toml` and,
if that file is absent, the bundled example at `tools/providers/configs/<name>.toml`.
Configs inside a project are not loaded. The names `opencode` and `claude` are reserved for the built-in
providers; a user config with either name is never read. [KiloCode](#kilocode) is a worked example.

```toml
name = "kilocode"
command = ["kilo", "run", "--auto", "--dir", "{workspace}", "--model", "{model}", "--variant", "{effort}", "--format", "json"]
prompt = "stdin"                        # or "file" (uses {prompt_file})
output = "opencode_events"              # or "report_file"; see below
resume = ["--session", "{session}"]     # optional; enables saved sessions
models_command = ["kilo", "models"]     # optional; or a static list: models = [...]
version_command = ["kilo", "--version"]

[roles]
task_planner = { model = "openai/gpt-5.6-sol", effort = "high" }
builder = { model = "openai/gpt-5.6-terra", effort = "medium" }
tester = { model = "openai/gpt-5.6-sol", effort = "high" }
completion = { model = "openai/gpt-5.6-sol", effort = "medium" }
planner = { model = "zhipuai-coding-plan/glm-5.3", effort = "high" }
plan_reviewer = { model = "openai/gpt-6-sol", effort = "high", light_effort = "medium" }
```

A connection whose `command` runs `kilo` under another name (a copy of this file in
`~/.config/autocode/providers/NAME.toml` with your own roles and routes) is a Kilo connection:
it gets the same launch as `kilocode`, with the activity plugin, the output cap, the native
variant check and the read-only checker policy, rather than the plain command launch (#2010).

For clear, small tasks the Plan Reviewer may use `light_effort` (or one lower
standard effort tier) only when a new run used an automatic/default effort.
An explicit reviewer effort, including a project effort setting, wins. Saved
runs without effort provenance retain their existing effort on upgrade; model
pins alone do not establish effort provenance. The review-call allowance still
applies independently of this effort choice.

`[roles]` names the routes `task_planner`, `builder`, `tester`, `completion`, `planner` and
`plan_reviewer`. A config written before the rename may still say `astra`, `glm`, `terra` or `sol`
for `task_planner`, `planner`, `builder` or `tester`; it keeps working, but one route spelled both ways is refused.
`requirements` is an optional role that gives the Requirements stage its own model and
effort. When it is absent, the Requirements defaults keep inheriting the `planner` row.
`[roles]` must keep each verifier on a different model family from what it checks
(Planner/Plan Reviewer, Builder/Validator, Builder/Completion Owner); a run whose
roles break that pauses with `PAUSED_CROSS_MODEL` before any agent is launched.

Placeholders are `{model}`, `{effort}`, `{workspace}`, `{report}`, `{schema}`,
`{prompt_file}`, `{run_dir}`, `{role}`, and `{sandbox}`. The opt-in Codex
artifact adapter below adds the standalone `{sandbox_args}` argv splice. `{sandbox}` is
`read-only` for planning, `workspace-write` for the builder, and
`workspace-write` for the judging stages (Validator, Completion Owner,
milestone checkpoint): their contract requires writing runner-owned
operational files under `.autocode/` (capture receipts, reports), which
`read-only` forbids. Their source contract stays enforced by the runner's
after-stage workspace snapshot, not by the sandbox.
`{effort}` reaches the tool only if the command uses it.
Use `{{` and `}}` for literal braces in a command argument, such as
`${{VAR}}` or `{{"key":1}}`; single braces are reserved for placeholders.
Changing the config file pauses a saved run; a tool update that changes only its version does not
([A tool's own update](#a-tools-own-update)). `version_command` must be a
read-only check, such as `kilo --version`. If it times out after 15 seconds, AutoCode retries it
once with 30 seconds. A second timeout stops the run before any agent launches.

### A different tool for one role

For a **new** run (`--engine opencode` with any provider, `--engine claude` or
`--engine codex`), repeat `--role-transport ROLE=PROVIDER` to run only those roles on
another connected tool. `ROLE` is the existing CLI code name, such as `tester` or
`completion`; `PROVIDER` names a tool with its own identity: a registered TOML config
such as `kilocode`, the bundled `codex` config, the built-in `claude` or `gemini`
provider, or the `autocode` direct connection. It cannot name the run's own tool. On a
Codex-engine run the other roles keep Codex's own transport. Each selection requires an
explicit corresponding model flag. Select its exact model ID from that tool's
catalogue, including a bare ID when the tool publishes one:

```sh
autocode models --provider opencode
autocode models --provider kilocode
# Replace the placeholder with an ID actually offered by the second catalogue.
autocode "Your task" --engine opencode --provider opencode \
  --role-transport tester=kilocode --tester-model '<MODEL_FROM_KILO_CATALOGUE>' \
  --tester-reasoning-effort high
# A run on Claude Code with the Tester on a Kilo account (#2049).
autocode "Your task" --engine claude \
  --role-transport tester=kilocode --tester-model '<MODEL_FROM_KILO_CATALOGUE>'
# A run on Claude Code with the Tester on Gemini CLI and a Google sign-in.
autocode "Your task" --engine claude \
  --role-transport tester=gemini --tester-model gemini-2.5-pro
# A run on Claude Code with the Tester on Codex and a ChatGPT login.
autocode "Your task" --engine claude \
  --role-transport tester=codex --tester-model gpt-5.6-sol
# A run on Codex with the Tester on Claude Code.
autocode "Your task" --engine codex \
  --role-transport tester=claude --tester-model claude-sonnet-5-5
```

#### Codex for one role

`codex` in `--role-transport` names a provider config AutoCode bundles
(`tools/providers/configs/codex.toml`): `codex exec` on your ChatGPT login, with the
`codex_artifacts` sandbox below ([Codex commands that write capture receipts](#codex-commands-that-write-capture-receipts)),
so it needs Codex CLI 0.160.0 or newer. It reports through Codex's last message, and its
checks are evidence through capture receipts. It only runs single roles of another
tool's run: a run on Codex alone is `--engine codex`, and `--provider codex` or
`AUTOCODE_PROVIDER=codex` is refused. A `~/.config/autocode/providers/codex.toml` of your
own replaces the bundled one. A new run on Claude Code or Gemini CLI with Codex signed in
hands Codex its checks by itself ([checks by a second vendor](models.md#checks-by-a-second-vendor)):
`gpt-6.2-astra` for the Plan Reviewer at `high`, and `gpt-6.2-sol` for the Tester at `medium` and the
Completion Reviewer at `high`. The bundled config reads its model list from Codex itself
(`models_command = ["codex", "debug", "models"]` with `models_format = "codex_catalog"`): a model
Codex adds is accepted and one it hides or retires is refused. A config of your own may set
`models_format = "codex_catalog"` for any command that prints that JSON catalog; the default,
`lines`, reads one model per line.

The other roles retain their routes selected by the ordinary model flags and
OpenCode defaults. Roles derived mid-run (such as the Design Reviewer's Architect,
Acceptance Tester, Resolver or Stuck Investigator) inherit the external
tool transport identity bound to their source role when their own route is on that
tool. A derived role whose own route stays on the run's tool, such as a Resolver
given its own `--resolver-model` on OpenCode, inherits nothing and runs there. Keep the GLM and MiMo role flags when using a profile that
assigns them requirements, planning, building, plan review or resolution; a
role selection does not assign every role to the new tool. Each tool checks
only its own selected models and auth routes. At build start, the model-access
probe covers every tool whose config declares `[auth]` billing routes, including
a selected tool when the run's own tool declares none. It sends each role's model
only through the tool that runs that role. Before the first request, it checks
the login of each of those tools that still has a model to probe; a tool whose
models all passed earlier in the run is not probed again. A pass on one tool
never counts for the same model on another. Independent verification and all
ordinary approval, evidence and completion gates still apply.

`--role-transport` is refused once the run starts. A started run's binding changes in two ways,
each saved the same way and checked as a launch is: at a quota stop, AutoCode
moves the stopped role to the next signed-in tool itself, or the answer
`--answer route-ROLE=TOOL:MODEL` moves it when none can
([Models](models.md#when-a-roles-quota-runs-out)); and between stages, the person moves a stage
with `--stage-model STAGE TOOL:MODEL EFFORT` ([Changing a started run's models](models.md#changing-a-started-runs-models)). Do not repeat `--role-transport`
when advancing or reattaching with `TaskRun`; pass it in `start_options` only.
A missing or mismatched saved identity cannot fall back to the default tool.
Changes to a bound config fingerprint or executable path pause rather than move its
session to another tool; `--accept-transport-change` does not replace these
bindings. A bound tool's own update that changes only its version does not pause
([A tool's own update](#a-tools-own-update)).

### A tool's own update

Coding tools update themselves in the background, and a run of an hour or more often spans one. When
the only difference between a tool's saved identity and the current one is its version (the same
executable path, launch policy, settings and environment digests), the run records the update under
its settings' `tool_updates` (binding, tool, from, to, reason) and goes on, before a stage starts and
when a finished stage's report is read; the tool's own model and billing checks still run at every
launch (#4473). Any other difference still pauses `PAUSED_TRANSPORT_CHANGED` for the person. This selection cannot combine with `--single-model` or recorded
replay.

Ordinary transport compatibility does **not** qualify a tool for native role
isolation or image acceptance. Those flows still require their exact supported
native owner and independently verified containment/image transport. Registered
Kilo roles remain refused by those guards until such qualification exists; a
model appearing in its catalogue is insufficient. Check the concrete tool/model
pair with [provider conformance](provider-conformance.md) before relying on it.

### Builder retry on a tool

A Builder that keeps failing a milestone gets one ordinary retry and then one stronger
attempt ([Models](models.md#builder-retry-policy)). By default that attempt runs GPT-6 Sol,
and a checker on GPT-6 Sol moves to GLM; a tool whose model list (`models` or `models_command`)
lacks GPT-6 Sol, or lacks GLM while a checker would move to it, gets only one more ordinary retry
instead. A tool that serves other models names its own in an optional
`[builder_retry]` table (the built-in claude provider uses the same policy: Sonnet, checked by Opus):

```toml
[builder_retry]
strong_model = "claude-sonnet-5-5"   # the Builder's stronger attempt
checker_model = "claude-opus-5-5"    # a Tester or Completion Reviewer on strong_model moves here
strong_effort = "xhigh"              # optional; xhigh when left out
```

Both models are the tool's own spelling. When the config lists `models`, both must be in
it. `strong_model` must differ from the `[roles]` Builder's model, and `checker_model` must be
neither `strong_model` nor another model of its GLM or MiMo family; a config that breaks either
is refused when it loads. A new run takes the
table when it is created (`--builder-strong-model` still wins). A Builder that already runs
the strong model makes its stronger attempt on that model at `strong_effort`. When the stronger attempt
starts, a Tester or Completion Reviewer that runs the strong model moves to `checker_model`
until the next milestone, as does one on another model of the strong model's GLM or MiMo family.
When the Builder's model has no `provider/` prefix it moves only when it runs the strong model
in the tool's spelling (or such a family member), is neither pinned nor on another provider, and
`checker_model` is a model the run already routes a role to; otherwise the run ends with
AutoCode's recorded could-not-finish outcome before changing any route. A config without the table keeps the
default models, and `provider/model` names such as KiloCode's keep the earlier rule (a checker
that cannot move is left for the cross-model guard). Adding or changing the table
changes the config file, so saved runs on that tool stop with `PAUSED_TRANSPORT_CHANGED` at
their next stage: change it between runs.

### Output modes

`output` says how the result comes back:

- `output = "report_file"` (the default): the tool writes exactly one JSON object
  to `{report}`, as `codex exec -o` does. Every stage starts fresh. Command
  evidence is a `capture_command` receipt file, not an `event:` id. These tools
  need supported usage events for token accounting; otherwise those counts
  remain unknown in the usage ledger.
- `output = "opencode_events"`: the tool prints OpenCode-format JSON events, as
  `opencode run --format json` and `kilo run --format json` do. Autocode reads
  the final report, token usage and command exit codes from those events, and
  resumes each role's session with the required `resume` template, for example
  `resume = ["--session", "{session}"]`.

Every structured handoff for these output modes includes an executable
`capture_command`, including standalone review, design, discuss and investigation
jobs. Models append `--output .autocode/evidence/<unique-name>.json -- <command>`
to that value. It uses the public `autocode.py capture` entry point; the
`autocode_capture_command.py` implementation module is not a standalone command.
An existing handoff command and its explicit output mode are preserved; the
supplied default inherits the runner's output-mode environment. This supplies
tool context without granting additional filesystem permissions. Event-backed receipts
are bound to the current runner's exact Python executable and installed AutoCode
entry point. If a saved report is resumed under a different interpreter or an
installation at a different path, its old capture event cannot authenticate:
the stage must recapture the check using its current handoff's exact
`capture_command` and a fresh receipt. A bare `autocode` or `python` launcher
cannot establish this identity. Report-file receipts use their separate saved
attempt binding; a current stage's generated handoff supplies the qualified
launcher for fresh captures.

The runner can fill an omitted check exit code from a unique executed event or
the cited, verified capture receipt before checking the unchanged report schema.
It never replaces a supplied exit code, guesses from output text, or resolves
ambiguous executions. The original report is retained as `.reported.json`, and
the stage records the derived metadata. Nonzero exits remain failures.
A strict-schema command wrapper can call
`autocode_provider_report_schema.full_report(schema_path)` before passing a schema
to its model API. This keeps an ordinary schema unchanged. For an optional bounded
report-edit offer, it writes a separate schema restoring the exact original full
report fields and required list. The saved input schema and source pins remain
unchanged; the core still validates the complete returned report, provenance and
evidence. This adapter supports providers that reject arbitrary JSON edit values;
it grants no weaker validation or approval authority.

For `report_file` tools, capture commands must inherit `AUTOCODE_CAPTURE_CONTEXT`
from the tool process: the capture helper records it automatically and the
validator checks it against the saved attempt. Receipts from another attempt,
missing capture context, or changed output hashes are rejected. Event providers
continue to require their independent tool-event attestation.

A stage log holds the tool's stdout and stderr. When a tool exits with an error,
AutoCode reads the provider's reason from its `error` and `turn.failed` JSON
events and from the plain-text error lines (`ERROR: …`, `Error: …`) that end the
log, as `codex exec` without `--json` prints them. So
`ERROR: exceeded retry limit, last status: 429 Too Many Requests` stops the stage
as a rate limit, and a used-up plan or a busy model as a quota or capacity stop
([Models](models.md#when-a-roles-quota-runs-out)). Tool output earlier in the log
is never read as the provider's error, even when it mentions 429.

### Codex commands that write capture receipts

A registered `report_file` command that passes `--sandbox read-only` to Codex
cannot create AutoCode's required capture receipts. For that command, opt in to
`sandbox_adapter = "codex_artifacts"` and replace the legacy sandbox flag and
`{sandbox}` value with the standalone `{sandbox_args}` argument:

This adapter permits `-C`/`--cd` only with the exact `{workspace}` binding; literal
or derived destinations and other sandbox/worktree overrides are refused before
launch. Config arguments must use a valid `key=value` override, with policy and
project-trust keys reserved for the adapter. JSON blobs are not config overrides.

```toml
name = "codex_receipts"
sandbox_adapter = "codex_artifacts"
command = ["codex", "exec", "--ephemeral", "{sandbox_args}", "-C", "{workspace}", "--model", "{model}", "-c", "model_reasoning_effort=\"{effort}\"", "-c", "approval_policy=\"never\"", "-c", "forced_login_method=\"chatgpt\"", "--output-schema", "{schema}", "-o", "{report}", "--json", "-"]
prompt = "stdin"
output = "report_file"
version_command = ["codex", "--version"]

[roles]
task_planner = { model = "gpt-6-sol", effort = "medium" }
builder = { model = "gpt-6-luna", effort = "medium" }
tester = { model = "gpt-6-sol", effort = "medium" }
completion = { model = "gpt-6-sol", effort = "medium" }
planner = { model = "gpt-6-luna", effort = "medium" }
plan_reviewer = { model = "gpt-6-sol", effort = "medium" }

[auth]
command = ["codex", "login", "status"]
forbid_env = ["OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"]
[[auth.routes]]
models = "gpt-"
pattern = "(?m)^Logged in using (ChatGPT)$"
expect = "ChatGPT"
```

Save this as `~/.config/autocode/providers/codex_receipts.toml`, then select it
with `autocode "Your task" --provider codex_receipts`. Choose models available
to your login. Registered command providers synthesize Requirements defaults
from the config's own `planner` model and effort. For a new provider-configured task,
`--planner-model` overrides the model for both Planner and Requirements;
`--requirements-model` wins for Requirements when given. The provider's Requirements reasoning default stays
independent of `--planner-reasoning-effort`; use `--requirements-reasoning-effort` to
change it. OpenCode keeps its separately defined Requirements defaults when
neither model override is given.

An existing Requirements route keeps its saved model when `--planner-model` changes
the Planner. Enabling joint planning at a supported migration boundary uses the
same fallback only when creating a missing Requirements route. Pass
`--requirements-model` to explicitly change that role, or `--single-model` on a
new run to move every role.

This adapter requires **Codex CLI 0.160.0 or later**, checked before a model
request. For planning and review it selects a named permission profile derived
from `:read-only`, adding writes only to the workspace's `.autocode/evidence/`
and `.autocode/output/` directories. The Builder keeps
`workspace-write`. Codex's `-o` option saves the final JSON response outside the
tool sandbox; the report file needs no tool-write grant. File write roots cause
Linux sandbox mount setup to fail. The model
still runs actual capture commands to produce independently checked receipts.
No permission answer automatically changes this profile.

**Opting in passes `--ignore-user-config` to each Codex invocation.** Global files
are untouched and the stored login is reused, but user-level configuration,
plugins, MCP servers and provider defaults are omitted. Supply any required,
compatible options explicitly in the command. Managed requirements still apply.
Do not combine the adapter with legacy sandbox flags, additional writable roots,
configuration profiles or permission-policy overrides. The adapter rejects those
combinations instead of silently overriding a policy.

Operational paths must be canonical and unaliased. Pre-existing symlinks,
hard-linked files and special files in the writable operational directories are
rejected before launch; AutoCode does not delete or rewrite them. A stage report
must be a JSON file under the run's `iterations/` directory. Existing source
snapshot, receipt identity, hash, regression-proof and completion checks still
apply. Language tools that need additional caches must use an allowed operational
path or a separately configured provider; this adapter does not grant arbitrary
cache directories.

Existing provider configs and `--engine codex` keep their configuration semantics.
Changing a saved run's provider config triggers its existing transport-change
pause; inspect and accept that change through the public recovery command.
Permission-profile behavior has been exercised on macOS with Codex 0.160.0;
other platform/version combinations need their own conformance check.

### Auth checks

A tool can declare how its subscription login is checked. Without an `[auth]`
table Autocode does not inspect the tool's login. With one, before an OpenAI
role starts, Autocode runs `command`, strips terminal color codes, and requires
every match of `pattern` to equal `expect`. A mismatch, a failed listing, or a
variable in `forbid_env` pauses the run with `PAUSED_BILLING_ROUTE` before any
model is called. A listing that runs past `timeout_seconds` (default 15, at most 60)
is asked once more with twice that bound before it counts as failed, as is the
`models_command` roster (30 seconds, then 60): under load these reads overran their
bound by a fraction of a second, and a second read settles it (#3313):

```toml
[auth]
command = ["kilo", "auth", "list"]
forbid_env = ["OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"]

[[auth.routes]]
models = "openai/"
name = "OpenAI"
billing = "subscription"
pattern = "^\\s*[●•]\\s+OpenAI\\s+(\\S+)\\s*$"
expect = "oauth"
```

A route may also carry `name` (the login name the tool itself prints; defaults to
the prefix) and `billing` (`"subscription"` or `"pay per token"`; unknown when
unset). These feed automatic route selection (#1426): the discovery step reads the
same listing to learn which accounts are connected and which models each one can
bill, so a model no connected login serves is never offered to the selector. A
command template whose `{effort}` arguments (like Kilo's `--variant {effort}`) get
no reasoning level omits those arguments instead of passing an empty value, and the
model uses its own default level.

A tool that reports a subscription usage limit or runs out of pay-as-you-go
credit pauses the run with `PAUSED_BUDGET`, whichever provider behind the tool said so
and with whatever HTTP status ([Models](models.md#when-a-roles-quota-runs-out)).

### KiloCode

`tools/providers/configs/kilocode.toml` is bundled. It runs `kilo run --auto`,
and a launch refuses any release not qualified for the host's sandbox: on Linux
**7.8.3** (`npm install -g @kilocode/cli@7.8.3`), on macOS **7.8.27**
(`npm install -g @kilocode/cli@7.8.27`), as listed in `autocode_tool_containment.KILO_VERSIONS`. Every Kilo stage that has tools needs its
kernel shell, so another release stops before any spend instead of running uncontained. A
release joins that list once the opt-in native Kilo tests in `tests/test_kilocode_policy.py`
(`AUTOCODE_KILO_LOCAL_SSE_TEST=1`) pass with it in that sandbox. Seatbelt blocks loopback
socket binds inside the stage, so on macOS a Kilo stage, like a contained OpenCode stage,
cannot run tests that listen on 127.0.0.1; AutoCode's own runner checks still can.
Isolated live Linux fixtures also need the backend's cached helpers to execute;
follow the [Kilo cache execution preflight](testing.md#executable-helpers-in-live-kilo-fixtures)
before admitting a task or model call.
Its default routes use Kilo's OpenAI login for `openai/...` (a ChatGPT login, billed
to the subscription, or an OpenAI API key, billed per token), Zhipu AI Coding Plan for
`zhipuai-coding-plan/...`, and Alibaba Token Plan for `alibaba-token-plan/...`.
Optional `zai-coding-plan/...` and `kilo/...` routes require their separate
Z.AI Coding Plan `api` and Kilo Gateway `oauth` logins. Check `kilo models` and
`kilo auth list` for your installed version and configured account; distinct
provider names are not credential aliases. Connect the routes you select with
`kilo auth` first. The plan reviewer is GPT-5.6 Sol here because Kilo has no
Cursor ACP route:

```toml
name = "kilocode"
command = ["kilo", "run", "--auto", "--dir", "{workspace}", "--model", "{model}", "--variant", "{effort}", "--format", "json"]
prompt = "stdin"
output = "opencode_events"
resume = ["--session", "{session}"]
models_command = ["kilo", "models"]
version_command = ["kilo", "--version"]

[roles]
task_planner = { model = "openai/gpt-5.6-sol", effort = "high" }
builder = { model = "openai/gpt-5.6-terra", effort = "medium" }
tester = { model = "openai/gpt-5.6-sol", effort = "high" }
completion = { model = "openai/gpt-5.6-sol", effort = "medium" }
planner = { model = "zhipuai-coding-plan/glm-5.3", effort = "high" }
plan_reviewer = { model = "openai/gpt-5.6-sol", effort = "high" }

[auth]
command = ["kilo", "auth", "list"]
forbid_env = ["OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"]

[[auth.routes]]
models = "openai/"
billing = { oauth = "subscription", api = "pay per token" }
pattern = "^\\s*[●•]\\s+OpenAI\\s+(\\S+)\\s*$"
expect = ["oauth", "api"]

[[auth.routes]]
models = "alibaba-token-plan/"
pattern = "^\\s*[●•]\\s+Alibaba Token Plan\\s+(\\S+)\\s*$"
expect = "api"

# Each coding plan keeps its own login and quota; the gateway is an explicit paid route.
[[auth.routes]]
models = "zai-coding-plan/"
pattern = "^\\s*[●•]\\s+Z\\.AI Coding Plan\\s+(\\S+)\\s*$"
expect = "api"

[[auth.routes]]
models = "zhipuai-coding-plan/"
pattern = "^\\s*[●•]\\s+Zhipu AI Coding Plan\\s+(\\S+)\\s*$"
expect = "api"

[[auth.routes]]
models = "kilo/"
pattern = "^\\s*[●•]\\s+Kilo Gateway\\s+(\\S+)\\s*$"
expect = "oauth"
```

Copy it to `~/.config/autocode/providers/kilocode.toml` to change models or
reasoning levels. Select an ID published by your `kilo models` whose prefix is
declared in `[auth]` and whose login passes the check. Available model prefixes
and login rows depend on your Kilo installation and configured account.
If a selected model matches no configured route, `PAUSED_BILLING_ROUTE` lists
those routed prefixes before running the login check. Choose a published model
with one of those prefixes; add a route only when you intend to configure it.
The message lists your loaded configuration, including user-defined routes.
`kilo/...` IDs bill the Kilo Gateway pay-as-you-go account instead of a
subscription. The `[auth]` table above runs `kilo auth list` before a role on any declared route and pauses with
`PAUSED_BILLING_ROUTE` if its own login is absent or has the wrong mode:

| Model prefix | Kilo login | Required mode |
| --- | --- | --- |
| `openai/` | OpenAI | `oauth` (ChatGPT) or `api` (an OpenAI API key) |
| `alibaba-token-plan/` | Alibaba Token Plan | `api` |
| `zai-coding-plan/` | Z.AI Coding Plan | `api` |
| `zhipuai-coding-plan/` | Zhipu AI Coding Plan | `api` |
| `kilo/` | Kilo Gateway | `oauth` |

A route may accept more than one mode: `expect = ["oauth", "api"]` lists them, and a
`billing` table gives each mode's billing, so discovery and stage choices show an OpenAI API
key as pay per token and a ChatGPT login as the subscription. The listing must show the login
in one accepted mode; two rows in different modes leave the billed login unknown and refuse.
Each coding plan uses its separate login; a gateway login does not satisfy a
coding-plan route. A missing `Kilo Gateway oauth` row refuses Gateway calls.
For these routes the check also refuses a set
`OPENAI_API_KEY`, `CODEX_API_KEY`, or `OPENAI_BASE_URL`. When `[auth]` declares
routes, every selected model must match a declared prefix; add an
`[[auth.routes]]` entry for another vendor before using it.

Before a Kilo launch, AutoCode checks an explicit reasoning effort against that
model's native `kilo models PROVIDER --verbose` variants. An unsupported or
unverifiable effort stops before inference; it is never silently remapped.
For example, GLM-5.3 declares `low`, `high` and `max`, not `medium`; an unrecognized
variant can otherwise be ignored by Kilo and use the provider's default.
The new bundled Kilo GLM default is High. Existing runs and operator-owned configs
retain their selections and must explicitly correct an unsupported one using the
corresponding `--ROLE-reasoning-effort` flag. A deliberately unspecified effort
still uses the model's default.

The bundled command uses Kilo's `--auto` for noninteractive stages: ordinary
permission requests are approved once; effective explicit `deny` rules in
Kilo's configuration and selected agent still block the tool. AutoCode does
not replace that permission configuration or enable Kilo's permission-bypass
flags. Without `--auto`, Kilo rejects the first request and exits with an
auto-rejected-permission error. If you copied an older provider config to
`~/.config/autocode/providers/kilocode.toml`, add `--auto` to its command too;
the bundled update does not replace your custom file. AutoCode's plan approvals,
human reviews and recovery choices still require their own user input.

**Stock Kilo works out of the box; explicit denials and `read` asks remain denials.**
A stock Kilo install resolves its default `code` agent with `bash` and `edit`
set to *ask* (allowing only a list of read-only command prefixes without a
prompt) and `read` set to *ask* on `*.env` and `*.env.*`. Every ordinary Kilo
stage — the kernel-contained read-only planning and review stages, the writer
stages in the kernel shell, and any uncontained stage — rebuilds the selected
agent's effective permission into a fresh per-launch agent: on `bash` and
`edit`, `ask` becomes `allow` (matching `kilo run --auto` while confining the
stage to AutoCode's kernel shell, publishing denials and workspace-link rules),
whereas every explicit `deny` stays `deny` in pattern order. On `read` and all
other tools, `ask` becomes `deny` so `*.env` and `*.env.*` asks stay blocked,
and `external_directory` is always `deny`. A normal Kilo install therefore
passes pre-dispatch capture checks and model-free kernel containment probes out
of the box without `KILO_CONFIG_CONTENT`. If your Kilo configuration sets an
explicit `deny` rule on `bash` that blocks AutoCode's capture command, shell
probe or absolute-path toolchain check, the stage pauses
`PAUSED_TOOL_CONTAINMENT` before any model request and names the refused command
and rule (for example `/opt/homebrew/bin/git status --short` under `*`: deny),
read from the stage's own policy, never from Kilo's stderr.

**Selecting the shell policy for a trusted task.** If your `~/.config/kilo/kilo.jsonc`
carries an explicit `deny` rule on `bash` that you want to override for one
trusted `autocode` run without editing your file on disk, pass an inline
permission override:

```sh
KILO_CONFIG_CONTENT='{"permission":{"bash":{"*":"allow"},"external_directory":"deny"}}' \
  autocode chat "Fix the flaky login test" -- --provider kilocode
```

Inline configuration is appended after Kilo's defaults, so the last matching
rule wins, and your `~/.config/kilo/kilo.jsonc` file is untouched. If a
`KILO_CONFIG_CONTENT` value already exists, merge these `permission` fields into
that object and keep every other key rather than replacing the whole value, and
review any explicit `deny` rules deliberately before overriding them. AutoCode
adds its own per-launch agent, activity plugin and compaction settings by
merging into the object it receives, and the restricted agent always carries
`external_directory` denied and publishing commands denied. Skip this on a
stock Kilo install or whenever your Kilo configuration does not explicitly deny
`bash`; on the kernel-contained stages the Seatbelt or bubblewrap boundary is
what confines the shell.

**Context compaction is off.** Kilo summarizes a conversation on its own once it
nears the model's window (its `compaction.auto`, at the window minus the larger of
the output cap and a 20k buffer). A stage must see its handoff whole, so every
ordinary launch sets `compaction.auto` to `false` in `KILO_CONFIG_CONTENT`. A request
that still exceeds the window is rejected by the API (`ContextOverflowError`,
`context_length_exceeded`); Kilo then compacts anyway and carries on, so the runner
refuses that response: the stage pauses `PAUSED_CONTEXT_WINDOW`, naming the request
size, and asks `route-ROLE` for a model with a larger window (or set the attempt aside
and give the job a smaller task, for example a narrower `--package`). The activity
plugin forwards any compaction part Kilo writes as an `autocode_compaction` row, and
a request whose input is less than half of the previous one's (which held at least
32k) is treated as the same signature, so a compaction the stream did not announce
is still refused. The native-isolation launches keep disabling Kilo's compaction
agent as before. The rules are in `tools/autocode_context_window.py`.

Where each stage's boundary comes from: on Linux, read-only planning and review
stages are kernel-contained (Seatbelt on macOS): AutoCode prepares a per-launch bubblewrap boundary
(fresh user, PID, IPC and network namespaces, a fresh `/proc`, every capability
dropped, the workspace mounted read-only) and proves it with model-free probes
before any launch, including the readonly planning shell's denial of private
run-state reads where that boundary is supplied. Writer stages (the Builder) run in the
same kernel boundary, with only that contained shell: its writes are confined to the
workspace, outside `.git` and `.autocode`, judged on the resolved path, so a link that
leads out of the workspace cannot carry a write out of it (#3770). What such a link leads to is
readable, never writable, so a project whose code is a link out of it still loads its own tests
(owner decision 2026-11-17; `autocode_workspace_links.read_targets`): only links git lists, and
never the home directory, `/` or a secret by name such as `.env`. The same files are workspace files
a stage reads and cites by their path in the workspace (`linked_file`), so a plan may cite a shared
`config/rates.json` the project links to. A copy of the project that a check runs in (the scratch trees of
the regression proof and acceptance tests, and a native check's copy) points such a link at the absolute
file it leads to, since the relative spelling leads nowhere from a copy at another depth (`carry`), and
Git in the copy keeps the recorded link, so the copy's status still shows only the change. Only a run that
accepted uncontained tools gives a writer Kilo's file tools instead; they are denied any
workspace link that leads outside it (#3767), and `external_directory: "deny"` is a native
tool policy, not a filesystem sandbox for bash. Use explicit Kilo permission restrictions
for operations that must be blocked before execution there. See Kilo's
[permission reference](https://kilo.ai/docs/code-with-ai/platforms/cli#permissions).

The `alibaba-token-plan/` route serves that login's own plan rather than the
Gateway: Qwen (`qwen3.8-max`, `qwen3.7-plus`, `qwen3.6-flash` and the rest of
`kilo models`' `alibaba-token-plan/` list), and on the same login DeepSeek, GLM,
Kimi and MiniMax. Because one login reaches several vendors, a Builder and the
Tester that checks it can be different model families, which is what the
cross-model guard is for.

### Default provider

When nothing chooses (no `--engine` or `--provider`, no `AUTOCODE_PROVIDER`, no
`default_provider`, no project `engine`), a new run takes Claude Code signed in to a
subscription, else Codex signed in, even when OpenCode is installed with accounts (owner
decision 2026-12-02: the default stages run on Claude and ChatGPT subscriptions). Without
either, it takes OpenCode when it is installed with an account; otherwise the first connected
backend of Kilo with a connected account, Antigravity CLI signed in, then Gemini CLI signed in with
Google (#2049). `AUTOCODE_SUBSCRIPTION_FIRST=off` keeps an installed OpenCode first on that
machine (AutoCode's test suites set it). The run prints `Engine for this run: …` with
the reason, `doctor` names the same choice in its `engine` row, and a saved run
keeps the engine it started with. Each check is the backend's own login listing,
as `autocode connections check` reads it; no model is called and no credential
is read. `--provider <name>` picks the
tool for one run. To change the default for every new run,
set `AUTOCODE_PROVIDER=kilocode` or add this to `~/.config/autocode/config.toml`:

```toml
default_provider = "kilocode"
```

A saved run keeps the provider it started with, and `--engine codex` runs still
use Codex.

See also: [Models](models.md) · [Install](install.md) · [CLI](cli.md)

## Conformance matrix

<!-- BEGIN provider conformance matrix -->

Generated by `python tools/provider_matrix.py --write` from
[tools/provider-matrix.json](../tools/provider-matrix.json). Do not edit by hand.
A version the offline conformance suite has not been run against is
`untested` — never guess. Run the suite with
`python tools/provider_conformance.py --fake` (no model calls).

| Engine | Version | Transport | Containment | Visual | Result | Date | Commit | Note |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| opencode | 1.18.33 | opencode | qualified | qualified | known-good | 2026-10-08 | `a8852cf4` | The version the glm53-mimo three-case reliability sweep ran on (docs/bugs/2026-10-06-opencode-2.md). |
| opencode | 1.18.31 | opencode | untested | untested | known-good | 2026-10-01 | `68e89aa4` | Live-checked in the 2026-10-01 glm53-openai sweep; containment/visual stay qualified only for 1.18.33. |
| opencode | 2.0.20 | opencode-standalone | refused | refused | accepted-for-ordinary-runs | 2026-10-06 | `9a31a8e8` | Uses --standalone and a provider/model#effort id. A 2.x binary fails the containment and visual checks closed until it has its own conformance pass (docs/bugs/2026-10-06-opencode-2.md). |
| codex | native | codex | n/a | n/a | known-good | 2026-10-03 | `b96a633e` | Native Codex probes in docs/provider-conformance.md; ChatGPT login required. |
| kilocode | registered-adapter | kilocode | n/a | n/a | known-good | 2026-10-03 | `b96a633e` | Registered KiloCode adapter; see docs/provider-conformance.md. |
| autocode | direct-1 | direct-compatible | qualified | n/a | known-good | 2026-10-26 | `ed2a01957` | The direct engine's own runtime, kernel-contained shell and event stream against a loopback model fixture (#2055); covers the OpenAI/OpenRouter-compatible API-key transport. Sessionless engine: build and validate boundaries. The Anthropic-messages transport and Google remain pending. |

<!-- END provider conformance matrix -->

### Connection setup and company backends

`autocode connections list --json` lists built-in Kilo, OpenCode, Codex and Claude Code
and user-registered providers (Codex is an engine, `--engine codex`; its row says whether it is
installed and signed in). `connections check --provider NAME --json` checks
credentials without model traffic. `connections login --provider NAME` opens the
backend's own interactive sign-in. AutoCode does not store a second copy of keys,
SSO sessions, or AWS credentials. Kilo/OpenCode login lets the backend choose its
supported API-key or browser flow; existing route/billing checks still apply
before a task launches.

A company GoCode adapter can keep its corporate authentication and Bedrock
routing. AutoCode does not require it to go through Kilo or OpenCode. In a
registered provider's user-level TOML, optionally add:

```toml
[connection]
login_command = ["your-company-cli", "its-documented-login-command"]
status_command = ["your-company-cli", "its-documented-login-status-command"]
```

These are argument arrays executed without a shell. Use the company's documented
commands; the names above are placeholders, not GoCode commands. The status
command must make no inference requests: exit 0 for credentials present, 1 for
sign-in required, and another code for a failed check. Its stdout/stderr is
withheld from clients. The interactive login command owns its terminal output.
Without these optional commands AutoCode reports login as unchecked and offers
no guessed sign-in command. Provider files are trusted user configuration; files
in a project are never discovered as connection definitions.

### AutoCode direct connections (issue #1493)

**Retired (owner decision 2026-10-30, #2049); removed in the next release.** AutoCode offers
six backends: Claude Code and Codex as engines, Antigravity CLI and Gemini CLI on Google sign-in
(owner decisions 2026-11-25 and 2026-11-29), and OpenCode and Kilo for every other account and API key. Add API keys there (`opencode auth login`, `kilo auth login`). A direct connection
that is already configured still appears in `autocode connections list`, and `--provider
autocode` still runs on it until then; nothing offers it to a new user, and `connections setup`
and `connections add` print that notice first. The rest of this section describes it until it
is removed.

AutoCode includes its own text/tool runtime. It does not require Kilo, OpenCode,
Codex, Claude Code, or another coding-agent executable. Run the following commands to configure it.

```sh
autocode connections setup
autocode connections add openai
autocode connections check --provider autocode --json
autocode "hi" --provider autocode --joint-planning --spec-first
```

Setup is interactive in a terminal and launches no model. Choose **mimo**,
**zai**, **openai**, **openrouter**, **claude**, or a custom **compatible** API.
`connections setup` keeps one provider per connection; `connections add
PROVIDER` (issue #2055) configures several providers at once, each with its own
key in the same private store, and assigns each role to its provider — for
example Planner/Builder/Requirements on an OpenAI key and the independent
reviewer/tester roles on a Claude key, so verifier independence is satisfied
without flags. `add` reports immediately when the resulting routes are not
independent; re-adding a provider with a blank key rotates nothing and keeps
the other providers' keys. Google's Gemini API is refused until its own
transport ships; openrouter reaches many vendors today through one key. A
version-1 single-provider connection keeps working and upgrades in place the
first time a second provider is added.

| API choice | Protocol | Authentication | Response limit field |
| --- | --- | --- | --- |
| MiMo | Chat Completions | `api-key` | `max_completion_tokens` |
| Z.ai | Chat Completions | Bearer key | `max_tokens` |
| OpenAI / OpenRouter / custom compatible | Chat Completions | Bearer key | `max_completion_tokens` |
| Claude | Anthropic Messages | `x-api-key`, version `2023-06-01` | `max_tokens` |

MiMo and Z.ai require an explicit base URL, including its version path. Use the
exact endpoint and matching key for your billing route: ordinary API access and
Token/Coding Plan subscriptions have separate endpoints. Setup shows the API
examples and requires you to choose; it never falls back to another billing
route. OpenAI defaults to `https://api.openai.com/v1`; OpenRouter defaults to
`https://openrouter.ai/api/v1`; Claude defaults to
`https://api.anthropic.com/v1`. Endpoint overrides require HTTPS (HTTP is allowed
only for loopback fixtures). This setup accepts API keys, not ChatGPT or Claude
subscription logins. Kilo continues to own its separate sign-in and routes.

MiMo/Z.ai assistant messages retain `reasoning_content` across tool turns.
Claude uses native `tool_use`/`tool_result` blocks and replays signed thinking
blocks in order. Unsupported content and incomplete responses fail closed.
Nonempty Chat Completions effort overrides are sent as `reasoning_effort` and
must be supported by that model. Claude effort overrides are currently refused;
its default reasoning is used. Redirects are refused, with no automatic
parameter change, retry or provider fallback. Bedrock is outside this scope.

Model IDs are those the endpoint accepts, not Kilo/OpenCode routing aliases.
Setup groups Planner/Builder/Requirements and independent reviewers/testers; the
existing verifier-independence rules still apply. Reopening setup with blank
model answers preserves every saved role assignment. `models --provider autocode`
lists the configured roster; unconfigured model escalation is refused.

The API key lives in a separate `auth.json` file, mode `0600`, under
`$XDG_CONFIG_HOME/autocode/direct/` (default `~/.config/autocode/direct/`), whose
mode is `0700`. This is a private local file, not an OS keychain. The credential
is bound to the API endpoint: changing the endpoint requires an explicit key for
that destination, and in a multi-provider connection each provider's key is
bound to that provider's endpoint alone. Status and launch arguments never
contain key values. Listing
connections reads metadata only; **Check setup** validates local setup, not live
model access. `configured` and `setup_required` are distinct.
Key rotation for the same endpoint preserves transport identity; changes to the
API provider, endpoint, models or runtime change it and trigger the saved
run's existing drift checks. Configuration is never read from project files.

Select **Use for new chats** after setup. This does not replace an existing
Kilo/GoCode connection or change its model routes. CLI callers explicitly pass
`--provider autocode`; setup does not silently change the global default.

The existing supported-Linux provider supervisor owns each launch and cleanup.
Model-requested commands run only through AutoCode's existing kernel shell
boundary, with credentials removed, no network, protected run files, and the
stage's read/write authority. Read-only execution uses the existing verification
copy mechanism. There are at most 32 model responses per stage and eight tool
calls per response, an 8192-token requested response cap, a 60-second HTTP read
bound, and a 90-second tool bound; outer task/stage/spend limits still apply.
Tool output is bounded at 65536 bytes and explicitly marked when truncated.
Actual tool output and exit codes supply evidence; model prose cannot manufacture
command events. Reported input/output usage is retained across requests, including failed turns;
output counts include reasoning. A separate reasoning-token breakdown is not yet
reported by this runtime. Missing token fields and prices remain unknown.

This initial runtime supports text and shell tools with a fresh context per
stage. It does not provide native image qualification, in-process file tools,
MCP tools, or external-agent session resumption. Local HTTP fixtures and
supported-Linux task tests verify protocol and safety behavior; they do not
establish live model access. The implementation stays draft
pending live qualification with an explicitly configured connection.

Protocol references: [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create),
[MiMo API and Token Plan setup](https://mimo.mi.com/docs/en-US/quick-start/summary/first-api-call),
[MiMo Chat Completions](https://mimo.mi.com/docs/en-US/api/chat/openai-api),
[Z.ai Chat Completions](https://docs.z.ai/api-reference/llm/chat-completion),
[Z.ai thinking replay](https://docs.z.ai/guides/capabilities/thinking-mode),
and [Claude Messages](https://platform.claude.com/docs/en/api/messages/create).

### Automatic routes for new runs

New runs automatically select qualified models from the chosen tool's connected
accounts, preferring subscriptions and preserving independent checking. No per-role
model flags are needed, including with `TaskRun.start(workspace, brief)`.
Explicit model, effort and tool overrides win; saved runs keep their choices.
`--no-auto-select` retains fixed defaults. `--auto-select` requires selection to
succeed instead of falling back when discovery or an independent checker is unavailable.
See [automatic model selection](models.md#choosing-models-automatically) for discovery,
reasoning levels, bounded preflight, recovery and the read-only selection preview.
