# Models, roles, and escalation

[← Back to README](../README.md)

## Roles

Every stage of a run has a **role**. Role names describe responsibilities, not
mandatory models — each role can select any provider/model from `opencode models`
(or a Codex-compatible provider):

| Role | Job |
| --- | --- |
| **Requirements** | Read-only requirements handoff, no task DAG |
| **Planner** | Draft the task DAG and evidence-backed revision |
| **Plan Reviewer** | Challenge the draft; owns final planning decisions |
| **Builder** | Implement one bounded task |
| **Tester** | Independent validation, separate session |
| **Completion Reviewer** | Complete/rework decision, separate session |

Model overrides use the role names: `--requirements-model`, `--planner-model`,
`--plan-reviewer-model`, `--task-planner-model`, `--builder-model`, `--tester-model`,
`--completion-model`, `--resolver-model`, and the matching
`--<role>-reasoning-effort` flags.
See [CLI](cli.md). When constructing a new Requirements route from provider
defaults, an explicit `--requirements-model` wins; otherwise `--planner-model` supplies
its initial model. Changing the Planner on resume keeps the saved Requirements
model. Its reasoning effort remains a separate selection.

Conversation handoffs apply their independent profile after this initial
configuration: `--planner-model` selects the profile's Planner while Requirements keeps
its profile default unless `--requirements-model` selects it explicitly.

Accounts that expose only one usable model can start a run with
`--single-model MODEL`. This assigns that model to every role, including the
Planner, Builder, Tester and review roles, while shared or role-specific
reasoning flags still apply. It explicitly relaxes cross-model verification;
the review stages remain separate sessions and gates, but they are not
independent model-family checks. `--single-model` implies joint planning and
cannot be combined with per-role model flags.

## Default models

New OpenCode runs (the default engine) use these routes through the configured
provider connections. The cheaper model
does the volume and the more expensive one judges it: GLM plans and builds, GPT-6 Sol
reviews the plan and checks the build. A verifier never shares its producer's model
family by default. GPT-6 Astra is the Resolver's default; explicit choices may
use it in other roles. The `--single-model` exception is described above.

| Role | Default model | Reasoning | Escalation ladder |
| --- | --- | --- | --- |
| Requirements | `zai-coding-plan/glm-5.3` | low | None; when GLM-5.3 is missing or out of quota, Claude Opus 5.5 medium, then GPT-6.1 Sol medium ([automatic model selection](#choosing-models-automatically)) |
| Planner | `zai-coding-plan/glm-5.3` | high | None |
| Plan Reviewer | `openai/gpt-6-sol` | high | None |
| Builder | `zai-coding-plan/glm-5.3` | high (GLM-5.3 offers low, high and max) | None; a stuck Builder gets one GPT-6 Sol XHigh attempt ([retry policy](#builder-retry-policy)) |
| Tester | `openai/gpt-6-sol` | high | Sol High → XHigh → Max |
| Completion Reviewer | `openai/gpt-6-sol` | medium | Sol Medium → High → Max |
| Resolver (`--resolver-model`) | `openai/gpt-6-astra` | high | Astra High → XHigh → Max |

A role escalates only while its exact model and reasoning level are on its ladder.
The ladders live in one place (`tools/autocode_route_ladder.py`, shared with the
Builder retry policy), and one function there, `next_route`, decides each climb:
the next rung, or why the role stays where it is (a pinned or custom-provider
route, a route on no rung, the last rung, or a climb already made for the same
failed iteration). A new run persists the ladders under `route_ladders` in its
settings, with rungs removed that its provider does not offer: the provider's
published list, and the model list a new run reads for its routes before its
first model call ([Builder retry policy](#builder-retry-policy) covers the stronger
attempt). Each
escalation, and each ordinary Builder retry, later records how its struggle ended,
and `autocode --status` counts those stamps as `escalation_outcomes`. The runner
stamps every one still open `passed` when the run completes on work a validation
passed, or when the Completion Reviewer or Resolver assigns the next task while the
last validation passed, and `paused` at the Builder's retry-limit pause. At that
assignment it leaves the Builder's own open when the work was sent back since that
validation, by a retry-policy charge or a correction task (the work failed, and a
stronger attempt the charge just made has not run yet), or when the run's records do
not say when that validation's attempt started, so a send-back cannot be ruled out. `autocode --status` also lists
each escalation as a row of `escalations` (a climb, or the Builder's stronger
attempt): the job and stage it was for, the route it climbed from and to, what its
escalated attempts cost, and whether the work then passed, failed again, paused or is
still running, with one line each on stderr ([status view](task-run.md#status-view)).
The row judges each escalation by its own work, so read a row's `outcome` for how one
escalation ended; when its struggle has ended, its stamp agrees. A stamp is the
struggle's, though: a climb a later climb replaced takes the struggle's end too while
its row reads `failed_again`, and so does an ordinary retry, which has no row. Before
the struggle ends the stamp is `open` while the row may already read `passed`;
completing the run or accepting completion via `--accept-completion` stamps open entries `passed`.
The default OpenAI static ladders cover `openai/gpt-6-sol` and `openai/gpt-6-astra`; for any
other `runner_default`, `auto_selected`, or `stage_choice` route whose backend declares reasoning
variants (`declared_variants` or `certified_variants`), `autocode_route_ladder` climbs one offered
level along `low → medium → high → xhigh → max` on the same model before pausing or switching
routes (#3669). Likewise, a saved `stage_choice` Builder effort acts as a ceiling
(`autocode_light_builder`): bounded leaf tasks (`1..4` non-sensitive files, including parallel
milestone workers) start one offered level below ceiling, Attempt 2 restores the ceiling, and
Attempt 3+ or hard tasks (`6+` files or `sensitive-paths`) climb one offered level above ceiling,
followed by the [retry policy](#builder-retry-policy)'s cross-model stronger attempt when configured.
No role other than the Resolver escalates onto GPT-6 Astra.

The Planner has one stronger attempt of its own (`autocode_planner_escalation`, owner
decisions 2026-10-23 and 2026-12-03). In an adaptive run, when the Plan Reviewer's first challenge
in a planning cycle has a blocking concern, `revise_plan` climbs once to Claude Fable 5.2 Medium on
the built-in Claude Code subscription provider (when a second vendor reviews the plan), or on
OpenCode to Claude Opus 5.5 High or GPT-6 Sol High when the Plan Reviewer is outside that family. Only
a blocking concern counts: schema errors, silences and output caps go through report repair
and recovery as before. A target is used only when it outranks the Planner's current model, the
run's provider serves it, the saved accounts permit it and it is outside the Plan
Reviewer's family; otherwise the Planner stays. The climb is a `reasoning_escalations` row
with trigger `plan_sent_back`, the Planner's session is rotated, and the route stays climbed
for the rest of the run, so a run climbs at most once. If the stronger revision is still blocked,
the diff-locked final review returns any open user decisions as blocking questions.

Two scripted scenarios check these rows end to end, through `autocode --status --json`
([catalog](../scenarios/README.md#catalog)). In `escalation-converts` the Builder's stronger
attempt fixes what its ordinary attempts could not: one row, from the Builder's route to GPT-6
Sol XHigh, one attempt with its cost, `passed`, and the run completes; `escalation_outcomes`
stamps that attempt and the ordinary retry before it `passed` too. In `escalation-ladder-end`
that attempt fails too: the row reads `paused`, as both stamps do, and the run ends with
AutoCode's recorded could-not-finish outcome, its reason carrying the stuck-stage Investigator's
diagnosis. `scenarios/test_escalation.py` also checks that a `--builder-strong-model` the tool does not
list refuses the new run before any model call.

The Resolver runs on a route of its own, `resolver`. It starts as a copy of the `task_planner`
route, which the per-task Planner (`plan_task`) runs on; `autocode models` lists that
route as "Resolver and per-task Planner (`--task-planner-model`)". The Resolver's route is
created the first time a Resolver stage runs, or by `--resolver-model`. Which flag sets it:

- On an OpenCode-engine run (the default), `--resolver-model` and
  `--resolver-reasoning-effort` set the Resolver's route alone. `--task-planner-model` and
  `--task-planner-reasoning-effort` set the per-task Planner's route, and reach the Resolver
  only while its route has not been created yet.
- A Codex-engine run (`--engine codex`), and a saved run without joint planning, ignore
  `--resolver-model` and `--resolver-reasoning-effort`: the Resolver starts from the
  `task_planner` route that `--task-planner-model` and `--task-planner-reasoning-effort` set.

Only the Resolver's route climbs the Astra ladder. The per-task Planner keeps its
configured effort however often its reports are rejected, so a Resolver route copied
from the `task_planner` route later starts at the configured effort, not a climbed one. A run
saved before this was fixed kept the Astra ladder under `task_planner` in `route_ladders`; it
is read as the Resolver's ladder, and the saved state is not rewritten. A climb is not
a settings change for the recovery packet the Resolver works from: the climbed attempt
is held or admitted by that packet's causal-progress check, as the attempt before it was.

The Design Reviewer uses the Plan Reviewer's model on a route of its own (`architect`),
with effort capped at medium. A run without a Plan Reviewer route falls back to the
Resolver's. Every task, whatever its kind, otherwise takes the stages above (#3010).

Other engines keep their own defaults, set where each engine is configured:

| Engine or provider | Defaults |
| --- | --- |
| `--engine codex` | `gpt-5.6-terra` for the Builder; `gpt-5.6-sol` for the Resolver, Tester and Completion Reviewer (`DEFAULT_ROLE_MODELS` in `tools/autocode_configure.py`); with `--joint-planning`, Requirements and the Planner take the Resolver's model and a new Plan Reviewer takes `gpt-6-astra`, or `gpt-5.6-sol` when the Planner runs `gpt-6-astra` (`CODEX_PLAN_REVIEWER_MODELS`) |
| `--engine claude` (or `--provider claude`) | The owner's defaults (2026-12-02, 2026-12-03): `claude-opus-5-5` for Requirements (`medium`), the Planner (`high`) and the Resolver and per-task Planner (`high`); `claude-sonnet-5-5` for the Builder (`medium`). With Codex signed in, `gpt-6.2-astra` on Codex runs the Plan Reviewer (`high`) and `gpt-6.2-sol` runs the Tester (`medium`) and Completion Reviewer (`high`) ([checks by a second vendor](#checks-by-a-second-vendor)), and a blocked draft moves `revise_plan` to `claude-fable-5-2` (`medium`); then Gemini 4 Neon on a signed-in Antigravity CLI, then Gemini CLI; with neither, `claude-fable-5-2` reviews the plan, so no model reviews its own plan, and `claude-opus-5-5` tests and completes, at the same levels (`tools/providers/claude.py`, [Claude Code provider](providers.md#claude-code-provider)) |
| `--provider kilocode` | `openai/gpt-5.6-terra` for the Builder, `zai-coding-plan/glm-5.3` for the Planner, `openai/gpt-5.6-sol` for every other role (`tools/providers/configs/kilocode.toml`) |
| a user-level provider | whatever its `~/.config/autocode/providers/<name>.toml` `[roles]` specify |

Autocode advances exactly one rung after durable evidence that the current role
struggled: an invalid completed response after report repair is exhausted, an
operator-abandoned uncertain response, a Builder batch with no source progress, or
failed validation routed back for implementation or revalidation. The next request
uses the stronger rung and a fresh role session. Autocode does not silently replay
the failed request, advances at most once for the same failed iteration, and never
overwrites an explicit custom model/provider route. Under a [money cap](execution.md#money-cap)
that request is priced before it launches, from the role's last attempt's tokens at the
climbed route's rate; when that projection would take the spend past the cap, the run
pauses `PAUSED_COST_LIMIT`, naming the rung and the arithmetic, instead of launching it.
Under an [active-time budget you set](execution.md#timeouts-and-watchdog) it is timed the same
way, from the role's last attempt's duration, and pauses `PAUSED_TIME_LIMIT` instead. A Builder
climb is also timed against a [milestone budget you set](execution.md#milestone-checkpoints-and-acceptance),
and pauses `PAUSED_MILESTONE_BUDGET` when it would take the milestone past that budget.

> **Note on role names.** The flags are named after the job: `--task-planner-model`
> (the per-task Planner, and the route the Resolver starts from; see above),
> `--builder-model` (Builder), `--tester-model` (Tester). The older code-name
> spellings (`--astra-model`, `--terra-model`, `--sol-model`, `--glm-model`) still work as
> aliases. Neither is a model choice: `--builder-model zai-coding-plan/glm-5.3` selects the
> model used for the Builder role.

### Checks by a second vendor

One account is enough. A model never checks its own work: on Claude Code alone the
Claude models check each other (for example Opus reviews Sonnet's build), and on Codex
alone the GPT models do. Checks are stronger when a second vendor makes them, and there
are three ways to get that:

- **Sign in to a second vendor's tool; AutoCode uses it by itself.** A new run on Claude
  Code, Codex, Antigravity CLI or Gemini CLI with another of them also signed in runs its Plan
  Reviewer, Tester and Completion Reviewer on the other tool, with that tool's default
  model for each (Fable and Opus on Claude Code; `gpt-6.2-astra` for the Plan Reviewer and `gpt-6.2-sol` for the Tester and Completion Reviewer on Codex;
  on Antigravity CLI the strongest Gemini model your account lists, such as `gemini-4-neon`;
  on Gemini CLI the newest Pro your Google account lists, `gemini-2.5-pro` when it lists no
  newer one). A second tool never takes a final review with a model older than the one it
  builds with itself: while your account's newest Pro is behind Gemini CLI's own
  `gemini-3.5-flash`, only the Tester moves to it, and the Plan Reviewer and Completion
  Reviewer stay on the run's own tool (the run's one line and its `second_vendor` setting say
  so, as `own`). A Claude Code run takes Codex, then Antigravity CLI, then Gemini CLI (owner
  decisions 2026-12-02, 2026-12-03: GPT-6.2 Astra reviews the plan and GPT-6.2 Sol tests and completes, and without a ChatGPT login Gemini 4 Neon); an
  Antigravity CLI or Gemini CLI run takes Claude Code, then Codex; a Codex run takes Claude Code,
  then Antigravity CLI, then Gemini CLI. Codex
  checks through its bundled [provider config](providers.md#codex-for-one-role), so it needs
  a ChatGPT login and Codex CLI 0.160.0 or newer. The run says so
  in one line when it starts (`Checks by a second vendor: Gemini CLI runs the Tester
  (gemini-2.5-pro), …`) and keeps the decision in its settings (`second_vendor`: the tool,
  the stages it took and why). A stage you chose a model for (a `--ROLE-model` or
  `--ROLE-provider` flag, or a saved [stage choice](#choosing-each-stages-model)) keeps it,
  and `--role-transport`, `--single-model` or a replay keeps every stage where it was. When
  the second tool is installed but cannot sign in (an expired sign-in, a Workspace account
  without `GOOGLE_CLOUD_PROJECT`), the run says why and keeps its own vendor. `autocode setup`
  says which tool will check new runs. `AUTOCODE_SECOND_VENDOR=off` in the environment keeps
  every run on its own tool on that machine (AutoCode's test suites set it).

- **OpenCode or Kilo with two vendors' accounts**, for example a ChatGPT login and a Z.ai
  or Anthropic key. Each checker then runs on another family than what it checks, as in
  the defaults above. A run that names no backend takes OpenCode when neither Claude Code
  nor Codex is signed in (`autocode connections list --new-runs` and `autocode setup` say which).
- **Claude Code with chosen stages on Antigravity CLI, Gemini CLI or Codex**:
  `autocode "…" --engine claude --role-transport tester=agy --tester-model gemini-4-neon`
  ([Antigravity CLI provider](providers.md#antigravity-cli-provider)),
  `--role-transport tester=gemini --tester-model gemini-2.5-pro`
  ([Gemini CLI provider](providers.md#gemini-cli-provider)), or
  `--role-transport tester=codex --tester-model gpt-5.6-sol`
  ([Codex for one role](providers.md#codex-for-one-role)).
- **Claude Code with one stage on a Kilo account**:
  `autocode "…" --engine claude --role-transport tester=kilocode --tester-model MODEL`,
  with `MODEL` from `autocode models --provider kilocode`
  ([a different tool for one role](providers.md#a-different-tool-for-one-role)).

With both Claude Code and Codex signed in, a run on either one has its checks made by
the other, as above. `autocode setup` says which tool checks new runs.

## Choosing each stage's model

You choose the model and reasoning level of each stage once, and every new task uses them
(owner decision 2026-10-30). `autocode setup` offers this right after connecting your
accounts; `autocode stages choose` asks again whenever you want to change them, and
`autocode stages` lists what each stage runs now. For each stage it says what the stage does,
gives advice on what suits it, and lists the models your backend offers with the reasoning
levels each model takes:

| Stage | What it does | What suits it |
| --- | --- | --- |
| Requirements | Turns your idea into requirements; asks you only about real ambiguity | A capable all-round model at medium |
| Planner | Drafts the plan and revises it after review | A capable model at high |
| Plan Reviewer | Challenges the plan and makes the final planning call; its model also runs the Design Reviewer | Your strongest judge at high, never the Planner's model |
| Builder | Writes the code for one task; several run in parallel | A fast, cheaper model at medium |
| Tester | Checks each Builder's work and proves its tests fail without the change; its model also writes the acceptance tests | A strong model at high, never the Builder's |
| Completion Reviewer | Decides whether the task is done or goes back for more work | A strong judge at medium, never the Builder's model |
| Resolver and per-task Planner | Steps in when a stage stops progressing; plans each task's steps | Your strongest model at high |

The workflow jobs have no list of their own: each starts from the stage that names it. The
Design Reviewer takes the Plan Reviewer's model at a capped level; the acceptance tests run on
the Tester's. A Plan Reviewer level you did not choose runs one rung lower on a
small, clear task ([adaptive planning](adaptive-planning.md)); a level you chose is kept.

The models come from your backend: for OpenCode and Kilo, the models your connected accounts
serve, with the reasoning levels and family their own listing declares (a model that cannot
call tools is left out); for Claude Code, Haiku, Sonnet and Opus; for Codex, the GPT models
AutoCode runs on it. A configured command provider without declared account routes offers the
models in its own configured list; AutoCode leaves account and billing details unknown, and the
provider checks the selected model again before launch. A model the stage's checker or producer
already runs is shown as not available, with the reason, because a checker never grades its own model's work
([independence](#default-models)); on Claude Code and Codex two different models of that
vendor may check each other. No price is read.

The choices are kept in `~/.config/autocode/stages.toml`, one table per backend, so switching
backends uses that backend's own choices. Each new task reads them before it begins, as if you
had typed that stage's `--ROLE-model` and `--ROLE-reasoning-effort` flags, and prints
`Stage choices from …` naming the stages it took. A flag on the command line and the project's
own `.autocode/config.toml` still win for that run; `--single-model` takes no saved choice, and
a shared `--reasoning-effort` keeps the saved levels out. A task already running keeps the
routes it started with. A stage you have not chosen keeps its default, or the route automatic
selection picks for it (below). `autocode stages set STAGE --model MODEL --effort LEVEL` and
`autocode stages reset [STAGE]` change one stage without asking. To move a stage and the stages
that check it to new models at once, where every single change would be refused, name each in one
command: `autocode stages set --stage builder MODEL LEVEL --stage tester MODEL LEVEL` checks every
pick against the others as they will all stand and saves all of them, or none (#3312).

A saved level differs from a typed one in one way: for the three review stages it is a ceiling
([reasoning effort](#reasoning-effort)). Every other stage runs at the level you saved.

### Which models AutoCode may use

An account can serve hundreds of models: a gateway lists about 500. So before the stages, setup
and `autocode stages choose` ask which models AutoCode may use on the backend at all (owner
request 2026-11-17). They number only the suggested models: the free shortlist that measuring
also starts from ([ranking your own models](#ranking-your-own-models-by-measurement)), plus every
model a stage runs now, so taking the suggestion moves no stage. Enter keeps the marked ones,
`list` prints every model with the reason it is or is not suggested, any model your accounts serve
may be named, and `all` keeps every model. List them in the order you prefer: that order decides
which allowed model a stage moves to. `autocode stages models` shows the list,
`autocode stages models --allow MODEL --allow MODEL` sets it without asking, and `--allow-all`
removes it.

The list is kept per backend in `stages.toml`, as one `[allowed]` table:

```toml
[allowed]
kilocode = ["anthropic/claude-sonnet-4-5", "openai/gpt-5.6-sol"]
```

With a list, everything that picks a model on that backend picks only from it:

- every stage list offers only those models, and a stage choice outside them is refused;
- measuring a stage ticks and offers only those models;
- automatic selection chooses among them, and a fallback after a model stops
  ([quota](#when-a-roles-quota-runs-out)) stays inside the list the run started with;
- no escalation climbs to a model outside them. A reasoning-level climb stays on the same model. The
  Builder's stronger attempt is not made when it needs a model you left out, and the retry-limit
  pause says so ([Builder retry policy](#builder-retry-policy)).

When you set a list, a stage whose choice or default falls outside it moves to the first model in
your order that it may run beside the others, at the level nearest its default, and is saved as
its choice. A default stage that checks it moves too when they would clash: allowing only Sonnet
and Opus on Claude Code gives the Builder Sonnet and moves the Tester to Opus. A stage you chose
inside the list never moves, and a list that leaves a stage no model it may run is refused with
nothing saved. A model you type for one run (`--builder-model`, `--builder-strong-model`) still
runs, as a typed flag always does; `--single-model` ignores the list.

### Changing a new chat's models

A client can show a chat that has not started the model and level each stage will run, and let the
person change them for that chat alone (owner request 2026-11-11):

```sh
autocode stages list --chat-stage builder claude-sonnet-5-5 high   # what a new chat runs with that Builder
autocode stages list -- --builder-model zai-coding-plan/glm-5.3     # include new-run model flags without saving
```

When a workspace sets explicit stage models or levels in `.autocode/config.toml` or `pyproject.toml`,
or new-run model/engine/provider options follow `--`, `stages list` resolves them into `configured`
(`(project)` or `(settings)`) without altering your saved Stage models (`stages.toml`). Each
`--chat-stage STAGE MODEL EFFORT` is checked as `autocode stages set` checks a saved choice (a
model the backend offers, a level it takes, a checker never sharing its producer's model, judged
against the chat's other effective stages) and saved nowhere: other new tasks keep the saved choices.
When `single-model` fixes every stage, `stages list` marks chat stage choices fixed (`chat.changeable: false`)
and refuses `--chat-stage` unless a role model flag overrides it. The list marks per-chat picks
`(this chat)` and, with `--json`, names `chat.start_args`, the stage flags
(`--builder-model claude-sonnet-5-5 --builder-reasoning-effort high`) the chat's run starts with. They
are typed flags, so the start checks them again, the level is exact, and the saved or configured choice
for that stage is not taken; every other stage takes its configured setting, saved choice, or default as usual.

### Changing a started run's models

A task already running keeps its routes, so `autocode stages` reaches only new tasks. To change
what one stage runs in a started run (owner request 2026-11-10), change it between stages:

```sh
autocode stages list --run-dir RUN          # the model and level each stage of RUN runs now
autocode --run-dir RUN --stage-model builder gpt-6-astra high
```

`stages list --run-dir` shows the run's own route for each stage, the models its backend offers,
and, as in the new-task list, marks a model the stage's checker or producer already runs as not
available. `--stage-model STAGE MODEL EFFORT` saves one stage's route on the run; `EFFORT` is a
level the model takes, or `default` for its own. It is refused while a stage is working (the run
is `RUNNING` or a stage attempt is open: pause it, or wait until it asks you something), and for
anything a launch would refuse: a model in another engine's format or not listed, a level the
model does not declare, or a checker sharing its producer's model. An accepted change is recorded
under the status view's `route_assignments` with `via: stage_models`, the route's `origin` becomes
`user_explicit`, and the stage's session is dropped, so its next launch runs the new model fresh.
The level you name is exact, like a typed flag. It answers nothing and launches nothing; the run
stays where it was. The status view's `stage_models` says whether a change can be saved now
([Stage choices for clients](task-run.md#stage-choices-for-clients)).

A stage can also move to another signed-in tool (#4445), for example to follow new default stage
models in a run that started on Kilo:

```sh
autocode --run-dir RUN --stage-model builder claude:claude-sonnet-5-5 medium \
                       --stage-model tester codex:gpt-6.2-sol high
```

On a run on the facade engine (any provider, or Claude Code), `stages list --run-dir` lists each
other installed tool's models after the stage's own: an option's `tool` names its tool, and its
`model` is what `MODEL` takes, bare on the tool the stage runs on now and `TOOL:MODEL` on any other.
The view's `tools` lists those tools, each with a `stop` when it could not list its models, and
each stage's `tool` names the one it runs on now. `TOOL:MODEL` saves the binding `--role-transport`
would save at launch, after the same checks: the tool's sign-in, its listing and billing route for
the model, and every independence rule. The assignment records the move as its `tool`, and every
other stage keeps its tool. `TOOL:MODEL` naming a facade run's own tool moves a stage back. A Codex
run can move a stage already bound to another tool; native Codex stages keep their own tool. This also
lets a quota-stopped external stage continue on a different connected tool without losing its recovery
evidence.

## Choosing models automatically

New CLI and `TaskRun.start` runs choose models automatically from the selected tool's
connected accounts for every stage you have not [chosen yourself](#choosing-each-stages-model).
No model flags or pinned profile are needed. One tool serves the
run by default; explicit per-role tool bindings and model/effort flags still win.
A fully pinned profile keeps its existing preflight and recovery policy because there
is no automatic choice to make. `--single-model` keeps its explicit same-model policy. Saved runs retain their routes
and permitted alternatives without discovering new accounts.

Use `--no-auto-select` to retain fixed defaults. If discovery is unavailable or cannot
field independent checkers, the default launch prints the reason and tries the fixed
routes under the normal catalogue, billing and independence guards. Explicit
`--auto-select` instead refuses before spending. Preview the choices and exclusions
with `autocode models --selection --provider NAME`; this reads local listings only, and
keeps the stages you chose as a run does, each marked `kept`.

Selection also needs the installed OpenCode version to have a row in the
[conformance matrix](providers.md#conformance-matrix) whose result allows ordinary runs
(`known-good` or `accepted-for-ordinary-runs`, #2060). On any other version the default
launch prints why and uses the fixed routes, and `--auto-select` refuses. `autocode doctor`
shows the installed version's row; a new version qualifies once
`tools/provider_conformance.py` has passed on it and its row is added.

### Measured suggestions, in shadow

Each new run also records what its own past runs would suggest for each stage, beside the route it
runs, as `settings.route_suggestion` (#4251). It changes no route: this is how the restart of
automatic choice from measured outcomes (#2049) is judged before any run may take a suggestion.

The suggestion reads `autocode usage scoreboard` over the project's ledger
([How each model did at each job](cost-reporting.md#how-each-model-did-at-each-job)) for the run's
own backend, and each stage's record says what ran, what would be suggested and why:

- **Your choice is kept.** A stage a flag, the project's file, Stage models, this conversation or
  `--single-model` named gets no suggestion.
- **Only the Builder and the Planner are judged**, because only their work is seen being sent back by a
  later stage. The checking stages and the others say they are not judged.
- **Enough evidence, beyond chance.** The running route and the candidate each need 8 counted attempts,
  and the candidate's 95% range must sit wholly above the running route's.
- **Independence holds.** A suggestion its checker would share a family with is recorded as blocked.
- **No checker weaker than the work it checks.** AutoCode has no answer yet for how models compare across
  a vendor or a tier, so a suggestion stands only when it moves to a model of the same family that the
  price table does not price above the running one. Any other is recorded as blocked, with the reason.

`autocode stages auto off` turns it off and a new run then records nothing; `autocode stages auto shadow`
turns it back on, and `AUTOCODE_AUTO_CHOICE=off|shadow` wins over the saved switch. A ledger that cannot be
read is recorded as unavailable and never stops a launch.

On 208 saved runs the rules held, and nothing was suggested: every run had used one route per stage, so
there was no second route to compare ([the replay](bugs/2026-11-28-route-suggestion-backtest.md),
`tools/autocode_route_backtest.py`).

### Ranking your own models by measurement

Automatic selection ranks only the models it has evidence for. Until now that was the shipped
qualification table, so an account whose models are not in it got no ranked choice
([#3630](https://github.com/charlieanna/autocode/issues/3630)). AutoCode can now keep a measured
ranking of your own models, in `~/.config/autocode/measured-routes.json` beside `stages.toml`.
Selection, the quota fallback and `autocode models --selection` all read it from that one place:

- once a stage has been measured, only the models that qualified are chosen automatically, best
  first, each at the lowest level that qualified, and a quota stop moves only among them;
- when none qualified, AutoCode does not fall back to a model nobody measured: you choose the
  stage's model yourself (you can always name any model for a stage);
- for a stage nobody has measured, the shipped table applies as before.

The parts in place are the free shortlist (`autocode_model_shortlist`: what to suggest measuring,
read from the tool's own listing with no model call), the Requirements requests and their
mechanical grader (`autocode_requirements_probe`, run against the small project in
`tools/fixtures/requirements_probe`) and the recorded ranking (`autocode_measured_routes`). A model
qualifies for Requirements when it has run all nine requests and passed at least six. To measure models yourself, name each with the level to run it at:

```sh
autocode probe --measure zai-coding-plan/glm-5.3 low --measure openai/gpt-6.1-sol medium
autocode probe --measure zai-coding-plan/glm-5.3 low --measure openai/gpt-6.1-sol medium --max-cost-usd 5
```

The first prints what it can cost and runs nothing. The second runs it: each request is a
spec-first task on a fresh copy of the bundled project that stops as soon as Requirements has
answered, so nothing is planned or built, and each run's own money cap is what the probe has left.
A model runs the three quick requests first and the other six only when it passes them. A report
the runner had to send back for repair counts against the model.

The Planner has its own probe (`autocode_planner_probe`): seven requests on the same project, from
a one-line bug fix to a feature across several outputs, a cache design and a request that forbids
editing a test file. Each runs to plan approval, which the probe never gives, and the plan is graded
from what the run shows: the first report accepted, the Plan Reviewer's approval within two rounds,
the files the request needs changed and none it forbids, a test for every criterion, a small plan
for a small fix, and the run finished within 30 minutes. The Plan Reviewer is the measuring
instrument, so you name it, and a candidate of its family gets the next one you name:

```sh
autocode probe --stage planner --measure openai/gpt-6.1-sol high --measure anthropic/claude-opus-5-5 medium \
  --checker anthropic/claude-opus-5-5 high --checker openai/gpt-6.1-sol high \
  --requirements zai-coding-plan/glm-5.3 low --max-cost-usd 30
```

A Planner qualifies when it has run all seven requests and passed at least five. Every request but
the first runs on a copy whose unrelated failing test is fixed, so a Planner is not asked about a
failure the request never mentioned. Whether a plan's approach is right still needs reading; the
Plan Reviewer's approval stands in for it.

The Plan Reviewer's probe (`autocode_plan_reviewer_probe`) measures reviewers on plans with a known
answer. A Planner you name writes each of the seven requests' plans once, in a run brought to plan
approval. Every candidate then reviews that plan in the same run, as written and with one flaw
planted: the forbidden test file added to every milestone, the fix moved into the test it should
make pass, a criterion verified by reading the code instead of a test, or a sentence of approach
that goes against the request (a None where the request asks for 0.0, a shorter cache lifetime
instead of noticing the change, the currency symbol on one line of three, a crash kept). The flaws
are planted in the plan's structure, never by rewording the Planner's text, so they fit whatever
plan it writes. Each review is one advance under a planning call cap one above the calls made so
far, so the run stops right after it, before any revision. A reviewer passes a request when it
approves the plan as written, blocks the flawed one, and gives each verdict within ten minutes with
no report repair; the verdicts come from the status view's `plan_review`. Whether a block names the
planted flaw is recorded but does not decide the pass. Candidates of the Planner's family are not
measured, since that would be the family judging its own work:

```sh
autocode probe --stage plan_reviewer --measure zai-coding-plan/glm-5.3 low \
  --measure anthropic/claude-opus-5-5 medium --planner openai/gpt-6.1-sol high \
  --requirements zai-coding-plan/glm-5.3 low --max-cost-usd 15
```

A request whose plan never reaches approval is listed as skipped, and no reviewer qualifies from
that probe, since none has reviewed every plan. Every candidate shares the run's tool (`--engine`,
`--provider`): a model reached through another tool is measured in a probe of its own.

The Builder's probe (`autocode_builder_probe`) measures Builders by whether their work passes tests
written in advance that the run never sees. Five small tasks on the same project: an exact bug fix,
"fix the failing test" (without editing the test file), a `--json` option with exact keys, comments,
blank lines and a numbered error for malformed lines, and noticing a changed orders file instead of
serving the cache. Each runs as an ordinary task to its end with only the Builder set to the
candidate. The Planner you name plans it, and one checker you name, of another family than both the
candidate and the Planner, reviews the plan and tests and completes the work; all three routes are
pinned, so nothing escalates to a stronger model mid-run. The probe confirms Requirements'
understanding and approves the plan on its exact token itself: the throwaway copy of the bundled
project is the only thing it approves, and running the probe with a cap is your approval of that.
When the run stops, the held-back tests and the project's own tests run on what it left. A Builder
passes a task when the run completed, both sets of tests pass, no forbidden file changed and its own
attempts took at most 30 minutes; the number of attempts the checker sent back is recorded and shown,
not graded. A Builder qualifies when it has run all five and passed at least four:

```sh
autocode probe --stage builder --measure zai-coding-plan/glm-5.3 high --measure openai/gpt-6.1-sol medium \
  --planner openai/gpt-6.1-sol high --checker anthropic/claude-opus-5-5 medium \
  --requirements zai-coding-plan/glm-5.3 low --max-cost-usd 40
```

The Tester's and the Completion Reviewer's probes (`autocode_check_probe`) measure checkers on
changes with a known answer. Every other stage of each run is the bundled scripted tool
(`probe_script`), which calls no model: Requirements and the Planner write the same greeting plan every
time, and the Builder writes the files the probe gives it. Of five requests one is sound; in the
other four the first build has one flaw the plan forbids in its own words (an empty name greeted, a
second name ignored, the usage line on stdout, exit 1 for a usage error), with its tests changed so they
still pass, and the build after it is sound. The checking stage not being measured is scripted as
lenient, so each probe sees only its own stage's judgment. A checker passes a request when the run
completed, it sent the flawed build back, it never sent the sound one back, the files the run left pass
the plan's own tests and its own time stayed within 20 minutes. It qualifies when it has run all five
and passed at least four. Only the measured stage spends money, so no `--planner`, `--checker` or
`--requirements` applies; the probe needs OpenCode or Kilo, since the scripted stages run as a tool
of their own:

```sh
autocode probe --stage tester --measure zai-coding-plan/glm-5.3 high --measure openai/gpt-6.1-sol medium \
  --max-cost-usd 10
autocode probe --stage completion --measure anthropic/claude-opus-5-5 medium --max-cost-usd 10
```

OpenCode and Kilo reasoning variants come from their local verbose model listings.
An unsupported qualified level is omitted so the model uses its default. When older
tools cannot report variants, the recorded qualification level is used. Preflight
proves each distinct model/effort on its actual tool within the run's time/cost cap;
receipts survive resume. Recovery checks independence against the current saved routes, including explicit
assignments and catalogue substitutions. It stays within the saved connected accounts, and
exhaustion asks for intervention. A model a flag pinned (`--builder-model`, and the other per-role
flags) is never switched on its own: its stop asks, as before automatic selection. A stuck-run Investigator reuses an independent saved
reviewer route and its supported level; it cannot silently use a fixed paid-gateway
default. Explicit `--investigator-model` remains an override. A newly connected account
is never silently added.

The rules the choice keeps:

- **A minimum standard per role.** A model is only ever chosen for a role when the
  dated qualification table (`tools/autocode_route_qualification.json`) lists it for
  that role, with the evidence that admitted it: AutoCode's own runs qualify a model,
  and a public benchmark admits it only provisionally until such a run confirms it.
  The table changes by pull request, like the price table it is priced from. A model
  not in the table is never chosen automatically, however cheap. After a live run proves
  a route, `tools/qualify_routes.py --run-dir RUN --scenario NAME --profile PROFILE`
  merges that run into the table, refusing anything that did not declare
  `--evidence-provenance live` and finish `TASK_COMPLETE`; it launches no model.
  Each merge also appends a `runs` record to the entry: the date, run, scenario and
  profile, the role's accepted attempts on that route, and their minutes and cost
  (null when an attempt did not record one). `autocode models --selection` shows each
  listed entry's evidence, such as `provisional: no AutoCode run yet` or
  the number/date of recorded runs (#2059). Historical `minutes`, `cost_usd` and
  `attempts` cover only accepted attempts on that role/model; their display labels
  the scope, excluded failed/repair amounts and known-run denominator. New records
  additionally carry versioned `attempt_accounting` for all attempts on that role/model,
  including rejected, timed-out, interrupted and report-only work. Duration is summed
  recorded active time, not task wall time. Provider-reported and historical-estimated
  amounts stay separate, with known subtotals and coverage; missing/uncertain usage
  is not zero. Native shared receipts retain the existing accounting attribution.
  New attempts also freeze bounded `execution_identity` at launch: role slot,
  engine/tool, exact model, effective effort and runner commit when known.
  Public accounting carries those facts; qualification records group them under
  `execution_evidence` with known/unknown attempt counts. They are not reconstructed
  from later settings. Billing classification is recorded only for the exact saved
  selected model/tool, with its basis; a permitted account pool is not proof of the
  account charged. Direct connections record configured endpoint origin, protocol,
  provider key slot and SHA-256, keeping tenant paths and credentials out of public
  evidence. Other backends' endpoints remain unknown when not recorded. Blank/null
  effort preserves the provider-default convention; a modified or unknown runner
  commit is not a complete code-byte fingerprint. These records do not establish
  cross-endpoint compatibility, an external benchmark verdict or comparative merit.
  Legacy and all-attempt cohorts are not pooled. None of these role measurements is
  a whole-task cost per accepted fix, an invoice or new comparative qualification.
  Rejected/repair-only attempts still do not qualify a route, and no historical
  record is silently backfilled. Provisional entries stay selectable (owner decision, 2026-10-26) until benchmark runs
  have filled these records.
- **Within a role's qualified models, the cheapest route wins.** A subscription route
  counts as cheaper than any pay-per-token one, then the price-table cost orders them,
  and a route whose access is already proven beats one that would need a probe. The
  checkers are never downgraded to save money: they start on their cheapest *qualified*
  model, and only a failure ever moves a role up. A role whose table entries carry a
  `preference` is ordered by it first: the Plan Reviewer is GPT-6 Sol when the ChatGPT
  login is connected, then Claude Opus, and MiMo is not used for review (owner decision,
  2026-10-20: MiMo spent 32-45k reasoning tokens and up to 15 minutes per plan review).
  With neither connected, the run stops before any work and offers those two logins.
  A model the table marks `excluded` for a role is never chosen for it, even when a profile
  pinned it and a live run completed on it; `tools/qualify_routes.py` names the exclusion
  instead of adding an entry, so the Plan Reviewer's MiMo v2.6 Pro exclusion is that record.
  The Builder likewise prefers GPT-6 Luna at medium effort (owner decision, 2026-10-21), then GPT-6 Sol, then MiMo v2.6
  Flash, then Claude Opus, then the cheapest of GLM 5.3, MiMo v2.6 Pro and DeepSeek (owner
  decision, 2026-10-20: on ladder-07 a Luna Builder took 36-66 s and a Sol Builder 66 s
  against MiMo v2.6 Pro's 404-474 s, and the whole task 16-35 min against 34-46 min). A
  small task's first Builder attempt still runs at low effort (`autocode_light_builder`).
  Because a checker never grades its own family, an OpenAI Builder is checked by GLM as
  Tester and Completion Reviewer; when only GPT models could check an OpenAI build, MiMo
  Flash builds instead. The Completion Reviewer prefers GPT-6 Sol only when no GPT model
  built. Requirements, Planner and Tester stay on the cheapest qualified models.
- **Independence is never lowered quietly.** Every producer and checker pair stays on
  different model families (`tools/autocode_verifier_independence.py`); when the
  connected accounts cannot provide that, the run stops before any work and says what
  is missing in account terms ("connect a second model family"), never by suggesting
  `--single-model`. GLM, MiMo, Claude and OpenAI's GPT models are each one family, and so are
  Gemini, Kimi, Grok, Qwen, DeepSeek, Llama, Mistral and MiniMax models
  (`autocode_model_identity.FAMILIES`, owner request 2026-11-16), so no
  Claude model checks another Claude model's work, and no GPT model another GPT model's
  (Luna's build is never tested by Sol), on Kilo, OpenCode or a custom provider (owner
  decision, 2026-10-20). The built-in Claude Code and Codex engines reach only their own
  vendor's models, so there different models of that vendor check each other (for example
  Sonnet's work is reviewed by Opus); a model never checks itself.
- **No invented reasoning levels.** A route gets a reasoning level only when the model
  advertises it; otherwise the model uses its own default.
- **Explicit choices win.** `--<role>-model`, `--provider`, `--role-transport` and
  `--single-model` constrain or replace the automatic choice, and saved runs keep the
  routes they were started with.

The choice is one deterministic function from the discovered candidates and the
accounts you allow to one route per role, or a stop that names what is missing. Each
chosen route is recorded with its origin (`auto_selected`) in the route record the
status view shows. `autocode models --selection` shows the whole reasoning: the
logins the tool reports, the route chosen for each role with its cost, and why every
other qualified model lost (not connected on any login, outside the models you allow,
a preferred or cheaper qualified route won, or it would check its own family's work).
A stage you chose in Stage models or the project's file is not automatic selection's:
it is shown as `kept`, and the view ends by naming those stages and where each was set.
`autocode models`, `autocode doctor` and `autocode connections list --routes` read the
same choices, so each names the routes the next run takes.

Before the first stage, the [model-access preflight](#when-a-model-is-not-in-your-plans)
probes exactly the chosen routes that are still unproven, one tiny call each at the
role's own reasoning level, within the run's cost cap — including built-in OpenCode
routes, which saved-run probes never touched. On OpenCode and Kilo a probe runs as a bare
agent with no tools and a one-line system prompt, a few hundred input tokens instead of the
coding agent's ~18k. The Resolver's own model (usually GPT-6 Astra) is probed only before the
first stage that runs it, since most runs never need a Resolver (#1744).

## Builder retry policy

New standard-workflow runs use a persisted Builder retry policy per approved milestone:
the configured Builder gets one ordinary retry, then one stronger attempt
(default `openai/gpt-6-sol` at `xhigh` reasoning, not Astra), then a safety pause. Set
`--builder-strong-model MODEL` when creating a run to select a different model.
A `--single-model` run keeps the stronger attempt and its checkers on the selected
model, changing reasoning effort rather than changing the model.
A tool registered with a TOML file can name its own stronger model, and the model its
checkers move to, in a `[builder_retry]` table
([Providers](providers.md#builder-retry-on-a-tool)); `--builder-strong-model` still wins.
The built-in claude provider declares Opus for a Sonnet Builder, with Fable checking that attempt.
When the run's provider config lists its models (`models = [...]`) and the strong model is
not among them, the run gets no stronger attempt: the Builder gets one more ordinary retry in its
place, then pauses, and `--builder-strong-model` (or `[builder_retry]`) must name one of the
listed models.
A new run whose provider lists its models (`autocode models`: OpenCode, the claude provider, or a tool
with `models` or `models_command`) checks the stronger attempt against that list, the one it reads for
its routes, before any model call. The attempt needs the strong model and, when a Tester or
Completion Reviewer the attempt would move (see below: not pinned, not on a custom provider) runs
that model or its GLM or MiMo family, the checker model it moves to. When the list lacks either, the
run has no stronger attempt: the Builder gets one more ordinary retry in its place, then pauses with
a stop reason that names the missing model (saved as `not_offered` in the run's `builder_retry`
settings). A `--builder-strong-model` that needs a model the list lacks refuses the new run instead,
so the gap shows at creation rather than as a failed launch partway through the run. A pinned or
custom-provider Builder never makes the stronger attempt, so its policy is left as it is.
A Builder failure whose cause the runner cannot tell from its evidence goes to the
Investigator to be classified before this policy charges it. A milestone may have as many
failures classified as this policy takes (its ordinary retries, the stronger attempt or the
retry in its place, the failure it pauses on, and each failure that did not count, see below),
so classifying never stops a milestone
before the policy would; the next milestone, or a later turn's new plan, starts its own.
Classifications do not count toward the run's three stuck-stage investigations
([Workflow](workflow.md)), and turning those off (`max_calls_per_run = 0`) turns
classification off too. A Builder failure nothing can classify any more (the milestone's
allowance spent, or classification off) ends the run with a recorded `could_not_finish`
outcome that names the failure, the classifications used and the cause; it is not a
question for you (`autocode_classification_recovery.conclude`).
Under a [money cap](execution.md#money-cap) the stronger attempt is priced before it launches,
from the last Builder attempt's tokens at the stronger model's rate; when that projection would take
the spend past the cap, the run pauses `PAUSED_COST_LIMIT` with the arithmetic instead of launching it.
Under an [active-time budget you set](execution.md#timeouts-and-watchdog) it is timed from the last
Builder attempt's duration, and pauses `PAUSED_TIME_LIMIT` when it would take the run past that budget,
or `PAUSED_MILESTONE_BUDGET` when it would take the milestone past a
[milestone budget you set](execution.md#milestone-checkpoints-and-acceptance).
Explicit model pins and custom providers are never overridden. Existing saved runs
without this policy retain their previous routing. Restarting/resuming cannot reset
an exhausted budget. Scope violations, approval requests and transport safety pauses
are not automatically retried by this policy.

Each charged failure is checked against the milestone's earlier ones (its evidence ledger,
`tools/autocode_evidence_ledger.py`). A failure's items are the checks that exited nonzero, the
criteria not met and the open blocking findings in the latest validation and review; its signature
is those items with the files the Builder changed.

- **A repeat**, a failure with the signature of an earlier one, has no new evidence, so it skips the
  remaining ordinary retries. It goes straight to the stronger attempt, or pauses once that is spent
  or the run has none. The stop reason then says the last failure repeated an earlier one.
- **Progress**, a failure whose earlier failing items are all resolved (each check exits 0, each
  criterion passes, each finding is closed) and that fails only on new items, does not count toward
  the limit. The Builder retries on the route it has now, and a pause stays a pause. A run that keeps
  finding new problems is still bounded by its milestone time budget, the stalled-review limit, the
  iteration limit and any money cap.
- **Anything else**, including a failure with no failing items, counts as before.

Each decision in `builder_retry_decisions` records which of these it was as `novelty` (`new`,
`repeat` or `progress`). A failure saved before the ledger existed has no signature, so the next
failure cannot count as progress.

The stronger attempt must not be checked by its own model. The rule is the cross-model
guard's (`tools/autocode_verifier_independence.py`), so its families count: when the Tester or
Completion Reviewer runs the stronger model, or another model of its GLM or MiMo family, it
moves to the policy's checker model
(`zai-coding-plan/glm-5.3` by default, or `checker_model` under `[builder_retry]`) for the
rest of that milestone (keeping its effort, or `high` for a climbed `xhigh`/`max`) and
returns to its route at the next milestone. The decision records the switch as
`checker_models`. Runs saved before this switch existed use the default checker model. Pinned and
custom-provider checkers are never moved; the cross-model guard pauses the run instead. A
new run refuses a `--builder-strong-model` that is the checker model or shares its family, since the
moved checkers would then check their own model's work. On a tool whose Builder model has
no `provider/` prefix (the built-in claude provider), a Tester or Completion Reviewer moves only
when the cross-model guard would refuse it (it runs the strong model in the tool's spelling, or
another model of its GLM or MiMo family) and the checker model is one the run already routes a
role to; one that may only spell the strong model another way (`openai/X` for `X`) cannot move.
When one cannot move, the run ends with AutoCode's recorded could-not-finish outcome before any
route changes, and the outcome's reason says why. `provider/model` names, as KiloCode uses, keep the rule above.

A parallel Builder cannot move the checkers that will check its batch. When its stronger
attempt would run on the checkers' model, it stops with `SERIAL_ESCALATION` instead
(decision `defer`) and leaves that attempt to the run. The run integrates the Builders
that finished, and the unchanged checkers validate them. The deferred milestone is never
run in parallel again. When it is next assigned, the run makes the stronger attempt
itself, serially, with the checker switch above and without a human. The retry budget
carries over from the Builder, so this is still the milestone's last attempt before the
safety pause. If every Builder in a batch defers, nothing is integrated and the run starts
on the first of them straight away. A Builder route pinned while the milestone waited is
not overridden; the run pauses instead.

An implementation attempt with no source changes is no progress, not a build candidate.
Named milestone checkpoints distinguish recorded implementation/tool
activity from independent verification; tool completions alone never verify criteria.

## Explicit model selection

Explicit `provider/model` choices use OpenCode for every role. For example:

```sh
autocode "Your rough idea" \
  --planner-model openai/gpt-5.6-sol \
  --task-planner-model zai-coding-plan/glm-5.3 \
  --builder-model openai/gpt-5.6-terra \
  --tester-model openai/gpt-6-astra
```

This overrides four routes through OpenCode; the Completion Reviewer keeps its default.
No Codex login is required for the default workflow. Bare model names for the
`task_planner` and `tester` roles are expanded to `openai/model` on OpenCode. Explicit
legacy `--engine codex` runs retain their separate Codex routing.

AutoCode accepts every well-formed model route listed by the configured provider,
including `mimo-token-plan/`, free, Flash, highspeed and newly listed models.
Model defaults and tier labels guide selection; they are not allowlists. Explicit
conversation handoff choices retain their model and reasoning effort. Visual
review also accepts an explicit model instead of requiring Astra.

Before launching an OpenAI role, AutoCode accepts either OAuth or API authentication
reported by `opencode auth list`, or explicit API environment configuration. Missing
or ambiguous authentication pauses without choosing another connection. Other
providers retain their configured connections. No credentials are copied. Actual
model entitlement is managed by the provider CLI; a listed model can still fail at
request time. Producers and their reviewers must keep independent routes.

Resuming keeps the saved engine, models and separate role sessions. Start a new run
when switching between Codex and OpenCode; their session IDs cannot be reused across
engines. Saved runs retain their original role engines and sessions; no existing run
is migrated by a later change of default.

## When a model is not in your plans

A new run first asks its provider which models your plans offer (`opencode models`).
If a role's model is not listed, the run stops before any model call and shows:

- every model your plans offer, grouped by plan, each marked **subscription** or **pay
  per token** and with its tier: **cheap worker** (plans and builds), **strong judge**
  (checks) or **Resolver tier**. A model AutoCode has no tier for says "tier unknown";
  MiMo token-plan, free and Flash routes are included.
- a replacement for each missing role. It prefers a subscription over per-token billing,
  then the tier the role wants, and never shares a model (or GLM family) with the role it
  checks or is checked by. Any listed model can be offered, including GPT-6 Astra
  for other roles and OpenAI routes authenticated with an API key.
- the flags to start the run with, for example `--tester-model openai/gpt-6-luna`.

In `--chat`, you can accept all the replacements and the run continues with them, as if
you had passed the flags. AutoCode never changes a model without you. A saved run is not
re-routed this way: resuming keeps its models, so start a new run instead.

`autocode models` shows the same list at any time and checks every role's
default route; see [CLI](cli.md). `autocode models --prices` shows what each model's
tokens cost instead: the dated price table `tools/autocode_prices.json` (updated by
pull request) and the rate each default route is priced at, or "no rate" for a model
without a row, whose cost is then unknown rather than zero. The money cap
(`--max-cost-usd`, [Money cap](execution.md#money-cap)) counts spend at these rates.

## Reasoning effort

A role runs at one reasoning effort, chosen from the variants its model declares. Kilo
and OpenCode report those variants in their local model listings; when a tool reports
none, AutoCode records the effort as unverified and the tool's own check decides. The
flags are `--reasoning-effort LEVEL` for every role and `--<role>-reasoning-effort LEVEL`
for one (`--planner-reasoning-effort`, `--task-planner-reasoning-effort`, `--builder-reasoning-effort`,
`--tester-reasoning-effort`, and the matching flag for the other jobs).

A level from your [stage choices](#choosing-each-stages-model) is a ceiling for the Tester and
the Completion Reviewer (owner decision 2026-11-05). The Plan Reviewer always runs at your level
(owner decision 2026-11-11): a short request can draft a large plan, so its review is never the
lighter one. Each launch of the Tester or Completion Reviewer decides the level on its own, from
the run's own records, and never asks you:

- On a small, clear task the review runs one level below your level, so high becomes
  medium. A task is small and clear when Requirements judged the request clear and the
  drafted plan is small: one milestone touching at most four files. Before the plan is
  sized, the brief's own size decides.
- The level one below must be one the model offers. A new run reads the levels from the
  tool's own listing once, when it starts. GLM 5.3 offers low, high and max, so a GLM review stays at high
  rather than drop two levels, and so does a model whose levels the run cannot list.
- A review that already ran for this task runs at your level: a rejected answer, a
  send-back or a second look. So does a route that climbed the effort ladder.

Each review launch records its decision on its stage record as `effort_choice`: the
level, your ceiling, the reason, and the task's clarity, brief size and plan size. The
status view's usage attempts carry it, `/details` in the terminal chat shows the level
each attempt ran at, and the live log says when a review runs below your level. A level
typed as a flag (`--tester-reasoning-effort`, `--reasoning-effort`) or given as an answer is
exact. A level the runner chose keeps its own tier: the Builder's light first attempt
(`autocode_light_builder`).

A hard plan goes the other way (owner decision 2026-11-09): the Planner and the Plan Reviewer
run one level above their level, on the same model, never another one. AutoCode decides it at
each launch from facts it checks itself, never from a model's own rating of the task:

- The draft is large: three or more milestones, or ten or more files.
- The draft touches a file the project's `sensitive-paths` names.
- The Plan Reviewer blocked the draft twice in this planning cycle (raises the next revision).
- Requirements judged the request vague. This is the only signal for the Planner's first draft,
  since no plan exists yet.

The level above must be one the model offers. A new run reads the levels of a stage choice's
model from the tool's listing when it starts, and an automatically selected route's levels from
the listing selection already read; a fixed default route (`--no-auto-select`) reads no listing.
A model already at its strongest level, or one whose levels the run does not know (Codex today,
or a fixed default route), stays where it is and the stage records why. The raise applies to your
stage choice and to the runner's default level. A level typed as a flag or given as an answer is
exact, and a route that climbed the effort ladder is left where the climb put it. The launch
records the raise as the stage's `effort_choice` (`raised`, `reason: "hard_plan"`, the `signals`
and your `saved` level); `/details` and the live log say when an attempt ran one level above
your level and why. A raise wins over a small task's lowered review, so a small plan that
touches a sensitive file is reviewed at the higher level.

An effort AutoCode derives itself — a reduced Builder tier, a climb on the effort ladder,
a single-model run — moves to the nearest declared variant and records the move as
`effort_fits`. An effort a person named never moves. When the model does not declare it,
the run pauses as `PAUSED_EFFORT_UNSUPPORTED` before the stage launches, naming the model,
the level you chose and the levels it does declare. Answer with one of those and continue:

```sh
autocode --answer effort-planner=high
autocode --resume-paused
```

The status view's `needs` carries the same question as `needs.effort` (`question_id`
`effort-ROLE`, `role`, `job`, `model`, `requested`, `declared`, `nearest`), and
`--answer` records the level you name as your own choice. A level the model does not
declare is refused with nothing saved. See [KiloCode](providers.md#kilocode).

A level you chose belongs to the model you chose it for. When a stage stops on its model
(quota, content filter and the like) and you answer `--answer route-ROLE=MODEL` with one of
the models AutoCode offered, without a level, your saved level moves to the nearest level
that model offers rather than refusing the answer (#3120): GLM 5.3 offers low, high and max,
so a saved `medium` runs at `high`. The route assignment records the move and its reason as
`effort`, and the stage's next launch records it as its `effort_choice` (`reason:
"route_answer_fit"`, with your `saved` level and the `model`). A level named with the answer
(`MODEL@LEVEL`) is exact and is still refused when the model does not offer it.

## When a role's quota runs out

A provider that reports a used-up quota, usage limit or credits stops the stage with
`PAUSED_BUDGET`, and so does a used-up daily, weekly or monthly plan limit sent as an
HTTP 429 (Z.AI's "Weekly/Monthly Limit Exhausted"); a per-minute rate limit does not.
AutoCode recognizes a spent account by what the provider reports, not by one provider's
wording: an HTTP 402, a billing error type, or a message saying the credit, balance,
funds or spending limit is used up or must be bought or topped up. So Anthropic's
"Your credit balance is too low" (an HTTP 400), OpenRouter's "Insufficient credits" and
DeepSeek's "Insufficient Balance" are the same stop (`tools/autocode_provider_funds.py`).
The stopped attempt is kept and never replayed. Unless the run can switch the role on
its own (see the end of this section), AutoCode asks you which model the role should
continue on, for example:

```text
[route-tester] Tester's quota is exhausted; name the model to continue on
```

The question names the job on screen (Tester, Builder, Completion Reviewer, …). It has
no proposed default, is never delegable (`--delegate-all` refuses it) and the scenario
driver never answers it for you. Answer it with a model:

```sh
autocode --run-dir RUN --answer route-tester=gpt-6-luna --resolver-token TOKEN
autocode --run-dir RUN --resume-paused
```

The answer sets the stopped attempt aside exactly as `--abandon-stage` does (partial
work and evidence retained, the role's session dropped), saves the model on the role,
and records the change. `--resume-paused` then runs the role again on a fresh session
with the new model. The same thing without answering the question:
`--abandon-stage ATTEMPT`, then `--resume-paused --tester-model gpt-6-luna` (or both in
one invocation). `--tester-model` alone is refused while the stopped attempt is still
uncertain. Setting the attempt aside never raises the role's reasoning effort: a quota
stop is not a sign the model struggled.

On a run whose jobs run on a connected tool (OpenCode, Kilo or a configured command
tool), a quota stop may also move the stopped job to another connected tool: answer
`TOOL:MODEL`, for example when Anthropic API credit ran out on Kilo and the same models
are on your Claude subscription:

```sh
autocode --run-dir RUN --answer route-tester=claude:MODEL --resolver-token TOKEN
```

Only that job moves, and only at a quota stop; every other job keeps the tool it started
on. The tool must be connected (`autocode connections`), list the model and bill it the
way a launch with `--role-transport` would check, and the move is saved as that launch
saves it: the job's tool, with the tool's identity, and the `route_assignment` records
`tool: {from, to}`. Answering the job's own tool name, or no tool, keeps its tool. A
parallel Builder and a Codex run keep their own tool.

AutoCode makes that move itself first (#4465). When no other model on the stopped job's
own tool can take it (they share the account whose quota ran out), it moves the job to the
next signed-in tool in the owner's decided order: for a checking stage (Plan Reviewer,
Tester, Completion Reviewer) the run's second vendors (`autocode_second_vendor`: on a
Claude Code run Codex, then Antigravity, then Gemini CLI) and then the run's own tool; for
any other stage the run's own tool first. It takes that tool's own default model for the
stage, only when the tool is installed, passes the same sign-in and billing checks a launch
runs, and keeps every independence rule, and never a tool that already ran out in this run.
The `route_assignment` it records has `actor: runner` and `tool: {from, to}`. The question
above is asked only when no signed-in tool can take the job; an agent relays the person's
answer through `autocode agent-step answer` (#4466). `--single-model` and `--no-auto-select`
keep every stage where it is.

A model is refused, and the run stays paused with the question open, when a launch
would refuse it:

- it is for a different engine: a Codex run takes a bare name (`gpt-6-luna`), an
  OpenCode run a `provider/model` (`openai/gpt-6-luna`); sessions never move between
  engines;
- OpenCode does not list it (`opencode models`);
- it breaks the cross-model rule: a checker never shares its producer's model, or
  its GLM or MiMo family (Builder/Tester, Builder/Completion Reviewer,
  Planner/Plan Reviewer);
- it is the model that just ran out (or was refused, below).

Every change, through the answer or the resume flag, is appended to the run's
`user_events` as a `route_assignment` (role, job, from, to, engine, stage, attempt,
events path, time, `via` answer or resume_flag). A resume flag the launch refuses
(another engine's format, a cross-model clash) is not recorded. The status view shows each role's
current route under `routes` — its `model`, `engine`, the `job` it runs, the `reasoning_effort` a
launch passes (null for the model's own default), the `provider` tool that launches it, the
`account` its model bills (null when the engine's own login decides) and the `origin`, why the
route is what it is — and the changes under `route_assignments`; while the
question is open, `needs.route` names the role and its current model. The new model
stays on the role until you change it again, including past the next milestone.

A run that chose its models automatically ([Choosing models automatically](#choosing-models-automatically))
first switches the role on its own. It takes the next qualified model on an account the
run already uses, keeps every checker independent of its producer, and prints a line such
as `Builder: MODEL stopped (PAUSED_BUDGET); switched to NEW_MODEL on ACCOUNT without asking`.
The switch sets the stopped attempt aside the same way an answer does, is recorded as a
`route_assignment` whose actor is `runner`, and counts as an automatic recovery. When the new
model bills another way than the stopped one (a subscription route replaced by a pay-per-token
one, by the billing discovery recorded), the record carries `billing: {from, to}`, which the
status view's `route_assignments` shows, and the line ends `; it bills pay per token where
MODEL was subscription` (#2061). AutoCode
asks instead when no such model remains, when you pinned the role's model with a flag,
when a pause was requested, and for native runs and workflow jobs. The same switch applies
to content-filter and output-limit stops.

A run on fixed routes (`--no-auto-select`, or a launch whose automatic selection fell
back to them) has no fallback list or configuration table: its quota stop is always your
decision. Capacity errors retry the same model, rate limits pause as before, and
authentication failures never ask for a model.

### When the stopped role is a workflow job

A workflow job (the Design Reviewer, the acceptance-test writer or the Design inventory) that stops on quota pauses differently: its attempt is set aside at
once and the job takes one exact retry, bound to the run's configuration
(`PAUSED_JOB_FAILURE`, `needs.kind` `retry_job`; see [CLI](cli.md#waiting-or-finished)).
The stop names the job, the model and the provider's words, and the status view's
`needs.route` carries the same model question. You answer it with the job's retry
token instead of a resolver token, then retry with the new token it issues:

```sh
autocode --run-dir RUN --answer route-architect=gpt-6-luna --job-retry-token TOKEN
autocode --run-dir RUN --resume-paused --retry-failed-stage --job-retry-token NEW_TOKEN
```

The answer applies the same checks and records the same `route_assignment`. The old
token stops working, so the job never runs again on the model that stopped without
your saying so. `--abandon-stage` is refused at this stop, and so is a configuration change next to
the retry (it would make the exact retry stale; only putting back the model the retry is
bound to is saved). The answer
itself changes nothing but the job's model; given with another setting it is refused
and nothing is saved, and so is the answer next to the retry (`--resume-paused
--retry-failed-stage`), since the retry needs the new token. Once you have named a
model, the status line and recovery card ask only for the retry on it. The Design Reviewer
(`architect`) and acceptance-test writer routes have no flag at all: the answer is the only
way to move them. After a quota stop the shown token also retries the job unchanged,
once the quota resets. The stuck-stage Investigator (`investigate_stuck`) is the
exception: its route is rebuilt for every investigation, so its stop keeps only the
exact retry (`--investigator-model` pins the model of the next investigation).

## When a provider's content filter refuses a response

A provider whose content filter refuses a stage's response (OpenCode's
`ContentFilterError`, a `content_filter` error code, or an OpenCode or Kilo stream
whose last step finished with reason `content-filter`) stops the stage with
`PAUSED_CONTENT_FILTER`, whether the provider exited with an error or exited 0. The
stop names the job, the refused model and the provider's words:

```text
Builder: the provider's content filter refused the response on xiaomi-token-plan-sgp/mimo-v2.6-pro (ContentFilterError: The response was blocked by the provider's content filter); the same model is likely to refuse it again.
```

The same model is likely to refuse the same request again, so the attempt is kept and never
replayed. AutoCode handles it as a quota stop: a run that chose its models automatically
switches on its own where it can ([above](#when-a-roles-quota-runs-out)); otherwise it asks
the question a quota stop asks, answered the same way:

```text
[route-builder] Builder's model was refused by its provider's content filter; name another model to continue on
```

The question also lists the run's other configured models, from other providers, that
would pass the launch rules above, or says that none does (in the GLM/MiMo profile the
only other model is the Tester's GLM, which the cross-model rule refuses for the
Builder). The list is advice, never a default. Setting the attempt aside never raises
the role's reasoning effort, and the `route_assignment` records `PAUSED_CONTENT_FILTER`
as its `pause_status`. Only the provider's error event or a final `content-filter`
finish reason classifies the stop: the model's own text ("The request was rejected ...")
never does. When no error event follows the finish, the provider's words in the stop are
`content_filter: OpenCode's last step finished with reason content-filter`.

A refusal in a response the provider returned with exit 0 from a session the run did not
expect, or one that names no session, stays `PAUSED_UNCERTAIN_STAGE` ("Provider returned a
missing or unexpected session ID") and asks no model question. `--resume-paused` keeps it
uncertain ("Recovered response belongs to an unexpected session"), and so does a resume
after AutoCode stopped before it saved the provider's exit or interrupted it. A workflow
job stopped this way names the session, not a refusal. Only a provider that exited with an
error has such a refusal typed, as at its first stop. A stage that timed out stays
`PAUSED_PROVIDER_TIMEOUT` on resume, from any session, as at its first stop, and the
automatic timeout recovery may set it aside.
`--answer route-ROLE=MODEL` is accepted only where the request asks it, so while such a
stop is open (or one a run paused on before a finish-only refusal was typed), the role's
model flag alone (`--builder-model`) is refused and names only the other route:
`--abandon-stage ATTEMPT`, then `--resume-paused --builder-model MODEL`.

A refused workflow job pauses for its exact retry, as a quota stop of a job does
([above](#when-the-stopped-role-is-a-workflow-job)): name another model with
`--answer route-ROLE=MODEL --job-retry-token TOKEN`, then retry with the new token.
That answer refuses the model that was refused. Until you name one, the status
view's `needs.action` is that answer and the recovery card offers no retry. The
job's own retry token still replays the refused model if you retry without naming
one.

## When a response reaches its output limit

An authenticated terminal output-limit stop (`PAUSED_OUTPUT_CAP`) switches models on its
own on a run that chose them automatically, as a quota stop does
([above](#when-a-roles-quota-runs-out)). Otherwise it asks for another model on the same
engine with the existing availability and checker-independence rules.
The answer retains the incomplete attempt and usage; continuation is explicit. See [Output cap](providers.md#output-cap)
for cap settings and the existing bounded read-only report repair.

Before it asks, AutoCode settles one kind of output-limit stop itself: an attempt that changed no
source and spent almost all of its output on reasoning (a live Requirements attempt on MiMo 2.6 Pro
at `medium` reasoned for 64,003 tokens and wrote nothing). The model is not at fault there, its level
is, so the runner sets the attempt aside and runs the stage again on the same model at the highest
level the model offers below the one it ran at. It records the move in the run's evidence and as the
stage's `effort_choice`, the live log says so, and the stage keeps that level on that model for the
rest of the run. Each level is lowered once. When the stage runs out that way again at the model's
lowest level (a live Tester on MiMo v2.6 Pro did at `medium` and then at `low`), the runner sets the
attempt aside and the Investigator looks at it before you are asked (#3349); it may run the stage once
more with its guidance. Only after it has looked does the model question above stand. A level typed as
a flag, a long report and an attempt that changed source still ask as above.

## A parallel Builder stopped on its model

A Builder in a parallel batch that stops on quota, a content-filter refusal or an authenticated
output limit asks the same model question, naming its milestone:

```text
[route-builder] Builder (milestone M1)'s model was refused by its provider's content filter; name another model to continue on
```

Answer it the same way, with `--answer route-builder=MODEL`. The answer sets that member's
stopped attempt aside, runs only that milestone's Builder again on the model you name, and
keeps the other Builders' results. As for a serial Builder, it also moves the run's Builder
route, so later Builders (the next serial milestone, later batches) run on that model too.
The answer is checked against the model that member ran on, even when another member's
answer already moved the route, and it must not share that model's GLM or MiMo family. The
models a refusal's question lists pass the same checks. When two members stop, AutoCode asks
about them one at a time.

Changing another role's settings while a member's question is open withdraws the old
request and asks that member's `route-builder` question again under the new settings.
Use the fresh request's token to answer it.

While the question is open the status view offers no per-member retry for a member stopped
on any of these causes: the question is the next step. AutoCode never reruns a member
stopped by its provider's content filter or output limit on that same model: `--retry-builder M1` is refused while its
route is still that model, so it runs again only on the model your answer names. A member
stopped on quota can still be named with `--retry-builder M1`, which runs the same model again
(for example once its quota has reset).

A settings change beside `--retry-builder` is saved only when the retry is accepted.
The member reruns on its own saved Builder route: a Builder model, provider or reasoning
effort change beside its retry is refused with nothing saved. To change a member stopped
on quota, refusal or an authenticated output limit to another model, answer its `route-builder` question instead.
Saving a different Builder route separately also does not move the member's route. A later
`--retry-builder` refuses the mismatch and names the member's saved settings and the run's
current settings. If that member's model question is open, answer it to choose the model;
the answer keeps its other frozen route settings. Otherwise restore the run's Builder
settings to that member's route in a separate command, then retry it. AutoCode does not
silently copy the run's route into the child.

If you answer the request with corrective information (`--resolver-response
provide_information`) or leave it paused instead, no model is named and no question stays
open. One command continues from there, and the stop reason, the status view's
`needs.action` and the recovery card all name it: `autocode --resume-paused --retry-builder M1`.
For a member stopped by its provider's content filter or output limit, it reads that member's saved stop again
and asks its `route-builder` question again; nothing launches. For a member stopped on quota, it
reruns the member unchanged. A plain `--resume-paused` stays paused there and names that
command; the request itself never advises "then `autocode resume`" at a member's stop.
Changing the Builder's route with `--resume-paused --builder-model MODEL` after the information
moves the run's route, not the member's, so AutoResolver asks that member's question again.

See also: [Providers](providers.md) · [Workflow](workflow.md) · [CLI](cli.md)
