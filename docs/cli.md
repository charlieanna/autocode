# CLI reference

[← Back to README](../README.md)

Use `autocode` for tasks and its subcommands for related work. `autocode --help`
shows the short command overview; `autocode --help-all` lists every run option,
and `autocode COMMAND --help` shows that command's options. This reference lists the accepted public flags, including advanced run
controls. Role/model selection is in [Models](models.md); provider setup is in
[Providers](providers.md). Every command accepts `-h` / `--help`.

For an AutoCode self-build, `autocode worktrees list --workspace FOLDER --json`
also reports `controller.ready`, `controller.detail`, `controller.requirements_ready`,
`controller.requirements_detail` and a named `select_cli` action when the executing
controller is editable from that folder. In an existing Git checkout with `HEAD`, the
list offers an explicit **Discuss only in this folder** placement
(`--in-place --workflow discuss`): Requirements answers in verified read-only
containment without changing Git or source files, and a request that needs changes
stops before Planner. This read starts no run or model. The action lets a client
select and verify an existing isolated CLI, without installing anything;
new-worktree placement alone cannot make startup safe.
See [Worktrees for clients](task-run.md#worktrees-for-clients).

## Entry points

| Command | What it does |
| --- | --- |
| `autocode "Your rough idea"` | The normal entry point. Runs the full plan → approve → build → validate → complete loop (or stops at the next required checkpoint). |
| `replay RUN --into WORKSPACE/.autocode/runs/NAME` | Re-drive a saved run offline with recorded provider events and fresh verification checks; see [Replay](replay.md). |
| `replay RUN --export DIR` | Export a bounded recording; `--recorded-checks` on replay simulates historical checks without current completion evidence. |
| `autocode resume` | Continue the unfinished run of this project or task worktree (see [Which run a command acts on](#which-run-a-command-acts-on)). Never starts a new task. On a paused or blocked run (`PAUSED_*`, `BLOCKED_*`, `*_REWORK_REQUIRED`, `RESOLVER_PENDING`) it also acknowledges the stop, as `--resume-paused` does, so the run goes on: no new budget or recovery allowance, though the per-cycle report-repair and resolver attempt counts restart. A design conflict (`PAUSED_DESIGN_CONFLICT`) is only shown until you edit the design and pass `--resume-paused`. Its companions (`--retry-failed-stage`, `--grant-recovery N`, ...) need no `--resume-paused` after it. Plain `autocode` with no task, run from a script or with output redirected, relaunches a running run the same way but only shows a stop; in an interactive terminal it opens `autocode chat`. |
| `autocode status` | The same as `autocode --status`: read-only status of that run. Command words are recognized wherever they stand among the options; a task whose whole text is `resume`, `status` or `explain` goes after `--` (`autocode -- status`). |
| `autocode explain` | The same as `autocode --explain`: explain the saved run's stop and the offered next command. Reads only; no model call, run lock or workspace changes. |
| `autocode demo [--directory PATH]` | Watch an offline sample plan, demo approval, build, rejected evidence and completion acceptance with the bundled fake provider. No account or model spend. Creates a new temporary directory by default, keeps its run and evidence records for inspection, and refuses an existing `--directory`. See [Offline demo](#offline-demo). |
| `autocode coordinate status\|message\|advance\|bind\|approve\|choose\|cancel\|resume\|budget\|planning-budget\|access` | Coordinate a terminal-chat bug across authorized local repositories, approve member and joint-test plans together, bind verified candidates, prove the combined fix and publish linked PRs. The chat takes the core's named actions; see [Automatic multi-repository fixes](multi-repo.md#automatic-bug-fixes-from-terminal-chat). |
| `autocode chat [BRIEF] [--mode ID] [-- RUN_OPTIONS]` | Talk to a run in the terminal: it prints the run's conversation, asks you only for what the [status view](task-run.md#status-view) leaves to you (an answer, a plan approval, a reply) and runs exactly the command the view names. Plain `autocode` in an interactive terminal opens it too. With a brief it starts a new run in the project (`--build-in-worktree`, with the start flags of the `--mode` from `autocode modes list`, else its default). Without one it picks up the project's open run (or `--run-dir RUN`), lets you choose when several are open, and asks what you want done when none is. Leaving at a prompt changes nothing. While a stage works, Ctrl-C asks for the view's pause after the current step, a second Ctrl-C interrupts the step and a third stops AutoCode; the chat never exits while AutoCode still runs. A brief that starts with `-` goes in `--brief=TEXT`. Where the view names no action it can take, it prints the command to run yourself. Exits 0 when the run completes, 2 when it waits for you. See [Terminal chat](#terminal-chat). |
| `autocode conversation start\|attach\|read\|send\|refresh\|handoff` | Core Requirements conversation journal tied to one task run: queue human messages, explicitly refresh its draft and inspect the handoff. See [Core Requirements conversations](task-run.md#core-requirements-conversations). |
| `autocode ui` | Figma design (and optional `--build` handoff to implementation). |
| `autocode tasks` | Run a multi-lane task flow file; accepts `--json`. |
| `autocode components` | Build the components of an architecture record in parallel and combine them (see [Task lanes](task-lanes.md#building-components-of-an-architecture-in-parallel)); with `--integrate TARGET --run-local`, also start the combined system with Docker Compose and run its smoke check (see [Running the combined system locally](task-lanes.md#running-the-combined-system-locally)). |
| `autocode unattended` | Agent wrapper that refuses operator decisions and reports a stop (see [Unattended callers](#unattended-callers-agents)). |
| `autocode issue brief\|start\|status\|continue\|plan\|pr\|list\|queue` | Read a GitHub issue, work on it through the task-run interface, put the plan waiting for approval in a pull request as a plan file for review (`plan`), and prepare a pull request (see [GitHub issues](issues.md)). `list` shows the repository's open issues with what AutoCode is doing on each; `queue add\|run\|status\|remove` starts many issues, at most `--max-active` working at once ([Many issues at once](issues.md#many-issues-at-once)). |
| `autocode bridge run\|check\|status` | The channel bridge daemon: take labeled GitHub issues, start durable runs, relay questions, plan approvals and pauses to the issue, and take an allowlisted actor's reply as the exact action the status view names (see [Channel bridge](channels.md)). |
| `autocode changeset link\|status\|approve\|check-command\|verify\|waive\|reopen\|order\|pr-body\|list` | Start a run in another registered project for work a run's request places there, show the change set the linked runs form, approve all their plans at once, check them together with an integration command, and write the section each pull request carries (see [Linked runs](task-run.md#linked-runs)). |
| `autocode arena init\|ingest\|cases\|run\|reconcile\|report\|scorecard\|paired\|propose\|annotate\|compare` | Run independent benchmark cases, recover interrupted attempt usage (`reconcile`), compute multi-arm holdout, delivery-accounting and maintainer-bloat scorecards (`scorecard`), report side-by-side paired baseline/candidate metrics (`paired`), append evidence-backed failure investigations and compare candidate cohorts (see [Arena](arena.md)). |
| `autocode checkpoint --workspace PATH --run-dir RUN --compare CHECKPOINT` | Compare retained code or restore it by the exact inspected token (`--working` shows what the Builder has changed so far, `--all` everything the run kept, whichever stage kept it, both display only); accepts `--json` (see [Saved code checkpoints](task-run.md#saved-code-checkpoints)). |
| `autocode merge [WORKTREE] [--workspace PATH] [--into BRANCH] [--json]` | Merge a delivered task worktree into its base branch (see [Task lanes](task-lanes.md#when-a-task-finishes)). |
| `autocode pr --run-dir RUN [--workspace PATH] [--open] [--ready] [--base BRANCH] [--remote NAME] [--json]` | Put a finished run's branch up for review with no model call: push the branch of a run that worked in a worktree of its own and open (or update) its draft pull request, with the run's evidence report as its body. Without `--open` it checks everything and prints the pull request it would open. Refused when the run is not done, worked in your folder, its source is no longer what its validation checked, or the project has no GitHub remote. The status view names it as `pull_request.next_command`, and a follow-up asking for a pull request runs it (see [Pull request from a finished run](task-run.md#pull-request-from-a-finished-run)). |
| `autocode verify [--workspace PATH] [--base REF] [--test-command CMD] [--timeout S] [--producer TOOL] [--files PATH ...] [--goal TEXT] [--no-review] [--show CHECK_ID] [--json]` | Check a change you already made, with no plan: everything that differs from `--base` (default `HEAD`), uncommitted and untracked files included. It runs the project's tests on the base and on the change, each in a scratch copy that has the checkout's installed dependencies (`node_modules`, a virtualenv), and reports the tests the change breaks, the changed tests that fail, the tests that passed before and are now removed, renamed or skipped (`lost_tests`), whatever else the tests fail the change for (`other_failures`: a suite that exits nonzero though every test passes, a test script the change narrowed), the tests that show the change, and what it could not establish. Each of the first four is a defect; a change no test shows is a note (`untested`). Then one read-only review by another vendor's model reads the diff and those results and lists the defects the change introduces; a blocking finding counts as a defect. The reviewer is the first signed-in tool of another vendor than the one that wrote the change (`--producer`, else the calling agent when it runs the command (Codex, Antigravity CLI, Gemini CLI or Claude Code, by the environment markers each sets), else the project's `engine`); when no tool of another vendor is signed in, the first signed-in tool reviews it and the report says it is the same vendor (`review.same_vendor`), and with none signed in the review is reported as not established. `--files` limits the review to the diff of the paths you changed (a directory takes the changed files under it; a path the change does not touch is refused with exit 2, and the tests still run whole), `--goal` gives the reviewer one line of what the change is for as the requirement (more than one line is refused with exit 2), and `--test-cmd` is another name for `--test-command`. The report's `outcome` is `defects`, `no_defects` when a model reviewed the change and found no blocking defect, `no_defects_tests_only` (`review_ran: false`) when tests show the change but no model reviewed it, `requirements_unverified` when a material requirement remains unknown, or `not_checked` when no test shows the change and no review ran, or when the checkout changed (or could not be read again) while it was checked. The report names the change checked (`change`: `base`, `snapshot`, the Git tree id of the working tree the check saw, `files` with each one's status and whether it is untracked, and `check_id`), the separate `test_outcome` and `review_outcome`, the `gaps` the check could not close even with no defect, and `next` (`fix_and_reverify` with `files`, `ranges` and `command`, `escalate_to_run` after two failed re-checks, or `none`). `--show CHECK_ID` prints a saved check again without running anything. It changes nothing in your folder except its evidence under `.autocode/verify/` (kept out of `git status` via local `info/exclude`). Fixing what it finds is a new task. Inside an AutoCode stage (`AUTOCODE_STAGE` set), starting a check is refused before anything runs while `--show` stays allowed (see [Inside an AutoCode stage](#inside-an-autocode-stage)). |
| `autocode simplify [--workspace PATH] [--base REF] [--files PATH ...] [--test-command CMD \| --test-cmd CMD] [--goal TEXT] [--producer TOOL] [--timeout S] [--apply] [--json]` | Hand a change you already made to a model of another vendor for one cleanup pass, with no plan: the change is read as `verify` reads it (everything that differs from `--base`, default `HEAD`), and the scope is `--files`, default the changed source files. The project's tests must pass on the change in a scratch copy first (`tests_not_green` or `no_test_command`, exit 20, and no model call). One write-enabled model call then edits that copy, and the edit is kept only when the same tests pass, every file it changed is in scope, the scope's non-blank lines went down and its complexity count (decision keywords and operators) did not go up; otherwise the status is `no_safe_simplification` with a reason (`tests_failed`, `out_of_scope`, `not_smaller`, `more_complex`, `no_edit` or `model_failed`). A `simplified` report carries the diff, lines and complexity before and after, the reviewer and `modified_files`, and saves `.autocode/simplify/<stamp>/simplification.patch`; `apply.command` is the `git apply` of it. Without `--apply` nothing in your folder changes but that evidence (`next.action` `none`). With `--apply`, if every scoped file is still as the baseline copied it, the files are written and the report gives `undo.tree`, `undo.command` (`git restore --source=<tree> --worktree -- <files>`) and `next` (`reload_files` with `files`). Inside an AutoCode stage (`AUTOCODE_STAGE` set) it is refused before anything runs (see [Inside an AutoCode stage](#inside-an-autocode-stage)). |
| `autocode capture --output FILE -- COMMAND` | Run a command with exact output retained for retrieval (see [Exact output](exact-output.md)). |
| `autocode output read\|retrieve` | Read or retrieve exact retained file bytes (see [Exact output](exact-output.md)). |
| `autocode visual-capture --config FILE` / `autocode visual-check --policy FILE` | Capture visual references or run a source-owned visual check (see [Visual checks](visual-captures.md)). |
| `autocode compare-baseline` | Compare Vitest failure evidence (see [Execution](execution.md#baseline-comparison)). |
| `autocode report-check [REPORT] [--spec FILE] [--schema FILE --stage STAGE --workspace PATH] [--json]` | Read-only pre-submit validation of a candidate stage JSON report (from `REPORT` or stdin `-`) against the stage schema, source/checklist quotes, citation/DAG rules, passing evidence refs and stuck-investigation retry requirements; exits 0 when valid or 1 with actionable errors. Saved-message replies use their actual conversation schema, including its identity constraints, without requiring full-stage fields that schema does not carry. Their owner still validates the current message binding and gate; this check grants no approval. Compact planning references expand from the exact retained plan in the public spec; an older spec or standalone schema without that context reports the unavailable reference. Planning specs may include `active_source_ids`, the runner's exact current-turn scope for requirement coverage and cited-fact preservation; the full `sources` inventory still authenticates every citation. Missing scope uses the full inventory; malformed, duplicate or unknown scope IDs are refused. |
| `autocode review --workspace PATH [--run-dir RUN]` | Inspect pending human-review criteria and their recorded evidence, then approve, reject with a note, or skip. Reads decisions from terminal or piped input. `--show` and `--json` display without prompting; decisions never start a model. See [Human review](execution.md#human-review-in-the-terminal). |
| `autocode serve [host] [--idle-seconds S] [--status] [--stop] [--json]` / `autocode serve start\|stop\|status [--workspace PATH] [--run-dir RUN]` | With no subcommand or `host`, run the warm local CLI and snapshot host in the foreground until `--idle-seconds` elapses or `SIGINT`/`SIGTERM` arrives, inspect it (`--status [--json]`), or stop it (`--stop [--json]`). With `start\|stop\|status`, run the saved run's development server from the project's `serve` command ([Project settings](#project-settings)) on a free loopback port until Ctrl-C or `autocode serve stop`; `stop` ends it and waits (`--timeout`); `status` shows whether it is configured, running and its address (`--json`). See [Development server](#development-server) and [Warm CLI host](task-run.md#warm-local-cli-host). |
| `autocode forget [--workspace PATH] [--json]` | Clear only the learned project record; keep explicit configuration, saved runs and evidence. See [Project memory](project-memory.md). |
| `autocode notes [list\|retract\|correct] [NOTE] [--text TEXT] [--reason TEXT] [--all] [--workspace PATH] [--json]` | See and correct what earlier runs learned about the repository, each note with the receipt of the observation that produced it. `list` (the default) shows the active notes (`--all` adds retracted ones); `retract NOTE` marks one wrong, so it is not learned again; `correct NOTE --text TEXT` replaces its text with yours. `--json` is the view clients read, each note with its `retract` and `correct` argument arrays. A new task reads the notes; a running task keeps its own. See [Project notes](project-notes.md). |
| `autocode worktrees [list] [--workspace FOLDER] [--json]` | Where a new chat in the folder may work: a new worktree and branch named from the task (the default), an existing local branch, or the folder itself on its current branch. Each place names the start flags a client passes unchanged (`--build-in-worktree`, `--build-in-worktree --worktree-branch NAME`, `--in-place`); a branch checked out in a worktree, or one another chat will plan on, is listed as unavailable with the reason, and the folder carries a warning naming the other chats working there, or, for a folder outside Git, the checkouts it holds that a chat there would not change. Reads only. See [Worktrees for clients](task-run.md#worktrees-for-clients). |
| `autocode clean-worktrees [--yes] [--json]` | List, then with `--yes` remove, task worktrees whose runs are complete and whose branch holds their work; records are archived and branches kept (see [Task lanes](task-lanes.md#when-a-task-finishes)). |
| `autocode prune-run RUN [--yes] [--json]` (or `--run-dir RUN`) | List, then with `--yes` delete a run's settled evidence bytes: finished verification-copy trees (`tool-containment-*/scratch`) and settled job-source stores (`<attempt>.source/`). Manifests, receipts and hashes are retained, so what was there stays provable; `state.json` is never modified. Anything still named at file level by state, owned by a live stage or a pending failure recovery, or the newest of its kind is kept with the reason shown. |
| `autocode bundle RUN [--out FILE] [--with-diff] [--json]` (or `--run-dir RUN`) | Write one redacted archive of a run for a bug report (default `WORKSPACE/.autocode/bundles/RUN.tar.gz`; a run `clean-worktrees` archived to `PROJECT/.autocode/archive/TREE/runs/RUN` takes the project as its workspace, and `--with-diff` then diffs its base commit against the kept branch): the replay recording `replay RUN --export` writes, so a maintainer can [replay](replay.md) it; `state.json`, `activity.jsonl`, the stage reports, the check-replay receipts and the last 200 lines of each provider event stream; the resolved settings, `doctor.json` with an explicit not-run record for live diagnostics, and the version. Export does not probe host or backend health; the separate `autocode doctor` command still does. Every file it writes passes the credential redaction exports use, plus the values of secret-named environment variables; a recording that redaction would still change is left out, and the manifest says why. No workspace source unless `--with-diff` adds the run's diff (against its base commit, else the uncommitted work). `manifest.json` lists each file's sha256; cite the printed manifest hash in a bug report or a `docs/bugs/` note instead of pasting logs. The run directory is only read. |
| `autocode --version` | Print the executing package version and its source commit when known. An installed package without a source checkout reports `commit unknown`; it does not borrow the workspace commit. |
| `autocode completion bash\|zsh\|fish` | Print a shell completion script read from the CLI's parsers: the commands, every public option of the main command with its choices, and file names after an option that takes a path. A subcommand completes from the parser it reads: its options, its commands (`output read`, `arena run`) and their options, or its argument's choices (`completion bash`). `capture`, `registry` and `intervention` complete only `--help`. Load it with `source <(autocode completion bash)` (zsh the same, after `compinit`; fish `autocode completion fish \| source`), or save it; see [Shell completion](install.md#shell-completion). |
| `autocode models [--provider NAME] [--workspace PATH] [--json] [--prices] [--selection]` | List the models your plans offer, grouped by plan (subscription or pay per token) and tier (cheap worker, strong judge, Resolver only), and check the route every role of a new run takes. Without `--provider` it follows the project's `engine` setting as `doctor` and a task do: a `claude` project lists the Claude Code provider, and a `codex` project is told its routes are fixed ([default models](models.md#default-models)) rather than sent to OpenCode. Suggests a replacement for any route you cannot use; exits 1 when one is missing (see [Models](models.md#when-a-model-is-not-in-your-plans)). A profile default the provider no longer offers is not a gap when automatic selection replaces it with a route it does offer: the verdict then weighs the selected routes and names each replacement, because the profile defaults are only the fallback a run uses when selection cannot field a set (#1995). The routes you chose come first, as a new run takes them: a stage saved in Stage models (`autocode stages`) or set in the project's own file is weighed in place of its default or selected route, the other stages are selected around it among the models you allow, and the listing ends with `Not chosen automatically:`, the stages you chose and where each was set. A chosen model the provider does not offer is reported missing, since selection never replaces it. `--prices` prints the dated price table instead, and the rate each default route is priced at, or "no rate" (never a zero price); it runs nothing and works offline. `--selection` reads the tool's own model and login listings (still no model calls) and prints the routes a new run would take: each stage you chose marked `kept`, and for the others what automatic selection chooses around them - the route per role with its price and reasoning level, why every other qualified model lost (one outside the models you allow is `not allowed`), and which selected routes the access check would still probe; exits 1 with the account-terms stop when the connected accounts cannot field an independent checker ([Choosing models automatically](models.md#choosing-models-automatically)). |
| `autocode probe --measure MODEL LEVEL [--measure MODEL LEVEL]... [--stage requirements\|planner\|plan_reviewer\|builder\|tester\|completion] [--checker MODEL LEVEL]... [--planner MODEL LEVEL] [--requirements MODEL LEVEL] [--max-cost-usd N] [--provider NAME] [--engine NAME] [--json]` | Measure the models you choose for a stage ([Ranking your own models by measurement](models.md#ranking-your-own-models-by-measurement)). Without `--max-cost-usd` it prints what measuring them can cost and runs nothing. With a cap it runs the stage's probe on each model at its level (`default` for the model's own): the quick requests, then the rest only for a model that passes them, each as a spec-first task on a fresh copy of the bundled project, stopping when the cap is reached. `--stage requirements` stops each run when Requirements answers (nine requests). `--stage planner` runs seven requests to plan approval, never given, with the first `--checker` of another family as Plan Reviewer and `--requirements` pinned (default: your saved choice), and grades the plan mechanically. `--stage plan_reviewer` has the `--planner` you name write each of the seven plans once, in a run brought to plan approval; every candidate of another family then reviews it as written and with a flaw planted, in that run, which stops after each review, and is graded on approving the first and blocking the second. `--stage builder` runs five small tasks to their end with the candidate as Builder, the `--planner` you name, and the first `--checker` of another family than both as Plan Reviewer, Tester and Completion Reviewer; the probe approves each plan on its own throwaway project, and grades the result by tests the run never saw. `--stage tester` and `--stage completion` run five greeting requests to their end with every other stage on the bundled scripted tool, which calls no model and plants a flaw the plan forbids in the first build of four of them; the candidate passes a request by sending the flawed build back and approving the sound one. They take no `--planner`, `--checker` or `--requirements`, and refuse `--engine codex`. The results go to `~/.config/autocode/measured-routes.json`, where automatic selection and the quota fallback read them. Running it with a cap is your approval of that spend. |
| `autocode setup [--install opencode\|kilocode] [--json]` | Connect the backends AutoCode runs on, once after installing it (#2049): checks Claude Code, Codex, Antigravity CLI, Gemini CLI, OpenCode and Kilo with each one's own login listing (Antigravity CLI: `agy models`; Gemini CLI: Sign in with Google, and a Workspace account's `GOOGLE_CLOUD_PROJECT`); in a terminal, when neither OpenCode nor Kilo is installed, asks which to install with npm: OpenCode 1.18.33, Kilo 7.8.3 or neither (Enter takes OpenCode; `--install` installs the named hub without asking); offers each installed, signed-out one its own sign-in, where you connect ChatGPT, GLM, MiMo or API keys (Enter means yes for the hub it just installed, no for the rest); then says which backend new runs use, by the rule the runner and `autocode connections list --new-runs` read (a signed-in Claude Code, then Codex, before OpenCode; #4440), and which tool checks their work (a signed-in second vendor; [Checks by a second vendor](models.md#checks-by-a-second-vendor)), and when that is not the hub it just installed, why and how to run on that hub instead (`--provider`, or `default_provider`). In a terminal it lists the coding agents it finds (Claude Code, Codex, Antigravity, Cursor) and whether each has AutoCode's skill and MCP server, then lists each file or `claude mcp add` / `codex mcp add` / `agy mcp add` command that would add them and asks once before making any (Enter means yes; see [AutoCode inside your coding agent](agent-step.md#add-autocode-to-your-agents-with-setup)); then, in a terminal, it offers to choose each stage's model and reasoning level on it (`autocode stages choose`; the first time Enter means yes); finally it lists each stage's choice, or without one each stage's model, level and tool. It launches no model. Without npm it names the Node.js download and the command to run. `--json` and a run outside a terminal ask nothing, install only what `--install` names and add AutoCode to no agent; `--json` returns `backends` (the `autocode connections` rows, checked, with `install_command` when missing), `new_runs_use`, `routes` (for the backend new runs use, or `null` when none is ready: `backend`, `label`, `stages`, each with `id`, `label`, `tool`, `model`, `effort` and `source` `default`, `second_vendor` or `chosen`; `second_vendor`, the tool that checks the work with the `roles` it takes, or `null`; `selected_at_launch`, true on OpenCode or Kilo, where automatic selection may replace a default; and `stop`, why saved stage choices could not be read), so an agent sets AutoCode up and reports its models without asking ([Set up AutoCode from an agent](agent-step.md#set-up-autocode-from-an-agent)), and `agents` (each change that would add AutoCode to a coding agent: `client`, `kind` `skill` or `mcp`, `path`, `state` `missing`, `outdated`, `present` or `unreadable`, and `command`). Exit 1 when no backend could start a run. |
| `autocode stages [list\|choose\|set\|reset\|models\|auto] [STAGE] [--model MODEL] [--effort LEVEL] [--stage STAGE MODEL EFFORT]... [--allow MODEL]... [--allow-all] [--backend NAME] [--workspace PATH] [--chat-stage STAGE MODEL EFFORT]... [--json]` | See and change the model and reasoning level each stage of a new task runs, kept per backend in `~/.config/autocode/stages.toml` ([Choosing each stage's model](models.md#choosing-each-stages-model)). `list` (the default) shows each stage, what it does, and its model and level, marked as your choice or the default; `choose` first asks which models AutoCode may use (the free shortlist and the models the stages run now are numbered and marked; Enter keeps the marked ones, `list` prints every model, any model may be named, `all` keeps every model), then asks for every stage in turn in a terminal, with advice on what suits it, and saves the answers together; `models` shows which models AutoCode may use, and `models --allow MODEL` (repeatable, in the order stages should prefer) makes those the only ones, refusing a model the backend does not offer, while `--allow-all` lets it use every model again ([Which models AutoCode may use](models.md#which-models-autocode-may-use)); `set STAGE --model MODEL --effort LEVEL` changes one stage (a stage is its route name, such as `builder` or `plan_reviewer`, or its job, such as `plan-reviewer`; the old route names such as `terra` still work), refusing a model the backend does not offer, a level the model does not take, or a model the stage's checker or producer runs; `set --stage STAGE MODEL EFFORT` (repeatable, beside or instead of the positional stage) changes several stages in one change, each checked against the others as they will all stand, so a Builder and the stages that check it can move to new models together when no single change could (#3312), and nothing is saved when one is refused; `reset [STAGE]` forgets one stage's choice, or every stage's. `list --chat-stage STAGE MODEL EFFORT` (repeatable) shows a new chat's stages with that model and level for that chat alone, refused as `set` would refuse it, and saves nothing ([Changing a new chat's models](models.md#changing-a-new-chats-models)). Without `--backend` it uses the backend a new run in `--workspace` would take. `--json` returns the view clients render as one dropdown per stage ([Stage choices for clients](task-run.md#stage-choices-for-clients)). Every new task reads the choices before it begins; a flag or the project's `.autocode/config.toml` still wins, and a task already running keeps its own. `auto [off\|shadow]` shows or sets the measured-suggestion switch, kept in `~/.config/autocode/auto-choice.json` (`AUTOCODE_AUTO_CHOICE` wins over it): in `shadow`, the default, each new run records what the scoreboard would suggest for its stages beside the routes it runs and changes none; `off` records nothing ([Measured suggestions, in shadow](models.md#measured-suggestions-in-shadow)). It launches no model. |
| `autocode doctor [--workspace PATH] [--engine opencode\|codex\|claude\|agy\|gemini] [--all] [--json]` | Check Python, psutil, Git, the active engine (and with `--all`, every installed spare engine in parallel; OpenCode must be 1.x; Codex must be logged in), the workspace (a folder outside Git or a repository with no commit is enough: a task sets it up itself, and the row says where the task will work), and the projected run storage (workspace size x its measured ~3x copy growth: worktrees, verification copies, attempt snapshots) against free disk space — a doomed filesystem is a ✖, a tight one a warning with the numbers. Prints the fix for anything missing; exits 1 when not ready. Passes only when the engine a new run uses is ready, resolved as a run resolves it: `--engine codex` is Codex; without `--engine`, the `engine` the project's files set ([Project settings](#project-settings)) counts as that flag; otherwise (no engine, or `--engine opencode`) the provider `AUTOCODE_PROVIDER` or `default_provider` in `~/.config/autocode/config.toml` names, else OpenCode. That provider must answer and list the route each role of a new run takes - its default model, or the route automatic selection replaces that default with (`opencode models`, as `autocode models` checks; #1995). `AUTOCODE_PROVIDER=codex` names a provider config, not the Codex engine. A ready Codex alone does not pass; doctor names `--engine codex` as the single-login alternative. `--engine claude`, a project's `engine = "claude"`, or a `claude` default provider, checks Claude Code instead: `claude` on PATH and `claude auth status --json`, run in the agents' environment, reporting a Claude subscription login (`engine:claude`; an API key, Bedrock or Vertex is refused, by the same check a run makes: the agents' environment and the project's `.claude/settings.json`), its conformance row, and its routes; a user `claude.toml` it ignores is a warning. Doctor shows no Claude rows for other runs and never prints the account's email or organization. When `agy` is on PATH, an `engine:agy` row says whether it is signed in via `agy models`, or what to fix; when `gemini` is on PATH, an `engine:gemini` row says whether it is signed in with Google, or what to fix (another sign-in, an expired one, or a Workspace account's `export GOOGLE_CLOUD_PROJECT` line); each warns and never fails doctor unless a default provider makes it the run's engine. Lists the settings a new run takes from the project's files ([Project settings](#project-settings)) and fails on a file a run would refuse. A `user settings` row shows the keys `~/.config/autocode/config.toml` sets (`default_provider`, `plan_review_call_limit`), warns on a key the user file does not take, naming the project's `.autocode/config.toml` for a project key such as `engine`, and fails on a file that is not TOML. When a new run launches built-in OpenCode stages, names the kernel tool boundary they get on this machine (`containment`: macOS Seatbelt or Linux bubblewrap and its version, with OpenCode 1.18.33, by the check run setup makes; `--json` adds it as `containment` with `backend`, `backend_version` and `problem`, or `null` for a Codex, Claude Code or configured-provider run), as a warning that does not fail doctor when such a run would be refused without `--allow-uncontained-tools` ([Execution](execution.md#native-tool-containment)). The Linux CLI first drops only `CAP_SYS_ADMIN` and `CAP_SYS_PTRACE` from its bounding set and re-executes once; the `session` row records a verified drop. Set `AUTOCODE_NO_CAPABILITY_DROP=1` to opt out. If either capability remains available, this row still fails because every stage launch, the demo included, refuses it; it names the fallback (an ordinary user, or `setpriv --bounding-set=-sys_admin,-sys_ptrace`). Other kernel prerequisites are not established by this check. Runs without psutil and reports it missing. Never reads credentials. |
| `autocode registry location\|list\|add\|import\|forget-deleted\|archive\|unarchive\|delete` | Run registry API; `add PATH` registers a committed local project without starting a task; `list --include-archived` includes hidden chats; `forget-deleted --workspace W --run-dir R` drops the entry of a run whose directory no longer exists; `archive`/`unarchive` hide or restore a chat without moving it; `delete --workspace W --run-dir R --yes` permanently removes a chat's run directory and entries, refuses a live run, and keeps the branch and worktree (see [Registry API](registry-api.md)). |
| `autocode registry roots add\|list\|remove\|discover` | Configure and inspect bounded, local source roots used by cross-repository bug discovery, independent of the launch directory. |
| `autocode registry repositories add\|list\|remove` | Register a standalone committed checkout outside the configured source roots. |
| `autocode registry remotes add\|remove\|list\|clone` | Manage the operator-approved GitHub remote allowlist in the shared source catalog and bring one confirmed repository onto disk. `add OWNER/NAME --ref BRANCH` lists a repository (re-adding replaces its ref); `remove OWNER/NAME` drops only the allowlist entry, so a managed clone stays on disk and registered; `list [--json]` shows each entry's ref and whether it is cloned, with its path and pinned commit; `clone OWNER/NAME` is the person's confirmation for one repository: it clones `https://github.com/OWNER/NAME.git` (credentials from Git's own credential helper or gh; AutoCode never stores or passes a token) into `clones/OWNER/NAME` under the catalog storage root, checks out the allowlisted ref, records the resolved commit as the pinned base and registers the clone as a standalone repository, so discovery and `changeset link` use it like any registered checkout. A repository that is not on the allowlist is refused; an existing verifiable clone is reported, not cloned again; a failed clone leaves no partial folder or registration. |
| `autocode runs [--all] [--needs \| --active] [--json]` | Every run of this project, including those in its task worktrees under `.autocode/worktrees` and its issue worktrees (or, with `--all`, of every registered project, each row then naming its workspace), in one read-only table, each JSON row titled with the first line of its task (`title`) and naming `branch` (the run's own worktree branch, or null) and `approved_plan` (`{revision, approved_at}` of the plan in force, or null): what each run's own status view says it needs, and the command that answers it. Needs-first order, then working, then settled, then runs whose checkpoint cannot be read; the row shows how long since the checkpoint was written. A `RUNNING` checkpoint whose controller left a `ready` receipt for it (saved by an answer, approval or follow-up, left for the person to continue) is listed under needs you as `Ready to continue`, with `ready_to_continue: true` in its JSON row (each JSON row also carries `status_label` and `next_stage_label`, the person's words for its status and next stage, as `registry list` gives them); its status stays `RUNNING`, as in `autocode --run-dir RUN --status`. Nothing here starts, resumes or changes a run. Where a saved run's status alone cannot tell an uncertain attempt from one whose retained report only needs repair, the row points at `autocode --run-dir RUN --status` instead of offering a command that could set accepted work aside. Each saved `RUNNING` row also inspects, read-only, whether its controller is gone: one positively gone shows status `PAUSED_CONTROLLER_EXIT` under needs you with its `--resume-paused` command, as `autocode --run-dir RUN --status` does. Ownership it cannot settle (unknown or busy) keeps the saved claim, where `--status` may show a process-check pause. `--needs` shows only the runs waiting on you and `--active` those plus the runs still working, so a long history of finished runs stays out of the way; `counts` in the JSON still covers every run. `registry list` is the pointer index with each pointer's availability; `runs` is what each run now wants from you. |
| `autocode board` | Watch every run on this machine in one terminal screen that rereads itself: the rows of `autocode runs --all --json`, grouped into needs you and working (press `a` for finished runs too, `n` for only those that need you), each with its age, status, task and project, and under the highlighted row its stage, folder and the command it accepts next. Enter opens a run and shows its `--status` view: the pipeline with each job's model and spend, the tasks, what each working agent is doing (each parallel Builder on a line of its own), the cost against the cap and, while the run waits for approval, the full plan above the approval command. Read-only: it starts, approves and resumes nothing, and the command it shows is yours to run. It needs a terminal; for one listing or a script use `autocode runs --all --active [--json]`. See [Watching every run](task-lanes.md#watching-every-run). |
| `autocode events [--run-dir RUN] [--follow]` | One saved run's recorded events as a JSON-lines stream: how it got to where `--status` says it stands, one event per line, printed exactly as the run wrote it. These are the run's own records — its approvals, answers, contract and configuration changes, routing decisions and self-taken recoveries — not a provider's transcript. `--follow` keeps printing new events until the run ends the stream, and the status view contract is what ends it: a completed run exits 0, a run that needs a person exits 2 after naming that person's command on stderr, and `--timeout SECONDS` bounds the wait. Stdout is always JSON lines, so `--json` does not apply; the envelope is [run-event.schema.json](schemas/run-event.schema.json), whose `kind` is an open vocabulary a consumer must tolerate. Read-only, and it inspects no supervised process: a stage hung mid-flight keeps the stream open, so ask `autocode --run-dir RUN --status` whether it is alive. |
| `autocode plan --export PATH [--run-dir RUN] [--json]` / `autocode plan --check PATH [--json]` / `autocode plan --render PATH [--json]` | Write a saved run's current plan (shown for approval or approved) as a Markdown file to review in a pull request: a concise overview first, then expandable canonical JSON holding the contract body exactly, its goal hash (the SHA-256 of the body), revision and approval status, and the complete generated plan. New exports use format 3; formats 1 and 2 remain readable and keep their original rendering. Never the approval token; credential-shaped text is masked as in `bundle`, and the export then says the file's goal hash differs from the run's. `--check` reads such a file and prints its goal hash, and exits 2 when the file cannot be read or its generated text no longer matches its canonical contract. `--render` regenerates both reading paths after the canonical JSON was edited. Reads the checkpoint like `events`: no run lock, nothing recorded, nothing launched; only the named file is written. `--json` formats results or error endings as structured JSON. See [Reviewing a plan in a pull request](workflow.md#reviewing-a-plan-in-a-pull-request). |
| `autocode wait [--run-dir RUN] [--timeout S]` | The blocking form of `autocode runs`: wait on one saved run until it reaches you, ends, or stops advancing on its own. Each second it rereads the checkpoint and, read-only, inspects whether a controller still owns the run — the one question a saved status cannot answer. The outcome names which ended the wait: `complete` (the run reported TASK_COMPLETE/COMPLETE; exit 0), `needs_you` (the status view names what you must do, and the command that answers it; exit 2), `controller_lost` (the saved status is still RUNNING but nothing owns the run, so it will not advance on its own; exit 2, pointing at `--status`), `stopped` (anything else; exit 2), or `timeout` when `--timeout SECONDS` elapses first (exit 2, reporting the last observed status and controller). `--json` prints the outcome as exactly one JSON object. Nothing here starts, resumes or changes a run. |
| `autocode intervention submit\|inspect\|withdraw` | Queued interventions (see [Interventions](interventions.md)). |
| `autocode agent-step start\|status\|approve\|revise\|answer\|follow-up\|continue\|pause\|resume\|changes\|pr\|runs\|evidence\|verify` | Drive a run from another coding agent (the Claude Code plugin's skill runs it): start a run in the person's run mode, on a worktree and branch of its own, read where it stands, pass on the person's plan approval, plan changes, answers or follow-up, pause a working run or resume one the person paused, show the run's diff, open or update a finished run's pull request, list every project's runs (`runs [--show active\|needs\|all]`, read-only) to find a task from an earlier conversation, print the completed run's evidence, and check a change already made with `autocode verify` in the background (`verify`, with `--files` and `--goal`, read again by `--check ID`). Each step prints one JSON summary; engine and model flags for a new run follow `--` on `start`. Inside an AutoCode stage (`AUTOCODE_STAGE` set), `start` and a new `verify` are refused with the shared plain message (see [Inside an AutoCode stage](#inside-an-autocode-stage)). See [AutoCode inside your coding agent](agent-step.md). |
| `autocode mcp [--workspace PATH] [-- FLAGS]` | Serve the same steps as MCP tools over stdio, for Codex, Claude Code or Claude Desktop, in that workspace or, by a call's `workspace`, any other project the person has run AutoCode in, with a read-only `autocode_runs` tool that lists every project's runs and an `autocode_verify` tool that checks a change already made; `FLAGS` are the engine, model and budget flags for runs it starts. Inside an AutoCode stage (`AUTOCODE_STAGE` set), `autocode_start` and a new `autocode_verify` return that refusal as an `isError` result (see [Inside an AutoCode stage](#inside-an-autocode-stage)). See [MCP server](agent-step.md#mcp-server). |
| `autocode usage [list\|report\|quota\|scoreboard\|stats] [--workspace PATH] [--since DATE] [--all] [--json]` | Cross-run stage time, spend, outcome split, rejection classes, and first-interaction latency across `PROJECT/.autocode/usage.jsonl` ledgers, compared against `docs/efficiency-targets.json` with fake and live evidence kept strictly separate; `quota` shows where Claude and Codex plan quota went and the cheaper routes the ledger proves; `scoreboard` shows how each model did at each job on live, completed runs; `stats` shows what AutoCode's own checks caught across live runs ([What the checks caught](cost-reporting.md#what-the-checks-caught)). Reads only `usage.jsonl` ledgers (never `state.json`). |

### Inside an AutoCode stage

AutoCode's own stages run coding agents in your workspace, and a stage process may hold repository
instructions that ask it to run AutoCode itself. It cannot: every process AutoCode launches as a
stage is marked with `AUTOCODE_STAGE` in its environment, and each start entry point checks that
marker and refuses with one plain message before anything is written or started:

> AUTOCODE_STAGE is set: this process runs inside an AutoCode stage, so it refuses to start another AutoCode run or check. Reading status is still allowed; start it outside a stage.

Refused inside a stage: the bare `autocode` run (including `autocode resume` and a `--run-dir`
continuation), `autocode agent-step start`, the MCP `autocode_start` tool, `autocode simplify`, and `autocode verify`
through the CLI, `autocode agent-step verify` and the MCP `autocode_verify` tool when it starts a
new check - each exits with its own refusal code (2 for the CLI, `autocode verify` and `autocode simplify`, 1 for
`agent-step`, an `isError` tool result for MCP) and creates no run directory, worktree or check
record. Reading a run's status and standalone migration stay allowed: `autocode --status`,
`autocode status`, `autocode explain`, `autocode --dry-run`, `autocode runs --json`,
`autocode report-check`, `autocode verify --show ID`, `autocode agent-step verify --check ID` (reading a saved check) and
standalone `autocode --migrate-only --run-dir RUN` answer as they do outside a stage. Start the run
or the check from your terminal or coding agent, outside the stage.

When working on AutoCode itself, the launcher on `PATH` may use an older installed
package. Run `autocode doctor --workspace /path/to/autocode --json` to compare its
application payload with a verified AutoCode checkout. The `install-drift` warning
names the executing path, the checkout commit and changed, missing or extra
package files. Matching payloads do not warn even when an installed build's commit
is unknown. Customer repositories are never treated as AutoCode provenance.

To run the checkout directly from its root, use `python tools/autocode.py doctor`
(or `python tools/autocode.py` with your ordinary task options). Doctor also prints
a deliberately invoked reinstall command for the current interpreter. It never
updates an installation or rewrites run state itself.

`autocode` is the only installed command. The earlier per-unit scripts (`autopilot`, `autoplanner`,
`autocode-build`, `autoreview`, `autoresolver`, `autocode-orchestrator` and the per-tool scripts) are no
longer installed: use `autocode --unit autoplanner|autocode|autoreview|autoresolver` and the public
subcommands (`autocode issue`, `unattended`, `ui`, `tasks`, `components`, `arena`). Their modules still run as
`python -m autocode_cli.<module>`. Internal stage and unit names keep their existing meaning.

## Offline demo

Run `autocode demo` after installation; Git and Python are enough. You do not need
OpenCode, Codex or an account. The demo answers its sample requirements question
and approves its displayed sample plan, then runs real CLI checks. It first shows
a claimed passing check that AutoCode refuses when its independent rerun fails.
The successful sample also stops at the completion gate until demo acceptance of
the artifact is recorded. These automatic approvals apply only to the new demo
project.

Token and cost figures shown when inspecting the demo's run status are simulated;
they do not represent charges.

The command prints the run directory, canonical evidence record and `demo.json`,
and keeps every output inside its new directory. To choose where it goes, use
`autocode demo --directory /path/to/new-demo`; the directory must not exist.
Remove that directory after inspection. Fake-provider evidence demonstrates the
workflow and is separate from the [real-model reliability results](../RELIABILITY.md).

## Common flags

### Supplying a brief

| Flag | Meaning |
| --- | --- |
| `--brief TEXT` | Start a new run with literal task text; `--brief -` reads UTF-8 bytes from stdin. Mutually exclusive with a positional task, `--brief-file`, saved-run options and `resume`. |
| `--brief-file PATH` | Start a new run with the file's exact UTF-8 task text, retaining line breaks and trailing whitespace. Mutually exclusive with a positional task, `--brief`, saved-run options and `resume`. | A whitespace-free positional task that names an existing file (`autocode spec.md`) is refused before any run is created and names this option, since the positional task is literal text. |
| `--agent-context TEXT` | Supply non-authoritative outer-session investigation context (observed reproductions, stack traces, `path:line` notes and root-cause hypotheses from another coding agent) when starting a new run or sending `--follow-up`; `--agent-context -` reads UTF-8 text from stdin. Kept separate from the task brief so human source obligations stay pure while planning stages receive the findings as `outer_agent_context`; the Builder, the Tester and the Completion Reviewer (and the Resolver through the Completion Reviewer handoff) also receive it, with the approved plan winning, but the acceptance-test writer and the Investigator do not. Mutually exclusive with `--agent-context-file`. |
| `--agent-context-file PATH` | Read outer-session investigation context from a UTF-8 file when starting a new run or sending `--follow-up`. Mutually exclusive with `--agent-context`. |
| `--requirements-file PATH` | Supply structured requirements gathered by an outer coding agent (JSON) when starting a new run, skipping redundant in-run requirements gathering while preserving full cross-vendor plan review and approval. |

Use `autocode --brief-file brief.txt` or pipe UTF-8 text into `autocode --brief -`
to preserve backticks, `$()`, quotes and line breaks exactly. These inputs start
a new run and cannot accompany a positional task, `resume` or `--run-dir`.
An empty or invalid UTF-8 input is refused before creating a run.

`--brief TEXT` and the positional task remain available. The shell processes
arguments before AutoCode receives them: use single quotes around literal shell
syntax, for example ``autocode 'Fix the `run()` function'``, or use a file or stdin
when the brief contains embedded single quotes. AutoCode cannot recover text
already changed by the caller's shell. The saved task and its UTF-8 SHA-256 appear
as `view.task` and `view.task_sha256` in status JSON; compare them with the source
brief before continuing.

### Targeting a run

| Flag | Meaning |
| --- | --- |
| `--workspace /path` | Committed Git workspace to work in. Defaults to the current directory. Without a task or `--run-dir`, where AutoCode looks for the run to act on. |
| `--run-dir /path` | Act on this saved run, from any directory. Without `--workspace`, the run's own checkout is used. |
| `--in-place` | Start a new task in the selected checkout instead of a fresh worktree. Uncommitted and untracked files there count as the code the task starts from (see [Workflow](workflow.md)). Only one run's agents work in a checkout at a time; a second run exits with status 2 and changes nothing (see [Task lanes](task-lanes.md#multiple-tasks-in-one-project)). |
| `--workflow build\|bugfix\|review\|design\|discuss` | Name the kind of job instead of having Requirements (or, on a flow without it, the recognizer) name it from the request. New build and bug-fix tasks share the standard implementation sequence; a pinned build or bug fix still gathers Requirements. Review, design and discuss start their own first stages. Saved runs retain their recorded routing. Also accepted by a saved run whose job is not named yet. A run whose job is already decided keeps it: start a new run to change it (see [Workflow](workflow.md)). |
| `--status` | Read-only status, including `milestone_checkpoint`, `interventions`, `active_stage.activity`. |
| `--build-in-worktree` | Start a new task in the selected checkout, as `--in-place` does, while it only reads it: Requirements reads the checkout as it is. Before the Planner, the run moves to a new task worktree and `autocode/<task>-<id>` branch made from the checkout's committed HEAD, and plans, is approved and builds there, so later commits, pulls or edits in the checkout do not change what the plan was reviewed against; uncommitted changes and ignored files in the checkout are not part of it, and the chat says which paths were left out. A run that already planned in the checkout moves once its plan is approved. The run keeps its name, and `--run-dir` with its old path still reaches it. A folder outside Git is made a project first, as without the option, and builds there; a run in a change set or coordination builds in place, and so does a `--review-only` run without `--worktree-branch`, which reviews the folder's uncommitted change. The agent integration and terminal chat start every new non-review run this way by default. See [Task lanes](task-lanes.md#multiple-tasks-in-one-project). |
| `--worktree-branch BRANCH` | With `--build-in-worktree`: plan and build on this existing local branch, in a worktree of its own, instead of a new branch; the run starts from the branch's last commit and delivers on it, and nothing removes the branch afterwards. Refused when the branch does not exist, is checked out in any worktree (the checkout itself included), or another chat will plan on it: two chats never share one branch. A branch taken while the chat still talks with the person makes it wait before the Planner, changing nothing. |
| `--json` | Stdout carries exactly one JSON object unless the invocation ends with an error message other than a refused setting (below); everything else the invocation prints goes to stderr. A finished or paused run prints the same payload `--status` prints. A user action (an approval, answer, feedback, resolver response and the like) prints that payload plus `result`: `exit_code`, `saved`, `message` (the text a person would have read) and `error`, which is `{"code": "input_rejected", "message": …}` when the input was refused and null otherwise. A refusal before the run loads prints `{"result": …}` alone. Any other invocation that loaded the run and returned without printing the payload, such as one stopped by `--pause-after-stage` or a time or iteration limit, prints the saved run's payload plus `result`. A setting the run's configuration refuses as the run loads still ends with `autocode: …` on stderr, and also prints the saved run's payload plus `result` (`{"result": …}` alone for a new run refused before its first checkpoint), whose `error` is `input_rejected` with the refusal text. Such settings include `--single-model`, `--spec-first`, `--blind-tests`, `--builder-strong-model` or a different `--engine` on a saved run, `--single-model` with a per-role model flag, `--max-milestone-seconds` on a saved run without milestone checkpoints, and the tool-containment refusals: `--allow-uncontained-tools` on a run with no built-in OpenCode stage, or a built-in OpenCode run without it where the kernel tool boundary is unavailable. The refused setting is not saved, though a new run without `--in-place` may already have created its task worktree and branch, which `result.message` names. In a native visual run (a task with a `VISUAL_REVIEW_PROFILE=` directive) such a refusal is instead saved as a `PAUSED_INVALID_OUTPUT` pause and printed like any other pause, with `error` null. Any other invocation that ends with an error message (`autocode: …` or argparse's `usage:` text on stderr) prints nothing on stdout. A refusal reported in `result` also prints `{"error": …}` on its own line of stderr: its last line, except after a refused setting, where `autocode: …` follows. [status-view.schema.json](schemas/status-view.schema.json) describes the status payload. The lone `{"result": …}` does not validate against the schema's root; its `result` validates against the schema's `properties.result`. Exit codes are unchanged ([Exit codes](#exit-codes)); a usage error still prints argparse's text. The read-only commands (`--status`, `--explain`, `--dry-run`, `doctor --json`, `registry`, `usage --json`) print their own output and are unaffected. |
| `--explain` | Read-only explanation of a saved run's stop and what the next command does. With an explicit task in a Git workspace, previews the initial explanation without creating a run. An explicit `--run-dir` cannot accompany a new task or new-run inputs. |
| `--dry-run` | Read-only preview; never emits an accepted handoff. |
| `--inspect-evidence` | With `--status`, inspect the current source and saved verification evidence without running checks. |
| `--summary` | With `--status` (or `autocode status`), print the run in one sentence instead of the JSON payload: `Needs you`, `Working`, `Done` or `Stopped`, then `Next:` and the exact command the status view names, when there is one. A run whose last controller exited on purpose after a saved answer, approval or follow-up (a `ready` controller receipt for the current checkpoint) reads `Needs you: Saved and ready to continue; nothing runs it until you do.` rather than `Working`. When the run waits on questions, the pending questions follow, each with its options and proposed default, as the readable tail of a full `--status` does before the `Answer with:` command. `Done` means completion is verified against the current checkout; a finished run without that, or a checkpoint that says running while nothing supervises it, reads `Stopped`. The same object is `view.summary` in the JSON payload; `--status` without `--summary` keeps every detail. |

### Understanding a stop

The status view adds `pause_category`, its readable `pause_category_label`, and
`next_command`. The category says whose action is needed; the exact `status` and
`stop_reason` remain available as detail, together with the existing `needs` and
recovery tokens.

| Category | Meaning |
| --- | --- |
| `your_decision` — Your decision | Inspect and answer a question, approve a plan, or authorize a recovery or limit change. |
| `your_environment` — Your environment | Repair the workspace, configuration, prerequisites or other local setup. |
| `model_or_provider` — Model or provider | Inspect a model refusal, quota stop, provider failure or incomplete model output. |
| `autocode` — AutoCode | Inspect an internal consistency, supervision or completion-proof stop. |

Rejected human actions and invalid configuration changes also print the current
recovery summary and command. Answer a clarification with `--answer Q=TEXT` and
the displayed private resolver token; `--resolver-response` is for an operational
request. A rejected response does not turn a clarification into an operational
pause or grant a retry.

Use the offered `next_command` under the category. It is derived from the same
current `needs` and actions as the existing recovery instructions; the category
never approves, retries or changes a limit. `next_command` is `null` when the run has no executable next action.
Resolve any stated prerequisite before running a command that resumes work.
Replace `ANSWER`, `MODEL`, `N` or `GOAL_FILE` with your intended input; a displayed
token uses its paired environment variable with the `-` selector. When recovery
has two steps, `next_command` gives the first one; inspect status again after it.
A missing issued token offers a noninteractive display, and a missing source
identity offers inspection rather than an unbound retry. `autocode explain`
describes the stop and the offered action. See the [status view contract](task-run.md#status-view).

### Which run a command acts on

A command with no task and no `--run-dir` acts on a saved run found from the
`--workspace` directory: the run directory you are in; otherwise the runs of the task
worktree you are in; otherwise the project's in-place runs and the runs of all its task
worktrees. It names the run on stderr (`Using the saved run RUN (STATUS, ...)`) and goes on
as if you had passed `--run-dir RUN`.

| Command | Run it takes |
| --- | --- |
| `autocode`, `autocode resume`, `--resume-paused` and its `--retry-*` companions, `--unit` | The only unfinished run. A finished run (`TASK_COMPLETE`, or stopped) is never relaunched this way, and a run that `autocode tasks` drives is left to that command. |
| `--status`, `--explain`, `--dry-run`, `autocode status`, `autocode explain` | The only unfinished run; with none, the latest finished one. |
| `--show-goal`, `--answer`, `--approve-goal`, `--feedback` and the other user actions | The only unfinished run, preferring one no task flow drives. These save the run, so they never pick a finished one. |
| `--follow-up` | The most recently completed run, preferring one no task flow drives. Refused when a run started after it finished has not finished: name the run with `--run-dir`. |

A new task (`autocode "TEXT"`) always starts a new run. When an unfinished run of this
project already carries exactly that text, the start first prints a note on stderr naming
each such run and the `autocode --run-dir RUN` that continues it, so a recalled start
command does not quietly leave two runs of one request behind (#2340).

### Keeping authorization tokens out of argv

These options accept `-` to read their paired environment variable:

| Token option | Environment variable |
| --- | --- |
| `--resolver-token` | `AUTOCODE_RESOLVER_TOKEN` |
| `--job-retry-token` | `AUTOCODE_JOB_RETRY_TOKEN` |
| `--approve-goal` | `AUTOCODE_APPROVE_GOAL_TOKEN` |
| `--changeset-token` | `AUTOCODE_CHANGESET_TOKEN` |
| `--review-token` | `AUTOCODE_REVIEW_TOKEN` |
| `--expected-goal-token` | `AUTOCODE_EXPECTED_GOAL_TOKEN` |
| `--expected-recovery-token` | `AUTOCODE_EXPECTED_RECOVERY_TOKEN` |
| `checkpoint --expected-token` | `AUTOCODE_CHECKPOINT_EXPECTED_TOKEN` |

`--extend-plan-time-limit --max-seconds N --expected-goal-token -` is the
save-only action offered when a displayed plan awaits approval and its finite
total active-time cap can be increased. It requires the displayed plan token in
`AUTOCODE_EXPECTED_GOAL_TOKEN`, changes only the total-time limit, and neither
approves the plan nor starts a provider. Take the complete command from a fresh
status view; it cannot be combined with other settings or actions.

Prefer this on shared machines: Linux exposes `/proc/<pid>/cmdline` to every local user, while
`/proc/<pid>/environ` is readable only by the owner, and a typed token also lands in shell
history. The environment variable alone never authorizes anything — the flag must still be
present. For the AutoResolver token specifically, `-` on a saved run reads the request that run
already holds, so a status screen or recovery hint never has to print the value: the printed
`--resolver-token -` works on its own (#2958). `TaskRun` and the trial driver
pass these tokens through each CLI child's environment; their process arguments and saved command
records contain `-`. Literal CLI tokens remain supported. The controller always removes all eight
variables before launching a provider or test command, even if named in `AUTOCODE_PASS_ENV`.
Programmatic command builders require full token option names; abbreviated token
options are refused before recording or launch.

With several unfinished runs the command changes nothing, exits 2 and lists them with the
`--run-dir` command for each. With no run it says where it looked; with only finished
runs, a bare `autocode` names the latest one instead of relaunching it. Inside a run
directory whose `state.json` is missing or cannot be used, or one `autocode clean-worktrees`
archived, it refuses rather than pick another run.
A task, or a new-run option (`--in-place`, `--figma-file`, `--figma-manifest`,
`--figma-review`, `--ui-run`, `--builder-strong-model`, `--conversation-handoff`, `--test-root`, `--package`), starts
a new run instead; `autocode resume` never does.

### Conversation and approval

`--status` keeps its JSON document on stdout and prints a short pending-question
list and the exact `--answer` command on stderr. After a successful `--answer`,
stderr shows the questions still open and their command, or says there are no
questions left to answer. The printed command carries `--resolver-token -`, which
reads the current token from that run, so paste it as shown and no value appears
in your terminal or logs (#2958); answering does
not approve a plan or start a model.

| Flag | Meaning |
| --- | --- |
| `--chat` | Interactive chat mode (default in a terminal). |
| `--no-chat` | One command per turn (default for non-interactive). |
| `--answer 'Q1=…'` | Answer a question the run is waiting on (repeatable; the status view's `needs.kind` is `answer`). Requires `--resolver-token`; `-` reads this run's current token (#2958). A finished run waits on none: the questions in its report take `--follow-up` (see [Waiting or finished](#waiting-or-finished)). |
| `--answer route-tester=MODEL` | At a quota stop (`PAUSED_BUDGET`), a content-filter refusal (`PAUSED_CONTENT_FILTER`), an authenticated output-limit stop (`PAUSED_OUTPUT_CAP`) or a context-window stop (`PAUSED_CONTEXT_WINDOW`: the request no longer fit, or the provider compacted the conversation), name the model the stopped role continues on. At a quota stop on a connected tool, `TOOL:MODEL` moves that role alone to another connected tool. Requires the current `--resolver-token`. The model must suit the role's engine, be listed by OpenCode on OpenCode runs and keep the cross-model rule; otherwise the run stays paused with the question open. Sets the stopped attempt aside as `--abandon-stage` does and records a `route_assignment`; continue with `--resume-paused`. The resume-flag form is `--abandon-stage ATTEMPT`, then `--resume-paused --tester-model MODEL`. A stopped workflow job (`needs.kind` `retry_job` with `needs.route`) takes `--answer route-ROLE=MODEL --job-retry-token TOKEN` instead: no resolver token, no `--abandon-stage`, no `--ROLE-model` flag; it issues a new job retry token, so continue with `--resume-paused --retry-failed-stage --job-retry-token NEW_TOKEN` ([Waiting or finished](#waiting-or-finished)). See [Models](models.md#when-a-roles-quota-runs-out). |
| `--answer effort-ROLE=EFFORT` | At `PAUSED_EFFORT_UNSUPPORTED`, a reasoning effort you named that the role's model does not declare: name one of the variants the stop lists (the status view's `needs.effort.declared`). No attempt or issued token is involved, as for a cross-model stop. Saves the level as your own choice (origin `user_explicit`) and records an `effort_assignment`; the run waits at the same pause, and `--resume-paused` then continues. A variant the model does not declare is refused with nothing saved. See [Reasoning effort](models.md#reasoning-effort). |
| `--feedback '…'` | Send a correction; returns to discovery and requires fresh approval. At a clean requested pause it saves the correction and keeps the run paused until explicit resume. With `--adaptive-planning`, feedback on a plan shown for approval goes to the Planner, which revises it. Refused at an operational pause unless it offers feedback (an exhausted plan-review budget, a validation-only stop). |
| `--follow-up '…'` | Say the next thing to a finished run ("Fix them." after a review): the run starts at Requirements again, which names the new job, and continues in the same run directory. Finished runs only (`TASK_COMPLETE`); any other run exits 2 unchanged. After a design review, the reply revises that review: the Architect keeps every concern under its id, keeps a settled one as resolved with what settled it, and adds the revision to `revisions` in `review/design-review.json` ([Replying to a design review](#replying-to-a-design-review)). After a design turn, "Build it." builds that design as approved: it is checked against the code first (`check_design`). The message is saved as feedback that planning can cite for requested contract changes; the new plan still needs approval. |
| `--report-discrepancy '…' --review-token TOKEN` | At a pause you requested while the approved plan is being built, say where the code departs from that plan without revising it (#3045). `TOKEN` is the approved plan's token (`-` reads `AUTOCODE_REVIEW_TOKEN`). The report is saved bound to that token, the current task and the source revision; the plan stays approved, the run stays paused, and the same text is kept once. When you resume, the Tester of that task and the Completion Reviewer read it as an allegation to check against the approved plan: one that confirms it reports a finding and the Builder repairs it within the plan. It never approves, accepts, closes a finding, grants a retry or changes a limit. Refused without an approved plan and a current task, at any other pause or with anything else waiting, for another plan's token, or with empty text; a refusal exits 2 and saves nothing. To change the plan itself use `--feedback`. The status view's `implementation_discrepancy` names the action and lists the reports. |
| `--stage-model STAGE MODEL EFFORT` | Change the model and reasoning level one stage runs in this started run, from that stage's next launch ([Changing a started run's models](models.md#changing-a-started-runs-models)). `STAGE` is a route name (`builder`, `tester`, `plan_reviewer`, …), `EFFORT` a level the model takes or `default` for its own. On a run on the facade engine, `TOOL:MODEL` moves the stage to another connected tool (`claude`, `codex`, `agy`, `gemini`, or back to the run's own), checked as `--role-transport` is at launch; a Codex-engine run keeps its own tool. Refused while a stage is working (the run is `RUNNING` or a stage attempt is open), for a stage the run has no route for, an unchanged route, a model in another engine's format or not listed, a level the model does not declare, or a model a checker would share with the stage it checks; a refusal exits 2 and saves nothing. An accepted change is recorded under `route_assignments` (`via: stage_models`), drops that stage's session, answers nothing and launches nothing. The status view's `stage_models` names the list whose `set` arrays carry it. New tasks keep reading `autocode stages`. |
| `--delegate Q1` | Accept a question's proposed default. Requires `--resolver-token`; `-` reads this run's current token (#2958). |
| `--delegate-all --review-token 'r3:<hash>'` | Delegate every pending question marked `delegable` with a proposed default, on the exact displayed revision. Refuses the whole call if any question lacks a default, is not delegable, has a protected or missing category (cost, quota, permission, external side effect, requested outcome), or asks about a rejected assumption. Never approves; invalidates any existing approval. |
| `--reject-assumption A1 --review-token 'r3:<hash>'` | Reject a structured assumption from the displayed requirements handoff (repeatable). A stale token, or a handoff refreshed since display, is refused. Never approves; invalidates any existing approval. |
| `--show-goal` | Display the current contract/revision. At the approval stop it also says what approving authorizes and what the token locks, and ends with a summary of the decision (outcome, permissions, criteria and how each is checked, what passing proves), the limits in effect and the exact approve command ([sample](workflow.md#conversation-and-approval)). |
| `--details` | At a plan approval stop, print the full brief (the contract, its diff from the last revision, file hashes and request tokens) instead of the short approval screen. Without it, the stop shows the decision first: what the plan will do, what it may change, the criteria and how each is checked, what passing proves, the limits, then the approve and change commands. In the terminal chat, `/details` does the same. `--show-goal` and `--json` are unchanged. |
| `--approve-goal 'r3:<hash>'` | Approve the exact displayed revision. |
| `--extend-plan-time-limit` | Save a larger total active-time limit against the displayed plan without approving it; requires `--max-seconds` and `--expected-goal-token`. |
| `--changeset-token TOKEN` | With `--approve-goal` on a saved run, bind the approval to a prepared change set. The coordinator supplies this through `TaskRun`; use `changeset approve` to review and approve all member plans. Builders remain held until every member has accepted the same set. |
| `--related-profile PATH` | Fresh runs only: inherit the coordinator's pinned role routes and limits. Requires its exact `--related-profile-sha256`; target approval policy remains enforced. The core supplies this for related runs. |
| `--related-profile-sha256 SHA256` | Exact hash of `--related-profile`; both options are required together. |
| `--assign-linked-scope IDENTITY` | On a saved run, accept the core's exact repository assignment for the current scope identity. Requires the matching registered change set; grants no plan approval. |
| `--edit-goal body.json` | Load a full contract body as a new draft revision. Refused at an operational pause unless it offers feedback (an exhausted plan-review budget, a validation-only stop). |
| `--goal-file PATH` | Load a plan file (`autocode plan --export`, reviewed and edited in a pull request) into a saved run as its next draft revision, as `--edit-goal` loads a body; the plan then goes through ordinary approval (in joint planning the Plan Reviewer reviews it first). Refused with the run left as it was when the file cannot be read, its generated text no longer matches its canonical contract, it still holds text the export masked as credential-shaped, its runner records are not the run's, or a planner's draft of it would be sent back: a literal the request states that the plan drops (with the message the planner gets), a Go test the request names that no criterion proves by that name, `git status` in a check, or a command the shell cannot parse. The approval stop then names the file and its goal hash and says whether the plan to approve is still the plan loaded from it, and the completed run's evidence report (and the PR body built from it) cites the file, its goal hash and the approved plan's. Refused at an operational pause unless it offers feedback (an exhausted plan-review budget, a validation-only stop). It does not start a new run. See [Reviewing a plan in a pull request](workflow.md#reviewing-a-plan-in-a-pull-request). |
| `--approve-review C1 --review-token '…'` | Record a human-review decision for criterion `C1`. |
| `--as NAME` | With `--approve-goal`, `--approve-review`, `--accept-completion`, `--edit-goal`, `--goal-file` or a resume (`--resume-paused`, or `autocode resume` at a pause) on a shared machine: the name of the person approving, accepting completion, editing or resuming, saved beside the Git identity as their claim, never verified ([Who approved](execution.md#who-approved)). With a resume it is saved only when the resume releases a pause; a resume that finds none, or that the pause keeps, ignores it. `--status`, the completion summary and, for a build, bug-fix or design run, the completed run's evidence report (and so the `autocode issue pr` body) list it with the rest of the record. A project's `require-approver` checks the Git identity, never this name ([Required approver](execution.md#required-approver)). |
| `--reject-review C1 --review-token '…' --review-note TEXT` | Reject the current reviewed artifact for criterion `C1`, retaining the nonempty note as feedback for a fresh plan and approval. Uses the same artifact freshness checks as approval. |
| `--investigator-model MODEL`, `--investigator-reasoning-effort LEVEL` | Pin the stuck-stage Investigator's model for this run (default, at high: in `kilocode` runs the run's own direct route outside the stuck stage's model family, never a `kilo/` gateway route; otherwise GPT-6 Sol, or GLM 5.3 when the stuck stage runs on Sol). A `provider/model` id runs it through OpenCode, and `TOOL:MODEL` runs it on another connected tool (for example `claude:claude-opus-5-5` in a Kilo run), checked as that tool checks a launch. See [Workflow](workflow.md#when-a-stage-stops-making-progress). |
| `--resolver-response provide_information --resolver-request ID --resolver-token '…'` | Answer a Resolver request with `--resolver-message TEXT`. A displayed criterion recommendation accepts the exact message `Accept recommended revision` to install an unapproved draft for normal plan review and fresh approval. Other blocker information remains held; operational-exhaustion information is re-evaluated once on resume. Request ID and current token are required. The response launches no provider and grants no approval or budget change ([Execution](execution.md)). |
| `--close-finding ID --close-reason '…'` | Close an open reviewer finding as your own decision (repeatable), for example a duplicate of a problem you already settled. Records who closed it and why, and launches no agent. Closing every finding a validation-only stop asked about answers that stop, so the next `--resume-paused` continues. |

#### Waiting or finished

`--follow-up` continues only a finished run (`TASK_COMPLETE`). A waiting, paused or blocked run
refuses it (exit 2, state unchanged): answer it (`--answer`/`--delegate` with `--resolver-token`),
approve or correct it (`--approve-goal`/`--feedback`), or resume it. Jobs that report without
waiting for a reply (design review, discussion, code review) complete with their questions or
findings in their report; you reply to them with `--follow-up`. After a design turn, "Build it."
builds that design as approved (checked against the code first, no requirements gathering or
questions, plan approval still required). The build gets a plan of its own: the design turn's
plan (which wrote no code), with whatever earlier turns agreed that it carried, and its open
non-blocking findings are archived in the run, not revised; the design is now the requirements.
After a design review instead, building the design it approved revises the plan in force. A follow-up builds as approved only the design its previous turn wrote, or the design a
design review approved; any other document is planned from requirements as usual.

| The run is | Status view | Say the next thing with | Through `TaskRun` |
| --- | --- | --- | --- |
| finished | `done` is true, `needs` is null | `--follow-up TEXT` | `follow_up(text)` |
| waiting for you | `needs.kind` is `answer`, `approve_plan`, `review` or `planning_budget` | `--answer`/`--delegate` with `--resolver-token`, `--approve-goal`, `--approve-review`, `--feedback` | `answer`, `approve_plan`, `approve_review`, `feedback` |
| stopped | `needs.kind` is `resume` | `autocode resume`, once the cause in `stop_reason` is resolved (`--resume-paused` after editing the design at `PAUSED_DESIGN_CONFLICT`) | `resume_paused()` |
| stopped in a workflow job (Design Reviewer, stuck-stage Investigator, acceptance-test writer) | `needs.kind` is `retry_job` (a model question, a person's stop or source they changed); a provider stop AutoCode retries itself shows `continue`, and an attempt with no saved source identity ends with a recorded outcome | `--resume-paused --retry-failed-stage --job-retry-token TOKEN` after inspecting `needs.archive`; with `needs.route` (quota, a content-filter refusal or an authenticated output limit), first `--answer route-ROLE=MODEL --job-retry-token TOKEN` to run it on another model, then the retry with the new token; for `recover_source`, a new run ([Task-run interface](task-run.md#failed-workflow-jobs)) | `retry_job(token)`; with `needs.route`, `assign_model(role, model)` first |
| waiting on another run | `needs.kind` is `dependency` | `--receive-dependency MANIFEST` once that run delivers | `receive_dependency(manifest)` |

The wrong one is refused with exit 2 and the run left as it was. `--follow-up` on an unfinished
run lists the alternatives (answer, approve or correct, resume). On a finished run, `--answer`,
`--delegate` or `--delegate-all` says: "This run is finished and waits for no answer; reply to
the questions in its report with --follow-up TEXT", and `--feedback`, `--edit-goal`, `--goal-file` or
`--reject-assumption` says it would reopen the run without a new turn. Without `--run-dir`,
`--follow-up` is also refused when a run started after the latest finished one has not finished:
the message lists that run, and the command that continues the finished one anyway. Through
`TaskRun` these raise `TaskRunError`.

#### Replying to a design review

A design review never waits for its questions: the run completes with them in
`review/design-review.json`, and you answer with `--follow-up` ("Ordering is per-domain."). The
Architect is asked to keep a concern that is a problem only under one answer to its question
advisory until you answer. A reply recognized as design makes the Architect revise the same
review instead of writing a new one. It is asked to:

- keep every earlier concern under its id, open or resolved, and to drop or renumber none;
- keep a concern the reply settles with `status` `resolved` and a `resolution` saying what
  settled it (an answer can also make a concern blocking), and to add a concern only for a
  problem the reply exposes;
- drop the questions the reply answered and keep the others under their ids.

The runner refuses a revision that leaves out an earlier concern id, uses an id twice, resolves
a concern without a resolution or resolves one raised in that revision, or whose verdict is not
`request_changes` exactly when an open concern is blocking. A reply that names a different
design gets a fresh review (revision 1); a reply asking for a new design hands it to the build
pipeline, as a first request would.

`revision` is the review's number, and `revisions` keeps one entry per review: the message that
prompted it (`said`, null for the run's first review), its feedback receipt (`event_id`), the
verdict, and the ids of its open blocking, open advisory and resolved concerns and of its
questions. The report you reply to must be the one the Architect wrote: if
`review/design-review.json` was edited since, `--follow-up` exits 2 with "changed since the
Architect's review; restore it or start a new run".

### Execution and recovery

`autocode resume` can replace `--resume-paused` alongside a recovery companion such
as `--grant-recovery N`, `--retry-failed-stage`, or an explicit budget change. This
also works when AutoResolver has published the operational pause as
`WAITING_FOR_USER`, provided its saved request is still valid. Bare `resume`
does not acknowledge that published request; ordinary questions and approvals
still require their own actions. Recovery eligibility and token checks are unchanged.

| Flag | Meaning |
| --- | --- |
| `--resume-paused` | Acknowledge an operational pause and continue. Does not approve a draft, and does not restore a spent recovery allowance. `autocode resume` implies it at `PAUSED_*` (not `PAUSED_DESIGN_CONFLICT`), `BLOCKED_*`, `*_REWORK_REQUIRED` and `RESOLVER_PENDING`, never with a user action or `--resolver-response`; with a recovery companion, also at a verified operational pause published as `WAITING_FOR_USER`. |
| `--retry-failed-stage` | With `--resume-paused`, authorize one fresh attempt at the recorded repeated failure after inspecting its retained work; no approval or budget bypass. |
| `--diagnose-failed-stage` | With `--resume-paused`, request bounded read-only diagnosis of a recorded repeated Builder report failure. Alternative to `--retry-failed-stage`; not a permission or budget override. |
| `--grant-recovery N` | With `--resume-paused`, authorize N more automatic timeout recoveries for a run stopped on exhausted automatic recovery (`PAUSED_TIMEOUT_RECOVERY`, its published `WAITING_FOR_USER` `operational_exhaustion` request, or a saved `RESOLVER_PENDING` hold) after its cause was fixed. Audited as a `recovery_grant` user event; recovery history is retained. An operator control: the status view never offers it, and a run whose spent allowance AutoCode has already closed with a recorded outcome does not reopen. |
| `--skip-requirements` | New run, for an unattended worker: wherever Requirements would wait for your answers, each question that `--delegate-all` could delegate is answered with its proposed default and recorded as delegated (`source: skip_requirements`). The Planner and Plan Reviewer still run in full; a question with no safe default (cost, quota, permission, external side effect, the requested outcome) still waits for a person, and so does plan approval. A saved run keeps the choice it started with. |
| `--plan-only` | New run: plan and review only. Requirements, the Planner and the Plan Reviewer run as usual; the plan approval (`needs.plan_only`, labelled "Accept plan") accepts the reviewed plan and ends the run `TASK_COMPLETE`, and the Builder, the Tester and the Completion Reviewer never run. Needs joint planning; refused with `--skip-to-build` and on a saved run that did not start with it. The `plan` run mode passes it. See [Plan-only runs](task-run.md#plan-only-runs). |
| `--review-only` | New run: review a pull request, branch, commit range, patch or uncommitted change, or a proposal (an issue or design document), and change nothing else. Runs as `--workflow review` on the usual path, with the plan approval; the only file written is `review/findings.json`, and the runner puts back any other file a Builder changes. Needs joint planning; refused with another `--workflow`, `--plan-only`, `--skip-to-build`, `--fast-lane`, `--review-routing combined` and on a saved run that did not start with it. Short `origin` issue/PR references (`#N`, `issue N`, `OWNER/REPO#N`) in the brief are resolved to their GitHub URLs so `linked_issues` carries their text. The `review` run mode passes it. See [Review-only runs](task-run.md#review-only-runs). |
| `--skip-to-build` | New run: `--skip-requirements`, and once the Plan Reviewer has finalized the plan, approve it and go on to the Orchestrator and building in the same invocation. The approval is recorded as yours, with this checkout's provenance, marked `source: skip_to_build` in `approvals` and `approved_contract.approval_source`; a run's `--require-approver` still applies. Needs joint planning. Without this flag AutoCode never approves its own plan. |
| `--plan-review-full` | Kept for saved runs and scripts; it changes nothing in a new run, where every plan review already runs at the saved level with a per-cycle allowance (owner decision 2026-11-11). |
| `--planning-review-call-limit N` | At a reconciled planning-budget pause, save a total allowance for the current cycle. `0` disables the cap for this and future cycles while preserving usage history; it can also be saved at a requested pause or after abandoning a stopped stage. No model launch or approval; resume separately. |
| `--pause-after-stage` | Stop at the next saved boundary. |
| `--verbose` / `--no-verbose` | Stream each stage's live model activity (tools started and finished, new model text, one bounded line each) to stderr as `Role/model: …`. On by default; `--no-verbose` or `AUTOCODE_VERBOSE=0` turns it off. Not saved with the run: each command that runs stages reads it afresh. The full stream is always kept in the stage's `iterations/NNN/<stage>-NN.jsonl`. |
| `--retry-builder M2` | With `--resume-paused`, authorize one retry of the exhausted current serial milestone or stopped parallel members (not a member stopped by its provider's content filter or response output limit: answer its `route-builder` question; once that request was answered with information or left paused, `--retry-builder` asks the question again and launches nothing). Keeps failure history, model routes and verification gates; all workers must be stopped. A refused or output-limited member retry with settings saves nothing. A parallel member reruns on its saved Builder route, so a Builder model, provider or reasoning effort change with its retry is refused. A difference saved separately in the run's Builder settings also refuses the retry, naming both routes. Answer that member's open `route-builder` question to choose its model, or restore the run's Builder settings to the member's route separately before retrying. |
| `--reconcile-only TOKEN` | Metadata-only reconciliation of an unfinished attempt whose owner, keeper and provider are freshly confirmed dead. Take the exact action and private token offered by status; `-` reads `AUTOCODE_RECONCILE_ONLY_TOKEN`. A clean controller-loss interruption of a source-read-only stage is archived under the existing recovery allowance when source and launch inputs still match; a fresh attempt then follows normal admission. Current independent evidence is retained, or the run returns to verification. Otherwise the uncertain-stage pause remains. The command exits 0 after saving metadata and never launches a provider or adopts the interrupted response. Retains work, usage, routes and limits. Refuses a changed checkpoint, live/unknown supervision, pending stop or native visual/durable execution. Cannot combine with settings or other actions. |
| `--abandon-stage '001/builder-01'` | Archive a stopped attempt, keep partial edits and logs. |
| `--retry-report ATTEMPT_ID` | With `--resume-paused`, request fresh Tester evidence after report repair or repeated-failure limits stop a rejected report, using the exact attempt ID status names; saved source and evidence pins must still match. After a source edit, `--resume-paused` validates the current source instead. |
| `--accept-transport-change` | Resume a transport-change pause after route checks. |
| `--accept-source-edit` | With `--resume-paused`, hand a paused repair the source edited while it was stopped. The resolution's source revision becomes the current snapshot, and a recovery packet bound to the replaced source stays on disk but is detached from the request. The approved contract, task, budget, proof and evidence pins stay. It refuses any other change, and source the Resolver wrote. |
| `--export-repair` | Write the dispatched bounded repair (a run paused with `resolution_request` + `current_task`) as `handoff/repair-spec.{json,md}` beside the run: affected paths, the repair instruction, the binding contract hash, the acceptance criteria and the runnable verification commands. Run state is untouched; the export is also the binding `--submit-repair` re-checks. |
| `--submit-repair DIR` | Adopt a completed external implementation delivered as a checkout of this repository at the dispatched base with only this repair applied. Re-runs the static gates and the regression proof (including the fail-on-base property), imports the changed files inside the repair's affected paths (rolling the workspace back on rejection), and on success advances the milestone and records the external provenance in `user_events`; rejection names the failing criterion. |
| `--max-parallel-builders N` | Concurrency limit for independent milestone Builders. |
| `--milestone-checkpoints` / `--request-milestone-checkpoints` | Enable milestone checkpoints (idle boundary / queued). A `--max-milestone-seconds N` given with either on a saved run is saved without being recorded as yours: AutoResolver may extend it once and a Builder climb is not projected against it, until a later resume sets `--max-milestone-seconds` again. See [Budget ownership](execution.md#budget-ownership-and-human-escalation). |
| `--max-milestone-seconds N` | Milestone active-time budget (default 5400; `0` disables). Checked before each writer launch, and, when you set it, before a climbed Builder attempt (its stronger attempt or a climb on its effort ladder) whose projected time, the last Builder attempt's duration, would take the milestone past `N`: that pause (`PAUSED_MILESTONE_BUDGET`) names the total, and `--resume-paused --max-milestone-seconds M` with `M` at least that total launches the attempt. With `--resume-paused` it also restarts the milestone's counted time, except under a progressive run's slice budget, which it also sets but whose count it does not restart. See [Milestone checkpoints](execution.md#milestone-checkpoints-and-acceptance). |
| `--max-milestone-replans N` | Changed-approach replan limit (default 1). |
| `--max-milestone-stalled-reviews N` | Reviews without progress before replanning (default 3; `0` disables). |
| `--max-findings-per-task N` | Cap open findings bundled into one REWORK task. |
| `--max-idle-seconds` / `--max-tool-seconds` / `--max-stage-seconds` | Watchdog limits (new-run defaults `300` / `1800` / `3600`; `0` disables). On the default idle limit, Requirements, Planner and Plan Reviewer launches run under a 600-second floor and MiMo routes under 900 (see [Timeouts and watchdog](execution.md#timeouts-and-watchdog)); a limit you set is used as given. |
| `--max-seconds N` | Total active provider time for the run (new-run default `43200`, 12 hours; `0` disables). Checked at stage boundaries, and, when you set it, before an attempt on a stronger route (the Builder's stronger attempt or a role's climb on its effort ladder) whose projected time, the role's last attempt's duration, would take the run past `N`: that pause (`PAUSED_TIME_LIMIT`) names the total, and `--resume-paused --max-seconds M` with `M` at least that total launches the attempt. See [Timeouts and watchdog](execution.md#timeouts-and-watchdog). |
| `--max-cost-usd N` | A money cap in USD: the run pauses once its spend reaches `N`, stopping a running stage that takes it there (its partial work is kept) (no cap by default; `0` removes it), and before any attempt it can price (a job's next attempt, projected from that job's last attempt's tokens at the saved route's rate; the Builder's stronger attempt or a role's climb on its effort ladder, at the stronger route's rate) whose projected cost would take the spend past `N`, so a stage the run can price never crosses the cap. Spend is the provider's reported cost, else the stage's tokens at the dated price table (`autocode models --prices`); a stage on a model without a rate, or one whose provider recorded no token counts, is not counted and the cost line says so. The pause is yours to decide (`PAUSED_COST_LIMIT`): `--resume-paused --max-cost-usd M` with `M` above the spend (and at least the cap a stop before a priced attempt names) continues, and AutoCode never raises the cap itself. See [Money cap](execution.md#money-cap). |
| `--max-planning-calls N` | Cap on planning's model calls (Requirements, the Planner and the Plan Reviewer, with their report repairs and planning investigations) since your last answer or feedback. New-run default `20`; `0` means no cap. Timed-out and rejected calls count, and a planning restart keeps the count; your answer or feedback starts it again. At the cap the run pauses before the next planning call (`PAUSED_PLANNING_CALL_LIMIT`); `--resume-paused --max-planning-calls M` with `M` above the count, or `0`, continues, and AutoCode never raises it itself. See [Planning-call cap](execution.md#planning-call-cap). |
| `--no-progress-limit N` | Unchanged-batch limit (new-run default `3`; `0` disables the cap, never the 3-recovery ceiling). With `--resume-paused`, an N above the retained count, or `0`, acknowledges a `PAUSED_NO_PROGRESS` request, also when N is already saved; it never acknowledges another cause's pause. When the limit caused the pause, its advice names this flag and the retained count, not `--resolver-response`: information alone never acknowledges it. |
| `--max-iterations N` | Optional total iteration ceiling; new runs default to unlimited, and resumes retain their saved limit. |
| `--unlimited-iterations` | Remove only the iteration ceiling; other safety and usage limits remain. |
| `--legacy-iteration-ceiling N` | Compatibility form of the iteration ceiling, used only when `--max-iterations` is absent. |
| `--autoresolver-managed-limits` | Delegate finite CLI safety limits to bounded Resolver recovery; never changes billing or model routes. |
| `--test-command CMD` | The project's test suite command for runner-owned regression proof (default: detected). Correct a saved command with `--resume-paused` at a reconciled requested pause before the Orchestrator, Builder or acceptance-test writer, before the Tester or combined checkpoint, at the acceptance-tests pause before its pre-build proof has run (that proof then runs the Tester's files with the saved command), or at a Completion Owner blocker hold; see [Bug fixes](workflow.md#bug-fixes). An operator control: a Resolver blocker marked as a verification-command correction is settled by AutoCode itself, and the view never asks for a command. |
| `--test-report junit:PATH` | Use one fresh JUnit XML file at a workspace-relative path as named test evidence. Requires an explicit `--test-command`; when `--regression-command` is omitted, that suite also runs in the regression proof trees. Every invocation must write the same relative report path; old output is cleared and captured XML is hash-pinned. Saved corrections use the same reconciled pre-validation pause as `--test-command`. No directory/glob or TRX input. See [JUnit proof setup](named-test-proof.md#junit-xml-from-other-test-runners). |
| `--test-root components/api/` | New runs only: save a plain workspace-relative directory for automatic Python suite detection (pytest or unittest). Fixed at launch, not changeable on resume. Changes outside it remain `UNVERIFIED`, including with an explicit test command. This selects proof tests, not a general write boundary; identified generated component tasks also bind their declared plan ownership to this caller root. See [Scoped Python proof](workflow.md#scoped-python-proof). |
| `--package packages/api/` | New runs in a monorepo: the repository directory the task works in. Suite detection reads only that directory, and the detected suite, the derived regression command and the original-test replay run from it (`cd packages/api && SUITE`); an explicit `--test-command` still runs from the repository root as given (write `cd packages/api && …` to run it in the package), and the learned project-memory test command is not applied. Only the package's existing tests are retained as [original test gates](protected-tests.md). In a bug fix the Investigator is told the package and its suite, and a diagnosis that names files outside it is refused as invalid output. The package is the Builder's write scope: a change outside it, in any package run, is a blocking runner finding naming each path, checked before each Tester and Completion Reviewer dispatch and by `--accept-completion` after its own checks (a runner regression proof also leaves it `UNVERIFIED`); what it leaves out, such as an ignored file the plan does not name or the checkout's own nested repositories, is in the linked section. The directory must hold committed files (an `--in-place` run: files Git does not ignore). Fixed at launch; not with `--test-root`. Nothing limits the Builder's writes while it works. See [Monorepo packages](workflow.md#monorepo-packages). |
| `--base-patch PATH` | Bug fixes whose only regression test needs a hook or variable the fix adds: a patch that adds only that instrumentation to the original code, so the test can run and fail there. Pinned by hash, may not change test files, and its edits must occur at the corresponding original source locations in the final change; every proof that uses it asks the Tester and Completion Reviewer to check it changes no behavior. Set it when the run starts, or with `--resume-paused` at a stop before the Tester or a completion check. |
| `--regression-command CMD` | A command that runs the new or changed tests (default: derived). Multi-milestone features accumulate changed Python test files in supported literal pytest/unittest lists while retaining selectors and options; see [Bug fixes](workflow.md#bug-fixes). Saved corrections require the same pre-validation `--resume-paused` boundary as `--test-command`. |

An execution permission question can offer explicit suite/tool/stage timeout
changes. Select the exact displayed choice with the normal `--answer` action;
the runner applies that choice's settings and records their old/new values.
Declining changes no timeout. These decisions preserve the approved goal and
elapsed run budget. Legacy prose-only consent changes no runner setting; see
[timeout permission payloads](bugs/permission-timeout-consent.md).

An accepted parallel `--retry-builder` copies the run's saved operator tool,
stage and milestone bounds (`--max-tool-seconds`, `--max-stage-seconds`,
`--max-milestone-seconds`) to only those members. Save these limits separately
or beside the retry. Zero keeps its disabled meaning; old attempt deadlines,
spent time and recovery allowances remain intact.

### Engine, provider, and models

| Flag | Meaning |
| --- | --- |
| `--engine opencode\|codex\|claude\|agy\|gemini` | Engine for the run. OpenCode is the default; `claude`, `agy` and `gemini` run their built-in providers on the OpenCode engine facade (equivalent to `--provider claude\|agy\|gemini`; another `--provider` is refused). Other tools such as `kilocode` join via `--provider` (see [Providers](providers.md)). |
| `--provider <name>` | External tool registered via TOML (see [Providers](providers.md#add-a-tool)). |
| `--role-transport ROLE=PROVIDER` | New run on the OpenCode facade engine (any provider, or `--engine claude`) or on `--engine codex`: run one role on another connected tool (`claude`, `gemini`, the bundled `codex` config, a registered config), never the run's own; repeat for more roles and provide each selected role's explicit model flag. Other roles keep their saved routes. After launch the flag is refused; a started run's stage moves to another tool with `--stage-model STAGE TOOL:MODEL EFFORT`. It cannot combine with `--single-model` or recorded replay. See [Per-role tools](providers.md#a-different-tool-for-one-role). |
| `--allow-uncontained-tools` | Built-in OpenCode runs only (including a Codex run whose `--investigator-model` is an OpenCode `provider/model`). Without it, a run is refused before any stage when the kernel tool boundary cannot exist here (it needs macOS `sandbox-exec` or Linux bubblewrap, and OpenCode 1.18.33). With it, every stage, the Planner's read-only shell included, runs with OpenCode's own permission checks only, no kernel containment. Accepted on a new run or a resume (including a `PAUSED_TOOL_CONTAINMENT` run); saved with the run and recorded as a user event, so later resumes need not repeat it. The status view shows `tool_containment`. See [Execution](execution.md#native-tool-containment). |
| `--agent-sandbox` | Runs each stage's whole agent process (Claude Code, Codex, a configured provider, and every tool and test it starts) inside an OS sandbox: Linux bubblewrap (`/usr/bin/bwrap`) or macOS `sandbox-exec`. Inside it the home-directory credential stores (`~/.aws`, `~/.ssh`, `~/.gnupg`, `~/.config/gcloud`, `~/.kube`, `~/.netrc`, registry tokens and the like) and the other engines' logins cannot be read, and only the workspace, the run directory, temporary directories, the engine's own state and package caches can be written. Off by default. Refused before any stage where the host has no such sandbox (and for Codex on macOS, whose own Seatbelt sandbox cannot nest); a stage that cannot be sandboxed later pauses as `PAUSED_TOOL_CONTAINMENT` without launching. Accepted on a new run or a resume; saved with the run and recorded as a user event. Each stage record's `agent_sandbox` names the backend, the writable paths and the denied stores. See [Execution](execution.md#agent-sandbox). |
| `--joint-planning` | Add joint Requirements / Plan Reviewer work. |
| `--adaptive-planning` / `--no-adaptive-planning` | New runs plan as deep as the job needs by default (joint planning on the default flow): a Plan Reviewer with no blocking concern approves the draft, a large plan gets a third review call, and feedback on a shown plan goes to the Planner. Requirements always runs first. `--no-adaptive-planning` keeps the fixed sequence; `--adaptive-planning` insists. See [Adaptive planning](adaptive-planning.md). |
| `--compact-bugfix-planning` / `--no-compact-bugfix-planning` | Compatibility options for saved runs, which retain their recorded policy. New bug fixes use the standard Requirements → Planner → Plan Reviewer → exact-plan approval sequence. Enabling compact planning for a new run is refused; the negative option is accepted without changing that sequence. See [historical compact planning](adaptive-planning.md#compact-planning-for-bug-fixes). |
| `--review-routing separate\|combined` | New runs only. `separate` keeps the default Tester followed by Completion Reviewer. `combined` uses the configured Completion Reviewer model, effort and session for one independent testing/completion call (`review_checkpoint`), with the separate Tester available for concrete escalation. This replaces separate enforced milestone-checkpoint routing and cannot be combined with explicit `--milestone-checkpoints`. The policy is included in the displayed, hashed plan and activated only by approval of that exact plan. Regression proof, changed-code evidence, independent models, required human reviews and limits still apply. Saved runs keep their routing, including across follow-ups. |
| `--auto-lane` / `--no-auto-lane` | New runs only: AutoCode picks the lane (the "Auto" run mode). On by default for a new run, from the command line as from a client: a run that names `--fast-lane`, `--no-fast-lane`, `--review-routing`, explicit `--milestone-checkpoints`, `--plan-only` or `--review-only` keeps that choice instead, a conversation session (whose handoff needs the Plan Reviewer) keeps the slow lane, and `--no-auto-lane` keeps the slow lane (the Slow lane run mode passes it). The Planner's first complete draft decides once: a small plan (one milestone, at most four files) of a build or bug fix Requirements judged clear, touching no `sensitive-paths` file and with no explicit milestone budget, takes the fast lane (`--fast-lane` below: combined review disclosed in the plan, and no Plan Reviewer unless the fast lane itself needs one); any other plan takes the slow lane. `--auto-lane` itself is refused with `--fast-lane`, `--no-fast-lane`, `--review-routing` or explicit `--milestone-checkpoints`, which are the person's own choice. The decision and its reasons are saved as `settings.auto_lane`, and `stage_decisions` shows skipped planning reviews with the reason. A follow-up keeps the lane; its draft skips the Plan Reviewer only when it qualifies too. Saved runs keep their choice. See [auto lane](adaptive-planning.md#auto-lane). |
| `--fast-lane` / `--no-fast-lane` | New runs only: the fast lane, which the person picks (the "Fast lane" run mode). The run uses `--review-routing combined` (one independent testing/completion call instead of a Tester and a Completion Reviewer; refused with `--review-routing separate` or explicit `--milestone-checkpoints`), and the Planner's first draft goes to your exact-token approval without a Plan Reviewer call, whatever its size, the request's clarity or `sensitive-paths`. A draft is still reviewed only when it cannot be approved without one: an open question or no executable first task, an original-brief or API-risk observation or a looser source trace that only the Plan Reviewer may seal, or a progressive or design-backed plan. Feedback on the shown plan is revised and reviewed as usual. The status view's `stage_decisions` shows the skipped planning reviews with their reason. Regression proof, changed-code evidence and the completion gate still apply. Saved runs keep their choice. See [fast lane](adaptive-planning.md#fast-lane). |
| `--spec-first` / `--no-spec-first` | Off by default. A new run with joint planning on the default flow stops after Requirements every time it produces a handoff: the question (`needs.kind` `answer`, id `requirements-review-…`) shows the outcome, behaviors, acceptance examples, constraints, what was left out and the assumptions. Answer `plan` to start the Planner, or say what to change and Requirements runs again with your answer. Adaptive planning never skips Requirements on such a run. After plan approval the Tester writes the acceptance tests before the Builder, which may not change them. A saved run keeps its choice. See [Spec-first runs](spec-first.md). |
| `--requirements-triage` / `--no-requirements-triage` | Retired (#3652); accepted as compatibility no-ops so existing scripts and saved-run resumes do not fail. New runs across both `--no-chat` and `--spec-first` use the unified citation-verified `requirements_gather` pass directly at the configured reasoning level, while saved runs and portable recordings that captured an earlier triage pass still load and replay cleanly. |
| `--blind-tests` / `--no-blind-tests` | Off by default. Implies `--spec-first`. The Tester writes acceptance tests before the Builder starts, and the runner archives them in evidence and removes them from the workspace. The Builder gets no prompt note naming them and never sees the test code. Before review and completion, the runner executes them in a candidate scratch tree; any failure becomes a blocking runner finding. See [Blind tests](spec-first.md#blind-tests-blind-tests). |
| `--wrong-implementations` / `--no-wrong-implementations` | Off by default. Needs `--spec-first`. Report only: after a batch's regression proof passes and before the independent Tester, a model that has not seen the acceptance tests writes up to eight plausible wrong implementations of the approved `test:` cases. The runner shows each one wrong with its demo and records which ones the acceptance tests still accept. Survivors are shown to the Tester as evidence; one it judges a real violation sends the tests back to be strengthened (`accepts_wrong_implementation`). See [Wrong implementations](spec-first.md#wrong-implementations-wrong-implementations). |
| `--builder-strong-model MODEL` | New run: the model for the Builder's stronger attempt after its ordinary retry (default `openai/gpt-6-sol`, or `strong_model` under `[builder_retry]` in the provider config; see [Models](models.md#builder-retry-policy)). Refused when it is the checker model or shares its GLM or MiMo family, and when the run's provider lists its models without it (or without the checker model a Tester or Completion Reviewer on its family would move to). |
| `--single-model MODEL` | New run: use one model for every role, including reviewers; explicitly relaxes cross-model verification for single-subscription accounts and implies joint planning.  With a tool that lists its models' reasoning variants (Kilo, OpenCode), a role effort the model does not declare moves to its nearest declared variant before anything launches (said once, recorded as `effort_fits`); an effort you named with `--reasoning-effort` or a role's flag is never moved: the run pauses as `PAUSED_EFFORT_UNSUPPORTED` and names the variants the model declares, which `--answer effort-ROLE=EFFORT` takes (#2057). See [Reasoning effort](models.md#reasoning-effort)|
| `--auto-select` / `--no-auto-select` | New run: choose every role's model from the tool's connected accounts (#1426) - cheapest qualified route per role, checkers independent, the routes still unproven probed at their own reasoning level before the first stage. Per-role model flags, `--single-model` and role-provider flags still win; a saved run keeps the routes it started with; a selection that cannot field an independent checker refuses to start, in account terms. `--no-auto-select` is the explicit opt-out. Preview with `autocode models --selection`. Not yet the default: that flip waits on #1426 step 12's qualification. See [Choosing models automatically](models.md#choosing-models-automatically). |
| `--requirements-model`, `--planner-model`, `--plan-reviewer-model` | Model for Requirements, the Planner or the Plan Reviewer. |
| `--task-planner-model`, `--builder-model`, `--tester-model`, `--completion-model` | Model for the per-task Planner, the Builder, the Tester or the Completion Reviewer. The per-task Planner's route also runs the Plan Reviewer and the Completion Reviewer in a run without their own routes, and the Resolver starts from it. |
| `--task-planner-provider`, `--builder-provider`, `--tester-provider`, `--completion-provider` | Per-role Codex provider override (Responses API); the saved engine stays the same. |
| `--reasoning-effort`, `--task-planner-reasoning-effort`, `--builder-reasoning-effort`, `--tester-reasoning-effort`, `--completion-reasoning-effort` | Shared or per-role reasoning effort (`low`, `medium`, `high`, `xhigh`, `max`). A per-role flag also accepts `default` to use the model’s own level, or a variant the model’s provider declares. |
| `--planner-reasoning-effort`, `--requirements-reasoning-effort`, `--plan-reviewer-reasoning-effort` | Reasoning effort for the Planner, Requirements or Plan Reviewer. |
| `--glm-model`, `--glm-reasoning-effort`, `--astra-model`, `--astra-reasoning-effort`, `--astra-provider`, `--terra-model`, `--terra-reasoning-effort`, `--terra-provider`, `--sol-model`, `--sol-reasoning-effort`, `--sol-provider` | The old spellings of `--planner-*`, `--task-planner-*`, `--builder-*` and `--tester-*`, kept as aliases while AutoCode's code names are replaced by job names (`tools/autocode_names.py`). |
| `--resolver-model`, `--resolver-reasoning-effort` | Override the saved Resolver model or reasoning effort without changing its engine. OpenCode-engine runs only: a Codex-engine run, or a saved run without joint planning, ignores them, and its Resolver starts from the `task_planner` route (`--task-planner-model`). See [Models](models.md#default-models). |
| `--pin-model-role task_planner\|builder\|tester\|completion` | Keep the selected role model and reasoning effort instead of escalating automatically; repeat for multiple roles. Of these routes only `builder`, `tester` and `completion` have an effort ladder; the Resolver's own route climbs GPT-6 Astra and has no choice here. `task_planner` pins the route the Resolver's route is copied from, so on a new run it pins the Resolver too; once a run's Resolver route exists (a Resolver stage ran, or `--resolver-model` created it), no flag pins it. |
| `--migrate-only` | Run the opt-in legacy migration and stop (see [Testing](testing.md#legacy-migration--opt-in-only)). |

Saved model changes (role model flags or answers to a stopped role's model question)
print an advisory to stderr when a previously independent Requirements, Planner, or
Builder producer/consumer route becomes the same model or GLM/MiMo family. Existing
shared links and reasoning-only changes do not repeat it. The advisory describes
selected routes for future work; saved artifacts retain their original authorship.
It does not block the change or relax the mandatory verifier checks. Different GPT
tiers remain distinct, as in those checks.

### Project settings

A team keeps the settings it would otherwise type on every new run in
`.autocode/config.toml` in the workspace, or, in a Python project, under
`[tool.autocode]` in `pyproject.toml` (`config.toml` wins a key both set). Commit
the file like any other: the `.autocode/.gitignore` AutoCode creates leaves
`config.toml` trackable. In a checkout whose `.autocode/.gitignore` AutoCode
created before this, add the line `!/config.toml` to it, or `git add -f
.autocode/config.toml`.

```toml
engine = "opencode"
test-command = "python -m pytest -q"
sol-model = "openai/gpt-6-sol"
builder-reasoning-effort = "high"
max-seconds = 7200
```

Each key is a flag's name without its leading dashes, and takes the values that
flag takes; a switch takes `true` or `false`.

| Kind | Keys |
| --- | --- |
| Engine | `engine` |
| Review routing | `review-routing` |
| Models | `single-model`, `task-planner-model`, `astra-model`, `builder-model`, `terra-model`, `tester-model`, `sol-model`, `completion-model`, `planner-model`, `glm-model`, `requirements-model`, `plan-reviewer-model`, `resolver-model`, `investigator-model`, `builder-strong-model` |
| Reasoning efforts | `reasoning-effort`, `task-planner-reasoning-effort`, `astra-reasoning-effort`, `builder-reasoning-effort`, `terra-reasoning-effort`, `tester-reasoning-effort`, `sol-reasoning-effort`, `completion-reasoning-effort`, `planner-reasoning-effort`, `glm-reasoning-effort`, `requirements-reasoning-effort`, `plan-reviewer-reasoning-effort`, `resolver-reasoning-effort`, `investigator-reasoning-effort` |
| Test command/report | `test-command`, `test-report` |
| Budgets | `max-iterations`, `unlimited-iterations`, `max-seconds`, `max-cost-usd`, `max-stage-seconds`, `max-idle-seconds`, `max-tool-seconds`, `no-progress-limit`, `max-planning-calls`, `max-milestone-seconds`, `max-milestone-replans`, `max-milestone-stalled-reviews`, `max-findings-per-task`, `max-parallel-builders` |
| Approvals (no flag) | `require-approver` |
| Development server (no flag) | `serve` |
| Sensitive paths (no flag) | `sensitive-paths` |
| Early base-suite baseline (no flag) | `early-baseline` |
| Shared system context (no flag) | `system-context` |

`require-approver` has no flag: one plain Git email address, or a list of
them, allowed to approve the run's plan and reviews and to accept its completion, such as
`require-approver = ["lead@example.com", "deputy@example.com"]`. A run started with it refuses
a plan approval, an artifact acceptance or `--accept-completion` when
`git -C WORKSPACE config --get user.email`, for the run's saved workspace in AutoCode's own
environment, is not listed (compared without regard to case), before anything is approved, and
stays at the same stop; an `--as` name never counts. Without it anyone may approve. No flag
sets or overrides it. It guards against an approval under the wrong configured Git identity,
not against someone who deliberately sets a listed address (Git's environment variables or a
repository-local `user.email` change what is checked): it is not authentication. A replay
never takes it, and `autocode components` child runs read it from their
own worktree, so only a committed file reaches them
([Required approver](execution.md#required-approver)).

`serve` has no flag either: the command that runs the project's development server, with
`{port}` where the port goes. It is a string, or in `.autocode/config.toml` a table that also
names the path that answers once the server is ready (`ready-path`, any answer below 400) and
how long to wait for it (`ready-seconds`, 1 to 600, default 60); `pyproject.toml` takes only
the string. A new run saves it with its settings, so an edit to the file, including one the
Builder makes, never changes the command a run serves with. Every `{port}` is replaced with a
free loopback port; any other text goes to the shell unchanged.

`sensitive-paths` has no flag either: a list of shell-style path patterns over repository-relative paths (`src/billing/**`, `*.lock`, `migrations/`) naming the files a shorter planning path may never touch, saved with a new run. The retired compact bug-fix planning path uses this setting only when resuming saved runs; it takes the full path for a fix whose files match any pattern. New runs always retain the Planner. An empty list (`sensitive-paths = []`) declares that nothing is sensitive. Saved runs keep their existing policy. Matching is by path only; runner-proven reproduction, independent plan review and exact-plan approval still apply ([Compact planning for bug fixes](adaptive-planning.md#compact-planning-for-bug-fixes)).

```toml
[serve]
command = "npm run dev -- --host 127.0.0.1 --port {port}"
ready-path = "/"
ready-seconds = 90
```

A flag on the command line wins over the file, and over any file key it cannot be
combined with: a typed `--single-model` drops the file's role models, a typed role
model drops its `single-model`, and a typed iteration ceiling drops its
`max-iterations` and `unlimited-iterations`. The file wins over the built-in
default; no environment variable sets these keys. A setting from the file counts
as typed, so a budget the team set is never extended as a runner default. A new
run prints which settings it took from which file. Only a new run reads the file,
including one started from a design handoff with `--ui-run` and no typed task:
a saved run keeps the settings it started with, so changing the file never alters
a run in progress.

`engine = "claude"` is allowed: it selects the built-in Claude Code provider, which runs AutoCode's
fixed command line, as `engine = "codex"` does. A project cannot choose the provider (`provider`, or a role's `task-planner-provider`,
`builder-provider`, `tester-provider`, `completion-provider`): it runs a command you
installed, so it comes from `--provider`, `AUTOCODE_PROVIDER` or
`default_provider` in `~/.config/autocode/config.toml`. Nor `task-preflight`, the
operator's prerequisite manifest. A file that names either, an unknown key, or a
value its flag would refuse stops a new run before it starts, naming the file and
the key. `autocode doctor` lists each setting a new run would take and the file
it came from, and fails on such a file.

### Project memory

Completed tasks save shareable learned project facts in `.autocode/project.json`.
Its test command is a default below flags and both explicit project files
(not in a `--package` run, which neither takes nor saves it);
historical human conventions are Requirements context, never new acceptance
criteria or approval. Saved runs retain their original snapshot.
`autocode doctor` shows the record and setting sources. `autocode forget` clears
only the learned file. See [Project memory](project-memory.md) for provenance,
sharing, the versioned schema and the two-run behavior.

What a run's Investigator learns about the repository (how to reproduce a failure,
which test flakes, a build quirk) is kept in `.autocode/project-notes.json`, each
note with its receipt, and given to the next task's Requirements and Planner as
advisory context. `autocode notes` lists, retracts and corrects them. See
[Project notes](project-notes.md).

### Advanced run inputs

| Flag | Meaning |
| --- | --- |
| `--help-all` | Full run-option help, including advanced controls omitted from the short overview. |
| `--unit autoplanner\|autocode\|autoreview\|autoresolver` | Run one unit and stop before the next; omitting it runs the full controller. |
| `--conversation-handoff PATH` | Attach a validated conversation receipt to a new task; grants no approval. |
| `--conversation-session` | With a creation-only `--conversation-handoff`, initialize the core conversation before ordinary planning; cannot target a saved run and grants no approval. |
| `--conversation-request PATH` | On a saved run, apply the owned journal-sealed request for its exact `--feedback` or `--answer`. Retains the saved acknowledgement for idempotent delivery; grants no approval and starts no provider. |
| `--task-preflight PATH` | Prerequisite manifest for planning, building and validation; saved corrections require its reconciled pause and `--resume-paused`. |
| `--figma-manifest PATH`, `--figma-additional-file URL` | Complete immutable multi-file/frame/state references for a new Figma run; repeat additional file URLs as needed. |
| `--figma-approved-scope PATH` | External reviewed product-scope artifact bound to a complete version 2 inventory and its approved cases. Requires `--figma-approved-scope-sha256` with new-run `--figma-manifest` or stopped `--revise-figma-manifest`. Grants no plan approval; full original-source validation remains required ([scope admission](figma.md#externally-reviewed-product-scope-version-2-inventories)). |
| `--figma-approved-scope-sha256 SHA256` | Trusted operator SHA256 of the exact `--figma-approved-scope` artifact; required with that option, never inferred from the design bundle. |
| `--revise-figma-manifest PATH`, `--expected-design-hash HASH`, `--design-change-reason TEXT` | At a stopped run, propose changed Figma references against the inspected hash, retaining history and requiring plan review. |
| `--revise-protected-tests PATH` | Explicit user revision of the original test inventory and command; requires a reconciled validation pause. The core may offer `@approved-suite` for a command-only correction that keeps every sealed original test, using the combined suite displayed by chat. A package-collision correction explicitly displays root-first collection and `--import-mode=importlib` before confirmation. |
| `--bind-dependency PATH`, `--receive-dependency PATH` | Register an authorized prerequisite or receive its verified delivery manifest; neither approves the plan. |
| `--resolver-message TEXT` | Corrective information accompanying an operational Resolver response. |
| `--reconcile-review CRITERION=ANSWER` | Bind an authenticated legacy acceptance to current validated evidence without granting a new approval. |
| `--accept-completion` | Accept completion only after the runner verifies every gate, when the model completion report cannot be produced. Records who accepted it, as an approval does ([Who approved](execution.md#who-approved)), and a project's `require-approver` checks it ([Required approver](execution.md#required-approver)). |
| `--evidence-provenance fake\|live\|unknown` | Disclose the run's model-evidence origin; saved with a new run. |
| `--context-soft-tokens N`, `--rotate-after-input-tokens N` | Context-compaction and checkpointed session-rotation thresholds; `0` disables rotation. The same bound keeps a report repair from resuming a session that has grown to it: the repair (and the same-session format correction) starts fresh with the bounded rejected report and refusals, recording `repair_fresh_reason` `session_rotation_threshold` (#4094). A session is also retired, whatever this bound, when its next resume would reach the context limit its provider reported for it (Claude Code's auto-compaction threshold, or the size a detected compaction happened after); a stage whose resumed session still runs out of context runs once more in a fresh session without asking (#4279). |
| `--tool-output-mode raw\|conservative` | Display mode for AutoCode capture/file-read tools; saved across resume. |
| `--headroom off\|on` | Off by default; `on` refuses to run until compatibility has been verified. |
| `--planning-v2` | Opt in to transactional planning artifacts; keeps the existing role models and default planning flow. |

### Figma / UI

| Flag | Meaning |
| --- | --- |
| `--build` | Hand an accepted Figma result to the implementation runner. |
| `--figma-file <url>` | Refine or implement from a specific Figma file. |
| `--ui-run /path` | Import a completed design run. |
| `--figma-review human` | Require a human visual approval during implementation. |
| `--max-plan-reworks`, `--max-reworks` | Review-loop limits (`none`, `0`, or a number). |

## Development server

`autocode serve start` runs the project's `serve` command for a saved run and
keeps it in the foreground. AutoCode picks a free port on 127.0.0.1, puts it
wherever the command says `{port}` and in `PORT`, sets `HOST=127.0.0.1`, and runs
the command in the run's workspace with credentials removed from its
environment, under the same process supervision as a test command. Once the
server answers (any connection, or a status below 400 at `ready-path`) it prints
`Serving http://127.0.0.1:PORT/`. Ctrl-C, closing the terminal or
`autocode serve stop` from another terminal stops its whole process group; if
the `autocode serve start` process dies, its supervisor ends the server. A run
has at most one server; a second `start` is refused while one runs.

`start` follows the run's code. After each code-changing step the run applies
(each new code checkpoint), it stops the server and starts it again, on the same
port when that port can be bound again, so the address stays the same, and
prints `Serving http://127.0.0.1:PORT/ again after a code change`. It reads the
run's `state.json` for this and never writes it. A pause or the run's completion
leaves the server running, so you can try the app while you answer a question,
approve a plan or review the result; it stops only when you stop it.

The server never starts, pauses or decides a stage. Its record is
`dev-server.json` in the run directory, and each start keeps its output and
supervision receipt under `dev-server/`. `autocode serve status` and
`autocode --status` (`view.dev_server`) show `configured`, `status` (`off`,
`starting`, `running`, `stopped`, `exited`, `failed`, or `lost` when the process
that served it is gone), the `url` while it runs, the `command`, its `port`,
times, `exit_code`, `reason`, `log`, `restarts` (how many code changes restarted
it), `code_checkpoint` (the code checkpoint it serves) and `waiting`. A server
that exits, or does not answer within `ready-seconds`, is recorded as `exited` or
`failed` with its last output, which `start` prints; `start` then keeps waiting
(`waiting` is true) and starts it again after the run's next code change, so a
step that fixes a broken app brings the preview back. `autocode serve stop` or
Ctrl-C ends the wait. Once the run has completed no step will change its code,
so such a server ends `start` with exit status 1 instead.
A run started before its project named `serve` has none: name it in
`.autocode/config.toml` and start a new run.

## Revising an opt-in clean-core plan

With `AUTOCODE_CLEAN_CORE=1`, `agent-step status` and MCP `autocode_status`
show each open concern with its requested change and the revision that received
the review. To request a change, send `revise_plan` to `autocode_respond` with
the current token and feedback in `detail`. The equivalent CLI command is

```sh
autocode agent-step respond --run-dir RUN --action revise_plan --token TOKEN --detail "Keep all existing public exports"
```

The Architect receives the current draft, the concerns and the feedback. The
two-call review allowance stays fixed. Once it is exhausted, the next draft
shows `current_revision_reviewed=false`. The previous concerns stay visible and
approval requires the new token.

`agent-step evidence` and `autocode_evidence` report the logical stages in
`stage_history`. A stage can repeat during repair. Revision and final review
appear only when performed. A plan-only run ends at approval. The history
includes attempts, so check the outcome and pinned receipt for completion.

A run with unpriced calls reports the count as `usage.unpriced_calls` and leaves
the total dollar cost unknown. A positive dollar limit prevents launching
Antigravity because its receipts can omit prices. Other providers are checked at
call boundaries. An individual call may exceed the remaining allowance.

## Subcommand options

These options belong to the command in the first column. A shared spelling can
have a different scope: for example, `ui --run-dir` creates a new artifact
directory, while the main run's `--run-dir` selects a saved run. Every command
also accepts `-h` / `--help`.

| Command | Flags | Meaning |
| --- | --- | --- |
| `autocode connections` | `--json`, `--provider`, `--routes`, `--new-runs` | List installed/registered backends, check local credentials without inference, delegate sign-in, or (retired, removed in the next release) configure AutoCode’s direct API-key connection with `setup`. `list` and `check` print one readable line per connection with its state, detail and the `autocode connections ...` command of each action it offers; `--json` returns the connection view clients read. `list --routes` adds the route each role would use, from the connected tool's own model listing (`routes[]` and `routes_lines`, or `routes_stop`), and launches no model; the plain listing names it as `routes_next_command`. `list --new-runs` checks which backend a new run that names none takes, as the runner chooses it (the project's `engine`, then `AUTOCODE_PROVIDER` or `default_provider`, then the first connected backend, then OpenCode), returns it as `new_runs` and marks that row `default`; the plain listing names it as `new_runs_next_command`. See [Connections for clients](task-run.md#connections-for-clients). |
| `autocode modes` | `--json` | List the run modes a client may offer for a new run: each mode's id, label, description and the start flags to pass. Launches nothing. See [Run modes for clients](task-run.md#run-modes-for-clients). |
| `autocode worker` | `--workspace`, `--run-dir`, `--checkpoint`, `--request-id` | `capabilities` reads host admission. `launch` takes literal core arguments after `--`, using the selected workspace and exact run destination, a current checkpoint token (or `-` for a fresh run), and an optional stable request ID. It returns a launch receipt, not completion. `inspect ID` reads that receipt; `launches --workspace PATH [--run-dir PATH]` finds retained launches after a lost reply. These reads never replay a dispatch. See [Durable local workers](task-run.md#durable-local-workers). |
| `autocode chat` | `--workspace`, `--run-dir`, `--mode`, `--brief`, `--line`, `--execution` | Project (the current directory by default); pick up this saved run instead of the project's only run; the run mode a new run starts with; the brief, for one that starts with `-` (`--brief=-TEXT`); the line-by-line prompts instead of the full-screen interface. New-run options follow `--`. `--execution durable_local` opts new chats in this invocation into persistent Linux user services; the default is `owned`. Reattached runs use their saved status mode. |
| `autocode attention` | `--workspace`, `--run-dir`, `--item-id` | Its `ack` command acknowledges the current saved alert using the status/inventory's named argument array. Records only this local OS user's read state; never answers, approves, resumes or launches a model. Repeating the same acknowledged ID reconciles its original receipt. See [attention semantics](task-run.md#observation-decision-and-attention-requirements). |
| `autocode conversation` | `--workspace`, `--run-dir`, `--text`, `--title`, `--request-id`, `--expected-revision`, `--supersedes-request-id`, `--question-id`, `--resolver-token`, `--expected-plan-token`, `--timeout` | Select a conversation/run, queue a human message, explicitly refresh a revision or hand off its reviewed draft; creation provider/model/effort/budget options follow `--`. On `send`, `--supersedes-request-id` queues a correction only for a definitively rejected, unapplied human request, retaining its history; it cannot replace acknowledged input or active delivery. Sending does not advance the run. All commands print JSON. |
| `autocode coordinate` | `--run-dir`, `--workspace`, `--token`, `--target`, `--request-id`, `--text`, `--plan-token`, `--max-cost-usd`, `--max-planning-cost-usd`, `--json` | The anchor run to coordinate, the authorized local checkout to choose, the exact token of the displayed decision, the ambiguous repository target to resolve, a finite whole-set cost cap for `budget`, and JSON output. `status` reads; `message --request-id ID --text TEXT` saves original task text with an exact retry receipt without launching work or releasing any hold. At coordinated plan approval, the named message action adds `--plan-token TOKEN` to bind interpretation by the saved Plan Reviewer to the exact complete displayed packet (use `-` with `AUTOCODE_COORDINATION_TOKEN` to keep it out of argv). This message does not approve; `advance` performs one durable core step; `bind` snapshots exact completed member trees into the approved joint plan; `approve`, `choose` and `cancel` take the corresponding named action. At a settled cost stop, `budget --token TOKEN --max-cost-usd N` takes the current status offer, retains accumulated spend and other limits, and acknowledges only its displayed member cost pause. It cannot waive a check or approve a plan; zero/unlimited, stale, insufficient, active and cancelled requests are refused. `planning-budget --token TOKEN --max-planning-cost-usd N` explicitly reallocates a total planning allowance inside the unchanged whole-set cap at its named stop. It preserves all prior spend and work, records the prior allocation, launches nothing, and requires a new exact checkpoint; stale/duplicate, active, unpriced, uncertain and out-of-range requests are refused. A separate ordinary cost-pause acknowledgement may still be needed. At a settled cancellation, `resume --token TOKEN --max-cost-usd N` takes the exact recovery offer without launching a model or approving a plan. It retains prior work and accounting; an explicit zero removes the shared cap and disables the planning allocation limit while retaining their history. Newer cancellations, stale tokens, active/uncertain work and changed sources refuse. With incomplete pricing, an already uncapped policy (including the public cost view’s `null` cap) can recover only with explicit zero; a finite cap cannot be established. `access` checks GitHub delivery readiness without starting a run. Configure shared roots with `autocode registry roots add PATH` and standalone checkouts with `autocode registry repositories add PATH`; `/repos` displays discovery. |
| `autocode setup` | `--install`, `--json` | Install that hub (`opencode` or `kilocode`) with npm without asking when it is missing; report the five backends and what new runs use without asking anything. |
| `autocode stages` | `--model`, `--effort`, `--stage`, `--allow`, `--allow-all`, `--backend`, `--workspace`, `--run-dir`, `--chat-stage`, `--json` | For `set`, the stage's model (one the backend offers) and reasoning level (one that model takes, or `default` when it lists none); with `set`, one more stage's model and level (`STAGE MODEL EFFORT`, repeatable), saved together with the others; with `models`, a model AutoCode may use (repeatable; these become the only ones), or every model the backend's accounts serve; the backend whose choices to read or change (`claude`, `codex`, `opencode`, `kilocode` or a configured provider; default: the one a new run takes); the project whose `engine` and, on `list`, stage model/level settings count without saving; with `list`, a started run whose own stages to show instead (the model and level each runs now, the models its backend offers, and each stage's `set` array, `--stage-model` on that run; it changes nothing); with `list`, a new chat's own model and level for one stage (`STAGE MODEL EFFORT`, repeatable), shown and checked for that chat only and never saved, with the stage flags its start takes (`chat.start_args`); and the stage view as JSON. On `list` without `--run-dir`, new-run model, reasoning-effort, `--engine`, and `--provider` options may follow `--` and are shown without saving anything. |
| `autocode doctor` | `--workspace`, `--engine`, `--all`, `--json` | Project and engine to inspect; `--all` also probes installed engines not needed for a new run here; optionally print checks as JSON. |
| `autocode agent-step` | `--issue`, `--workspace`, `--run-dir`, `--workflow`, `--conversation`, `--mode`, `--context`, `--context-file`, `--requirements-file`, `--export`, `--plan`, `--full`, `--wait`, `--token` (or `--resolver-token` / `--job-retry-token` / `--approve-goal` / `--expected-recovery-token`), `--max-seconds`, `--max-milestone-seconds`, `--and`, `--now`, `--working`, `--markdown`, `--check`, `--base`, `--producer`, `--files`, `--goal`, `--no-review`, `--show` | The repository and the run to act on (otherwise its only run); on `start` and `plan`, the kind of job, run mode, optional structured outer-agent requirements JSON (`--requirements-file PATH`), and optional Markdown export destination (`--export PATH`); on `start` and `follow-up`, non-authoritative outer-session investigation context (`--context TEXT`, `-` for stdin, or `--context-file PATH`); on `pause`, end the running step now (the view's `pause.stop_now`); on `resume`, resume a resumable pause, or extend `PAUSED_TIME_LIMIT` (`--max-seconds SECONDS`) or `PAUSED_MILESTONE_BUDGET` (`--max-milestone-seconds SECONDS`) bound to `--token` / `--expected-recovery-token` (`-` reads `AUTOCODE_EXPECTED_RECOVERY_TOKEN`); on `status`, the whole status view; on every advancing step, wait up to this many seconds for the next stop; on `approve`, the displayed plan token (positional `TOKEN` or `--token` / `--approve-goal`; `-` reads `AUTOCODE_APPROVE_GOAL_TOKEN`); on `answer`, the question (`QUESTION_ID TEXT`, or `QUESTION_ID=TEXT` as the view's `next_command` writes it) and its resolver token or stopped-job retry token (`-` reads `AUTOCODE_RESOLVER_TOKEN` or `AUTOCODE_JOB_RETRY_TOKEN`) and, with `--and QUESTION_ID TEXT` (repeatable), the person's answers to more questions of the same request; on `changes`, what the running Builder has changed instead of the run's whole change; on `runs`, which runs to list (`active`, the default; `needs`; or `all`, finished runs too; it names no run); on `evidence`, print the report itself; on `verify`, read the check `--check ID` names instead of starting one, or start one against `--base` (default `HEAD`) optionally bound to an approved plan run (`--plan RUN_DIR`), naming the tool that wrote the change (`--producer`), the paths you changed (`--files PATH ...`) and one line of what the change is for (`--goal`), or with no model review (`--no-review`), and with `--wait`, wait up to that many seconds for it to end. |
| `autocode mcp` | `--workspace` | The repository the served runs work in (default: the current directory). |
| `autocode forget` | `--workspace`, `--json` | Clear the selected project's learned record only; configuration and saved runs remain. |
| `autocode notes` | `--text`, `--reason`, `--all`, `--workspace`, `--json` | For `correct`, the note's new text; for `retract`, why it is wrong (optional); for `list`, include retracted notes; the project or task worktree (default: cwd); print JSON for a client. |
| `autocode models` | `--workspace`, `--provider`, `--json`, `--prices`, `--selection` | Project/provider model availability and default routes; optionally JSON; `--prices` shows the dated price table and each default route's rate; `--selection` shows what automatic selection would choose and why (#1426). |
| `autocode probe` | `--measure`, `--stage`, `--checker`, `--planner`, `--requirements`, `--max-cost-usd`, `--provider`, `--engine`, `--json` | Measure chosen models for a stage within a cost cap; without `--max-cost-usd`, only the estimate (#3630). |
| `autocode review` | `--workspace`, `--run-dir`, `--show`, `--json` | Saved task workspace and run (otherwise the workspace's only run); text or JSON evidence without decisions. With neither display flag, ask approve/reject/skip for each pending criterion. |
| `autocode serve` | `--idle-seconds`, `--status`, `--stop`, `--workspace`, `--run-dir`, `--timeout`, `--json` | Without a subcommand (or with `host`), run the warm local CLI/snapshot host until `--idle-seconds` of inactivity (default 1800), inspect whether a host is running (`--status`), or stop it (`--stop`), optionally as JSON (`--json`). With `start`, `stop` or `status`, select the saved task workspace and run (otherwise the workspace's only run); with `stop`, seconds to wait for the development server to end (default 15); with `status`, print one JSON object. |
| `autocode worktrees` | `--workspace`, `--json` | The folder a new chat starts in (default: the current directory); print the places as JSON for a client. |
| `autocode clean-worktrees` | `--workspace`, `--yes`, `--json` | Select the project; remove eligible completed worktrees only with `--yes`; optionally format output as JSON. |
| `autocode bundle` | `--run-dir`, `--out`, `--with-diff`, `--json` | The run, as the other commands name it (instead of the positional `RUN`); where to write the archive; add the run's diff of the workspace source; print the archive path and manifest as JSON. |
| `autocode prune-run` | `--run-dir`, `--yes`, `--json` | The run, as the other commands name it (instead of the positional `RUN`); delete the listed settled evidence bytes (manifests, receipts and hashes retained); without it the command only lists; optionally format output as JSON. |
| `autocode merge` | `--workspace`, `--into`, `--json` | Select the project and target branch for a delivered task worktree; optionally format result as JSON. |
| `autocode pr` | `--run-dir`, `--workspace`, `--open`, `--ready`, `--base`, `--remote`, `--json` | Name the finished run and its workspace; push and open the pull request (`--open`), ready for review instead of a draft (`--ready`), against a branch other than the repository's default (`--base`), on a remote other than `origin` (`--remote`); optionally print the result or refusal as JSON. |
| `autocode verify` | `--workspace`, `--base`, `--plan`, `--test-command` (or `--test-cmd`), `--timeout`, `--producer`, `--files`, `--goal`, `--no-review`, `--show`, `--json` | The Git checkout to check (default: the one the current folder is in); the revision the change is compared with (default `HEAD`); optional approved plan run directory or `state.json` (`--plan RUN`) to bind supersedes, guards and baseline verification; the command that runs the tests (default: the project's `test-command`, or the detected suite); seconds each test run may take (default 900); the tool that wrote the change (`claude`, `codex`, `agy` or `gemini`), so a tool of another vendor reviews it, or `person` when you wrote it; the paths you changed (`--files PATH ...`), the only diff the review reads; one line of what the change is for (`--goal`); run the tests only, with no model review; `--show CHECK_ID` prints the saved check that id names (`.autocode/verify/CHECK_ID`) again, with its original snapshot, and runs nothing; print the report as JSON. |
| `autocode simplify` | `--workspace`, `--base`, `--files`, `--test-command`, `--test-cmd`, `--goal`, `--producer`, `--timeout`, `--apply`, `--json` | The Git checkout holding the change (default: the one the current folder is in); the revision the change is compared with (default `HEAD`); the files to simplify, repeatable or several paths (default: the changed source files; a path the change does not touch or deletes is refused); the command that runs the tests (`--test-cmd` is the same option; default: the project's `test-command`, or the detected suite); what the change was for; the tool that wrote the change (`claude`, `codex`, `agy`, `gemini` or `person`), so a tool of another vendor edits it; seconds each test run may take (default 900); write a safe simplification into the checkout and print how to undo it; print the report as JSON. |
| `autocode checkpoint` | `--workspace`, `--run-dir`, `--compare`, `--restore`, `--working`, `--step`, `--all`, `--expected-token`, `--request-id`, `--json` | Compare or restore retained code; `--working` shows what the running Builder has changed so far, `--step CHECKPOINT` what one saved step itself changed and `--all` everything the run kept, ending at its newest kept code or a completed run's delivery and saying in `note` what it leaves out (all display only). Restore requires its exact inspected token; the request ID identifies the action. |
| `autocode replay` | `--into`, `--export` | Create a replay at an exact fresh run directory in an isolated workspace, or export a bounded recording bundle. Exactly one target is required. |
| `autocode replay` | `--recorded-checks`, `--json` | Simulate archived checks with `--into` without current completion or delivery proof; optionally print the result as JSON. Fresh checks are the default. |
| `autocode tasks` | `--workspace`, `--max-parallel`, `--dry-run`, `--json` | Project, concurrent lanes and a read-only manifest preview. |
| `autocode runs` | `--workspace`, `--all`, `--needs`, `--active`, `--json` | Project whose runs to list; every registered project instead of one; only the runs waiting on a person; only those and the runs still working (not with `--needs`); rows as JSON. Read-only: each row shows that run's own status and the command it accepts next. |
| `autocode events` | `--workspace`, `--run-dir`, `--follow`, `--timeout` | Project whose saved run to stream, and the run itself (otherwise the workspace's only run); keep printing new events until the run ends the stream; bound a follow to this many seconds. |
| `autocode plan` | `--export`, `--check`, `--render`, `--workspace`, `--run-dir`, `--json` | Exactly one of: write the run's plan to this file, read a plan file and print its goal hash, regenerate a plan file's text from its canonical contract. With `--export`, the project whose saved run to export and the run itself (otherwise the workspace's only run). `--json` outputs structured JSON payloads. |
| `autocode wait` | `--workspace`, `--run-dir`, `--timeout`, `--json` | Project whose saved run to wait on, and the run itself (otherwise the workspace's only run); stop waiting after this many seconds; the outcome as one JSON object. |
| `autocode components` | `--workspace`, `--engine`, `--provider`, `--joint-planning`, `--reasoning-effort` | Project and model routing for each component. |
| `autocode components` | `--auto-approve` | Apply decisions the operator has already delegated; the flag itself supplies no delegation. |
| `autocode components` | `--options`, `--max-advances`, `--timeout` | Shell-quoted child flags, maximum CLI advances per component (20) and per-component wall-clock budget. |
| `autocode components` | `--integrate`, `--run-local`, `--health-timeout`, `--keep-running`, `--runtime-evidence-provenance` | Integration target, Compose smoke checks, readiness deadline, optional retained services and smoke-evidence origin (`fake`, `live`, `unknown`); see [local integration](task-lanes.md#running-the-combined-system-locally). |
| `autocode demo` | `--directory` | Create a new directory for retained offline demo outputs; defaults to a fresh temporary directory. Existing directories are refused. |
| `autocode ui` | `--workspace`, `--run-dir`, `--figma-file`, `--from-plan-run` | Project, new artifact directory, design file and saved accepted UI plan. |
| `autocode ui` | `--planner-model`, `--task-planner-model`, `--builder-model`, `--tester-model`, `--task-planner-reasoning-effort`; `--astra-model`, `--terra-model`, `--sol-model`, `--astra-reasoning-effort` | Requirements/Planner, Plan Reviewer, Builder and Tester model choices; review reasoning effort. The second group are the old spellings, kept as aliases. |
| `autocode ui` | `--max-plan-reworks`, `--max-reworks`, `--dry-run`, `--build`, `--no-chat` | Plan/design rework limits, preview, implementation handoff and noninteractive presentation. |
| `autocode compare-baseline` | `--baseline-root`, `--candidate-root`, `--normalize-dependency-prefixes`, `--output` | Source roots, explicit dependency-prefix normalization and comparison-result output; see [baseline comparison](execution.md#baseline-comparison). |
| `autocode visual-capture` | `--config`, `--timeout` | Capture configuration and command deadline (120 seconds). |
| `autocode visual-check` | `--workspace`, `--policy`, `--policy-sha256`, `--output` | Project, source-owned policy and expected hash, and fresh check-output directory. |
| `autocode capture` | `--output`, `--no-compress`, `--mode`, `--known-output-sha256`, `--compare-base`, `--reference-doc` | Retains the original output and controls its display. A command follows `--`. `--compare-base REV` records the base and candidate exit codes and additional warning, error or fatal output in a `diagnostics_comparison` receipt. The comparison ignores changed line and column numbers in diagnostics. The capture exits 0 when the comparison completes. When it cannot confirm its command stopped, it publishes no receipt and keeps its custody record; the run whose stage ran it then pauses `PAUSED_PROCESS_CLEANUP` until that command's own cleanup is proven, and never reruns the stage for it (#4028). |
| `autocode capture` | `--compare-base REV --reference-doc DOC` | Repeat `--reference-doc` for up to eight repository-relative Sphinx source documents. From the repository root, use `sphinx-build -E -a -n -W --keep-going -b html SOURCE OUTPUT` with a repository-relative source directory and output under `.autocode/scratch`. AutoCode builds fresh base and candidate copies and checks that a separate candidate copy reports an injected broken reference in each named document. It also compares unlinked Python references on those pages and on local source pages reachable through their rendered tables of contents. The comparison retains its receipt and exits 1 when new diagnostics appear or the checker misses its control. |
| `autocode output` | `--store`, `--mode`, `--known-sha256`, `--raw`, `--start-line`, `--end-line` | Retained store, display mode, verified copy reference, raw retrieval and requested line range. |
| `autocode registry` | `--max-depth`, `--directory-budget`, `--include-archived`, `--workspace`, `--run-dir`, `--yes`, `--json` | Bound run-registry imports, include archived chats, or select and clean up a run; see [Registry API](registry-api.md). |
| `autocode registry roots discover` | `--max-depth`, `--directory-budget`, `--json` | Bound source-repository discovery; the result includes completeness diagnostics and catalog/source snapshot identities. |
| `autocode registry roots add\|remove` | `--json` | Add or remove one canonical source root. |
| `autocode registry roots list` | `--json` | List configured source roots and standalone repository registrations. |
| `autocode registry repositories add\|remove` | `--json` | Register or remove one standalone committed checkout. |
| `autocode registry repositories list` | `--json` | List source roots and standalone repository registrations. |
| `autocode registry remotes add OWNER/NAME --ref BRANCH` | `--ref BRANCH` | List one GitHub repository on the operator-approved allowlist with the ref a later clone checks out; re-adding replaces its ref. |
| `autocode registry remotes remove OWNER/NAME` |  | Drop only the allowlist entry; a managed clone stays on disk and registered until `registry repositories remove`. |
| `autocode registry remotes list [--json]` | `--json` | Show each allowlist entry's ref and whether it is cloned, with its path and pinned commit. |
| `autocode registry remotes clone OWNER/NAME` |  | The person's confirmation for one repository: clone `https://github.com/OWNER/NAME.git` into `clones/OWNER/NAME` under the catalog storage root, check out the allowlisted ref, record the resolved commit as the pinned base and register the clone as a standalone repository. |
| `autocode intervention` | `--workspace`, `--run-dir`, `--request-id`, `--kind`, `--text`, `--context-file`, `--now`, `--json` | Select a run, identify a feedback/message/pause/stop request and supply text; optionally JSON. `--now` (with `--kind pause` or `--kind message`) also ends the step that is running, keeping its partial work and logs, instead of letting it finish (#3263); a message sent this way is answered at once, with no pause (#3259). A message may include a bounded JSON snapshot of public participant plans via `--context-file`; this is evidence, not authority. |
| `autocode issue` | `--project`, `--remote`, `--issue-file`, `--note`, `--base`, `--pr-base`, `--open`, `--ready`, `--path`, `--chat`, `--no-chat`, `--label`, `--json`, `--max-active` | Project and remote; optional offline issue and extra guidance; start/PR bases; explicit push/open and ready-for-review controls; with `plan`, where the plan file goes in the repository (default `plans/issue-N.md`). For `start` and `continue`, `--chat` enters terminal chat when input is needed (default with terminal stdin/stdout); `--no-chat` returns the status and next action instead. See [GitHub issues](issues.md). `list --label` narrows the open issues to one label and `--json` prints them for a client; `queue add --max-active K` sets how many issue runs work at once (default 3), and `queue status --json` prints the queue. |
| `autocode arena` | `--arena` | Arena store (default `.autocode/arena`). |
| `autocode arena` | `--repository`, `--base`, `--issue`, `--issue-file`, `--note`, `--oracle`, `--reference`, `--check`, `--split` | Ingest a case with its pinned repository, request, oracle/reference, checks and development/regression/holdout split. |
| `autocode arena` | `--cohort`, `--arm`, `--agent-cmd`, `--agent-model`, `--answers-file`, `--runner`, `--candidate-entrypoint`, `--option`, `--fixture`, `--i-authorize-live-model-spend`, `--approve-benchmark-plans`, `--timeout`, `--oracle-timeout` | Run/reconcile/report/propose controls: cohort, benchmark arm (`autocode`, `single`, `fresh-review`), single/review agent command and model, scripted answers map, runner checkout (for `run` and `reconcile`), explicit candidate CLI entrypoint tokens (`--candidate-entrypoint`), repeated child options, fake or explicitly authorized live run, plan approval and deadlines. |
| `autocode arena` | `--markdown`, `--out` | With `scorecard` or `paired`, print or write the Markdown benchmark scorecard or paired report table. |
| `autocode arena` | `--baseline`, `--candidate` | Cohorts to compare (`compare` promotion gate or `paired` side-by-side report). |
| `autocode arena` | `--report`, `--reviewer` | Annotate a completed attempt from an attribution JSON report; an explicit independent reviewer is required to confirm a diagnosis. |
| `autocode unattended --analyze` | `--analyze`, `--run-dir`, `--workspace`, `--out` | Read-only run analysis; optionally save its evidence report in `--out`. |
| `autocode changeset` | `--run-dir`, `--target`, `--workspace`, `--set-token`, `--in`, `--reason`, `--message`, `--json` | The source run (with every other action: any run of the change set), the repository as its `scope.external_parts` names it (with `reopen` and `pr-body`: the run to act on), the registered project to start the linked run in, the `approval.set_token` that `status` showed (`-` reads `AUTOCODE_CHANGESET_TOKEN`), the run whose workspace the integration command runs in, a waiver's reason, a follow-up's text (default: the failed check's output), and JSON output. Arguments after `--` are the linked run's run options with `link`, and the integration command with `check-command`. `order` takes every run's repository name, first to merge first. |
| `autocode bridge` | `--once`, `--project`, `--poll-seconds`, `--json` | With `run`: one poll then exit (for tests and cron-style operation), the persistent checkout to build in (default: `AUTOCODE_BRIDGE_PROJECT` or the daemon's directory) and seconds between polls (default 10, or `AUTOCODE_BRIDGE_POLL_SECONDS`); with `status`, JSON output. See [Channel bridge](channels.md). |
| `autocode report-check` | `--spec`, `--schema`, `--stage`, `--workspace`, `--json` | Runner-written validation spec JSON, or standalone stage schema, stage name and workspace root; structured JSON validation output. Reads a file or stdin (`-`) without mutating files or `state.json`. |
| `autocode usage` | `--workspace`, `--since`, `--all`, `--json` | Project workspace containing `.autocode/usage.jsonl`, inclusive `YYYY-MM-DD` UTC start date filter, all registered projects (`--all`), and machine-readable JSON output. `list` (default) shows per-run ledger rows; `report` (or `--all` / `--since`) adds outcome splits, rejection breakdowns, first-interaction latency, prompt/cache overhead, and `docs/efficiency-targets.json` status. `quota` shows the burn, the wasted burn and the last 5 hours and 7 days per Claude, Codex and other pool, by role, model and level, as API-equivalent weights rather than a bill or a plan share, with a what-if of cheaper same-pool routes the ledger itself proves ([Where plan quota went](cost-reporting.md#where-plan-quota-went)). `scoreboard` counts, per backend, job, model and level, the attempts on live, completed runs that were right the first time, sent back by a later stage or rejected, with a 95% range and the burn per run, split by plan size; it changes no route ([How each model did at each job](cost-reporting.md#how-each-model-did-at-each-job)). `stats` counts, over live runs, the findings the Tester, Completion Reviewer and runner checks raised and how they ended, plans and Builder work sent back, regression proofs that refused a change, and answers that cited checks that never ran, with no estimate of time or money saved ([What the checks caught](cost-reporting.md#what-the-checks-caught)). |

## Terminal chat

Run `autocode chat` to open the terminal chat. On macOS or Linux you can also
use the [low-memory setup](#low-memory-terminal-chat) below.

`autocode chat --execution durable_local "YOUR TASK"` opts a new run into the
[durable local worker](task-run.md#durable-local-workers) mode on a supported
persistent Linux host. The core checks an existing systemd user manager (254+)
and existing linger policy; it never configures them. Normal quit, Ctrl-D,
terminal closure and SSH disconnect leave that worker running. Reopen with
`autocode chat --run-dir RUN`. Repeated Ctrl-C requests only the current boundary
pause, without escalating to worker termination. This does not change ordinary
owned-worker behavior or migrate saved runs. While the current view advertises
durable detach support, `/open`, `/new`, `/tab` and the tab keys are available
during work. The worker being left continues independently. Returning to an
idle boundary reads status and waits for explicit Continue.

Within this terminal session, each of the most recent 32 run identities keeps
its transcript, unsent draft and cursor, scroll, log filter and panel choices.
Titles are display text; workspace and run paths select the context. Switching
always reads fresh core status before a decision. A changed question or plan
keeps its earlier draft in input history for explicit recovery with Up, rather
than filling the new question automatically. Pending restore confirmations and
queued keys never transfer between runs. If a target disappears or cannot be
read, Enter retries its status and `/runs`, `/open` or `/tab` selects another;
typed text cannot submit a task decision while status is unavailable.

Each new chat talks with you in the folder you opened it in, and plans and builds on a branch
of its own (`--build-in-worktree`): Requirements reads the folder as it is; before the Planner,
the run moves to a new task worktree under `.autocode/worktrees/` and an `autocode/<task>-<id>`
branch made from your last commit, and plans and builds there. Your folder is not written, a
pull or commit there while the plan waits for you does not send the plan back for another
review, and two chats in one folder no longer wait for each other. The chat says once, where it
moved, which branch it works on and which uncommitted files it left out; uncommitted changes and
ignored files (installed dependencies, local settings) are not part of it. Review and merge the branch when it is done; AutoCode never merges it.
A folder outside Git is made a project first and builds in it, as before; a folder of code there is made a repository where it is, with none of your files committed, and the chat works on those files ([task runs](task-run.md)). See
[Task lanes](task-lanes.md#multiple-tasks-in-one-project).

`/new` opens a local request composer; no core run or tab is created until a
brief is submitted. An empty request returns to the original context. Unsent
drafts and view choices live only in this TUI process. After restart, saved
core conversations, registered runs and existing project input history remain;
session drafts, scroll and filters do not.

`autocode chat` is the terminal client of the [task-run interface](task-run.md),
and reads only
`autocode --status`, `autocode runs --json` and `runs --all --json` (your chats, in this project and every registered one) and
`autocode modes list --json` (a new run's mode), shows the conversation the view
carries (`view.chat`), and acts
only through the view's named actions: `next_command`, the `chat.input` message
offer and the `pause` offer. The rules it reads them by are in
`tools/autocode_client_actions.py` and the headless conformance client:

- **Requirements** asks in its own words; you reply in yours, and confirm the
  understanding it summarizes with `y`. Before the plan is prepared the chat shows the
  core's spend confirmation (`review.spend_confirmation`: what planning spends) and
  asks `Prepare plan? [y/N]`; anything but yes sends nothing. A mode that could plan at
  once (`spend_confirmation` `start`; the core lists none since `quick` was removed on
  2026-10-22) would ask `Start it? [y/N]` before the run starts instead.
- **A question** with options takes the option's number or your own answer; Enter
  takes the proposed default when there is one.
- **The plan** is shown from `displayed_plan` and approved with `y` only while its
  token is still the one shown; anything else you type is sent as plan feedback.
- **A stop only you decide** (a pause, a stopped job) says why and continues only
  on your `y`; a Resolver request takes your reply.
- **When the run completes** you can type a follow-up, or press Enter to finish.

```sh
autocode                            # in a terminal: pick up the open run, or ask what to do
autocode chat "Add a --verbose flag to greet.py"
autocode chat                       # the same as plain autocode in a terminal
autocode chat --mode full "Fix the README typo" -- --engine claude
autocode chat --line                # the line-by-line prompts, even in a terminal
```

In a terminal the chat takes the whole screen: a wordmark splash, the conversation
in a scrollable transcript with a colored label for each speaker
(`PgUp`/`PgDn`, or mouse wheel/trackpad over the transcript), the current question or activity above a boxed composer, and a
hint bar. The composer is labeled **New chat** when typing there starts a run and
**Reply** when it answers the run (`Up`/`Down` for history, `Ctrl-W`/`Ctrl-U` to
edit, `Enter` to send, `Ctrl-D` to leave). The composer wraps a long reply and grows
to six rows; `\` then `Enter` starts a new line, and `Up`/`Down` move between its
lines before walking history. A paste stays in the composer as one
reply, line breaks included, until you press `Enter`. A plan, a question or a stop is shown
where it is asked, and `Ctrl-C` keeps its meaning: the first asks the run to pause
after the current step, the second interrupts it. When the chat ends, its last words
stay on the terminal: an error, where to pick the run up, or the command a stop
leaves for you to run. `--line` keeps the plain
prompts, and scripts get them automatically when there is no terminal.

The row under the transcript says what the run is doing while you wait. After your first
message it names the part of the start you are in — `Starting the run · preparing the run
· on OpenCode · Full · 4s`, then `resolving which model each stage runs` — because a new
run saves its first checkpoint only after those two steps. The seconds count the whole
start, not the phase. From the first checkpoint the row comes from the run's status view
as before (`Requirements working`), and the side panel's stage pipeline appears with it.
A start whose launcher stopped with no checkpoint says so instead of waiting.

At a question with options, the option's number or its exact label answers it;
any other reply goes to Requirements as feedback, which reopens the question. A
reply that names an option and says more (`Option 1, because …`, `Keep the
baseline, and add tests`) is not guessed at: the chat says which option it names
and that the whole reply would otherwise be feedback, then takes the number to
answer with that option or `Enter` to send the reply as typed (#2592).

The default screen has one scrolling conversation. Your messages, AutoCode's
questions and plans, and the agents' plain-English progress updates appear there
in order, each progress entry labeled with its stage. Updates to the same streaming message replace it in place. Reading
older messages keeps your scroll position as new progress arrives; the composer
stays at the bottom.

While an agent works, its latest two plain-English progress notes also stay above
the composer in a short rolling view, including while you read earlier messages.
Short terminals show only the newest note or give all the space to the conversation
and input. Questions and the optional agent-details pane replace this rolling view.
It uses existing public progress messages and makes no extra model calls.

The conversation uses the full terminal width by default. The input stays above
a compact footer showing the current stage, cost and token totals; usage takes
priority over keyboard hints when space is limited. `/panel` opens a side panel
with the current stage, any decision needed and compact task/check counts.
The stage name remains visible while waiting for an answer.
It has no scrolling activity log. `/details`, `/plan`, `/tasks` and `/log` show
the full details in the conversation. For a task spanning repositories, **Task
usage** remains the cumulative cost and tokens across the conversation,
repository work and retained joint attempts. A `+` means the figure is incomplete;
`tokens pending` means no token count has arrived yet. Switching repositories
never resets the task total.

Progress comes from the public view's `chat.log`. Commands, reasoning and
transport counters do not appear in the default conversation. A raw structured
report appears only as a neutral receipt; it is not a validated plan or proof.
While a stage runs, each working agent's newest thought is one live line under
the conversation (`Planner · thinking`); when the stage ends, that section folds
into one line of history saying how many thoughts there were, and `/live NAME`
unfolds them (#2699).
Use `/live` to open an optional agent-details pane with readable thinking and
messages, `/live tools` for commands, edits and tool history, `/live thinking`
for reasoning alone, or `/live messages` for messages alone. `/live off` closes
that extra pane without stopping ordinary progress updates in the conversation.
Detailed logs retain the last 500 entries. Everything shown is display only:
a progress message is not verification, and a command shown is not a passed check.

After coordinated work stops at a saved cancellation boundary, the full-screen chat
stays open. `/runs`, `/open` and `/quit` remain available; typed messages use only
the current task's public message offer and do not resume the work. The line client
still exits with status 2 at that boundary.

Type `/` in the composer for commands, at a question or while AutoCode works. The
menu narrows as you type; `Up`/`Down` choose, `Tab` completes and `Enter` runs the
highlighted one:

| Command | What it does |
| --- | --- |
| `/plan`, `/tasks`, `/log` | Show the requirements, the task list or the run's log in the conversation |
| `/details` | Why the run is where it is, verification and recovery evidence, recorded timings, cost coverage, token usage, actual attempt routes and saved routes for future attempts |
| `/why` | What went wrong in this run, oldest first: each rejected answer, rewritten report, Builder sent back for untested lines, stage handed to the Investigator and Resolver decision, with the stage, the problem, what AutoCode did next and what the Investigator found. When the Investigator or the Resolver ran, it also says when and why AutoCode calls each one |
| `/spend` | Where the run's model spend went: each job's cost and share, the token split (new input, cache writes, cache reads, output) and how much input came from the cache; what was spent again (failed attempts, jobs that ran more than once, report repairs); and the Builder's spend, which stands in for one model building the change alone, beside what the planning and checking stages produced (criteria accepted, tests that fail before and pass after, checks rerun clean, broken lines caught, blocking findings, problems handled). The side panel's Spend section shows the Builder's share, the costliest jobs, cache use and waste |
| `/diff` | List the saved code steps with the files each changed; `/diff N` shows the files and the diff changed since step N, and when nothing has changed since step N (the newest step of a finished run), what step N itself changed |
| `/undo N` | At a question: go back to saved step N. It shows what differs and asks first; yes makes a new run on a new branch, your branch and its later work stay as they are, and the chat carries on with the new run, which checks every requirement again |
| `/changeset` | For a run linked with runs in other repositories (`autocode changeset link`): every run of the change set and its state. Once every run waits on a complete plan it shows each plan and asks before approving them together; once every run is complete and an integration check is due it asks before running it. Nothing else is offered: linking, the check command, waivers, reopening and the merge order stay `autocode changeset` commands |
| `/runs` | Your chats in every project, open and finished, grouped by project: this project first, then the others by their latest activity, newest chat first in each. Each shows its request, its state and when it last moved; a chat whose run was removed is left out and counted. Chats of one change set are marked and listed together at the end. Also at the first "What do you want done?" |
| `/open N` | At a question, or during detachable durable work: open chat N from `/runs`, restore its session context and read current status before carrying on. The chat left keeps its worker lifetime |
| `/new` | At a question, or during detachable durable work: compose a new request (also `Ctrl-T`); an empty request returns to the original chat |
| `/tab N` | At a question, or during detachable durable work: switch to tab N (also `Ctrl-←`/`Ctrl-→`); a tab Ctrl-T opened can be left the same way before its request is sent, since nothing runs there. Once a session has two chats, a tab bar under the header lists them with a mark for each: `●` working, `!` needs you, `✓` done |
| `/repos [PATH]` | Show configured source roots and discovered repositories. `/repos PATH` adds a folder once, as `autocode registry` does from the shell: a Git checkout with `registry repositories add`, any other folder as a source root with `registry roots add`, searched for the checkouts under it. A relative path is taken from the chat's project; `~` is your home. A chat already started keeps the sources it began with, so `/new` starts one that searches the added folder. A new chat started in a folder that is not a Git checkout but holds checkouts (in it or one level down) adds that folder this way itself. Bugs need no per-task repository list. See [multi-repository setup](multi-repo.md#automatic-bug-fixes-from-terminal-chat). |
| `/mode [ID]` | The modes the core lists (`autocode modes list`; only `full` since 2026-10-22), and which one new chats start in; `/mode ID` changes it for new chats only, and a saved mode the core no longer lists gives way to its default |
| `/engine [NAME]` | The engine new chats run on: `opencode`, `codex` or `claude`, for subsequent runs |
| `/connect [NAME check\|login\|setup\|use]` | The backends `autocode connections list` reports, with their state. `check` runs the connection's own check; `login` and `setup` hand the terminal to the backend's sign-in or AutoCode's setup and bring the chat back afterwards; `use` makes new chats use it. Only an action the connection offers is run |
| `/stages [STAGE N LEVEL]` | Each stage's model and reasoning level for new chats, from `autocode stages list --json` ([Choosing each stage's model](models.md#choosing-each-stages-model)). In the full-screen chat it opens a drawer with one list per stage: Up and Down move, Enter opens the stage's models (one the stage may not run is shown with the reason and cannot be picked), then that model's reasoning levels, and saves the choice; Esc goes back. The line-by-line chat lists the stages with numbered models and takes `/stages builder 2 medium`. It lists the backend new chats run on (`/engine`, `/connect … use`). Chats already started keep their own |
| `/panel` | Show or hide the side panel |
| `/live [NAME\|thinking\|messages\|tools\|all\|off]` | Open or hide the optional agent-details pane. Ordinary progress is always in the conversation; the pane defaults to readable thinking and messages from every agent, as does `all`. `tools` shows retained commands (including failures), edits and tool history; `thinking` shows only reasoning and `messages` only messages. Transport token/character counters are omitted. A name (such as `M2` or `reviewer`) filters thinking and messages by agent; `off` hides the pane. Where the terminal is too short, the newest entries are printed in the conversation |
| `/attention` or F8 | Inspect current saved questions, decisions and completed turns across registered projects, even before selecting a chat. `a` acknowledges the selected alert, Enter opens its chat, `r` requests a refreshed snapshot and Esc returns to the original draft and cursor. Acknowledgement leaves the task's answer or plan approval pending. Unavailable inventory and unknown read state remain visible. |
| `/pause` | While AutoCode works: ask it to pause after the current step, as the first `Ctrl-C` does |
| `/help` | List the commands |
| `/quit` | At a question: leave the chat; the run stays as it is |

A new chat opens on a welcome with a few example requests, and its status row reads
"New chat" until something is sent. From the Enter on, one row above the reply box says
what is happening now and updates in place: "Starting the run…" while its first status
reads land, then the working stage ("Requirements working · last output 3s ago"), then
"AutoCode has a question for you…" in the moment before a question's box opens. While
that row shows, the header does not repeat it. Text typed while AutoCode works stays in
the box: Enter there says it is not sent yet (unless the run offers a message), and a
question any text answers opens with it, while a plan approval or a choice never takes
text typed before it was shown. When a run finishes, the chat names the
files its saved steps changed, then the files its acceptance tests are in (named apart, since the
Tester may have bound a test that was already there), and points to `/diff`. The F8 badge counts alerts from
other chats; the question on screen is not counted again.

A run recovers from most failures on its own, and the chat says so as it happens, once each:
a `Recovery ·` notice names the stage, what went wrong and what AutoCode did about it, such as
"Builder stuck", the rejection that caused it, and "AutoCode called the Investigator, which found
the cause, and the Builder tried again with its advice." That last sentence names what actually ran
after the Investigator: when the stage has not run again it says so ("the Builder has not run again
yet"), and when AutoCode only re-checked the Tester's saved tests it says that instead. A chat opened on a run that already
recovered says how many times in one line instead of replaying them. `/why` lists the complete recovery history with times. These come
from the view's `recoveries` ([task-run interface](task-run.md#what-went-wrong-recoveries)).

What the chat put to you is said once: a question or the understanding you
approved is not repeated when the run records your answer, and once you approve
a plan its record reads only as its heading (`Approved plan · revision 2. /plan
shows it.`). A message's fenced code blocks are drawn as code under a rule naming
their language, `code` and **bold** spans are drawn without their marks (what you
typed is shown as typed), and `/diff N` colors its patch: file headers, hunks,
added and removed lines.

`/details` lists the stages the run has launched,
each with its state (`✓` done, `●` working, `↻` on a later attempt, `✗` failed), its
time, its accounted cost, which attempt it is on (a report repair counts as the repaired stage's next attempt;
a stage that ran again after succeeding, such as a second review round, says how many times it ran), and on a second row the model and
reasoning level it ran on and the tokens it used (`+` when some usage is unreported).
The footer and optional side panel carry the run's accounted total and how long its
stages have worked in all (`worked 42m05s`: every attempt's own duration added together,
the working one counted to now, time waiting for a person left out); with more
than one chat open the header adds a session total over the open chats, leaving out
what a run restored from a saved step carried over. A stage on its second attempt or
later after one that did not succeed takes the status row, with that attempt's reason
and, when the core reports it (`progress.retry`), how many more failures it allows
before the stage stops: `2 tries left`, `last try`. While a supervised stage works, the
status row also says when it last wrote anything (`last output 12s ago`, from
`chat.last_output_at`) and, after two minutes of silence, warns `no output for 4m05s`:
the one cue that tells a stalled stage from a busy one before it fails. In a
total, `+` marks the figure that is a floor: `$0.42+` when some cost is unaccounted,
`184k+ tokens` when some usage is unreported.
These come from the view's `usage.accounting.attempts` and `cost`. The Usage summary
also names the run's spending cap (`$1.73 of $5.00 · 843k tokens`). The Verification section
appears once the run has finished or recorded a review, since before then the
delivery is always unverified; `/details` keeps the evidence either way. Full requirements and tasks remain available through `/plan` and `/tasks`.

The side panel's Usage summary shows the accounted subtotal and any configured
cap, marking incomplete figures with `+`. `/details` shows missing prices or usage
and active/pending attempts, and separates
provider-reported figures, dated-table estimates and historical comparison estimates;
subscription/API-equivalent estimates are not the subscription invoice. Cache and
reasoning counts are shown as subsets of input and output, never added twice.
Historical attempt models and efforts come from their launch records, while saved
routes describe future attempts. Missing fields in older cores remain unknown.
Displaying this information calls no model and changes no route, cap or workflow.

The header keeps a last-read status visible while you read history; new background
messages do not move the history viewport. If the current tab's read fails, the
header says the previous read is being shown. It separates the viewer's successful
read age (local monotonic time) from the core snapshot's sample time. `/details`
shows the full sample timestamp and opaque checkpoint/workspace/run identity.
Missing or mismatched optional metadata stays unknown. A new poll can refresh
the local receipt while the core checkpoint stays identical; neither timestamp
is a worker-liveness check, evidence acceptance or meaningful work progress.
Failed reads retain the last snapshot under a last-known label; a fresh read
clears that read error. No ETA or completion percentage is inferred.

A Plan path section appears for a bug-fix run that recorded which planning path it took (the
status view's `stage_policy`, [compact planning](adaptive-planning.md#compact-planning-for-bug-fixes)):
`compact: Planner draft omitted` with what covers the omission (the runner's draft, the Plan Reviewer,
your approval, the regression proof), or `full: every planning stage runs` with the first reason the
full path was kept, and where a review fell back to it. `/details` lists every reason, the decision
rows and the hashes the decision rests on. It renders the core's record and offers no action.

The Verification section and `/details` distinguish the core's current delivery
gate from report inspection. A recorded PASS can be unchecked or stale, and a
verified delivery can still have a report not explicitly inspected by that status
request. Criteria show their recorded results, supplied coverage state, pending
human acceptance and evidence references. Retained edits and successful commands
alone do not establish accepted evidence. Recovery details show the core's reason,
retained work and offered actions; `/diff` remains the way to inspect saved changes.
Recorded execution, observed interval wall time, current-attempt duration and
answered-request waiting are shown only where the core supplies those measurements;
missing durations stay unknown, and overlapping categories are not added together.

A command never answers the question that is waiting. To send a reply that starts
with `/`, type `//`. `/diff` and `/undo` take only the `compare`, `step` and `restore`
actions the status view names for a saved step ([Saved code
checkpoints](task-run.md#saved-code-checkpoints)); the view offers going back only
at a pause it can restore from, and `/undo` says why when it cannot.

The first screen says what a new chat starts with (`New chats: Full · OpenCode`). A
choice made with `/mode`, `/engine` or `/connect … use` is kept for the project in
`.autocode/chat-settings.json`; options after `--` on the command line take its place
for that chat. While Requirements writes its reply, the reply grows on screen as it is
written (the view's streaming message). The terminal rings its bell when AutoCode has
worked and now needs you, and a chat you opened earlier in the session is checked while
AutoCode works: when it starts to wait for you or finishes, the chat says so.

`autocode` in a project with earlier chats says how many there are. `Up`/`Down` recall
your earlier requests and messages in this project, across chats: they are kept, the
last 100, in the project's `.autocode/chat-history.jsonl` once a run has made that
directory (a bare `y`, `n` or option number is not kept).

The older inline chat (`--chat`, the default when `autocode "TASK"` runs in a
terminal) still works and is being replaced by this client. Scripts that call plain
`autocode` without a terminal are unchanged.

### Low-memory terminal chat

By default, terminal chat keeps a Python helper alive to reuse workspace
snapshot hashes between status reads. To use short-lived reads for one chat,
run `AUTOCODE_SOURCE_HOST=0 autocode chat`. Cold status reads can take
longer in large workspaces. [How the warm CLI host works](task-run.md#warm-local-cli-host)

The measured setup also used Python 3.12. Create the environment once from an
AutoCode checkout at the revision you want to run.

```sh
python3.12 -m venv "$HOME/.venvs/autocode-tui"
"$HOME/.venvs/autocode-tui/bin/python" -m pip install .
```

For a reusable shortcut, save this script as `autocode-tui` in a directory
on your `PATH` and make it executable with `chmod +x autocode-tui` from that
directory. If you already have a Python 3.12 AutoCode environment, use its
`bin/autocode` path here and skip installation.

```sh
#!/bin/sh
export AUTOCODE_SOURCE_HOST=0
exec "$HOME/.venvs/autocode-tui/bin/autocode" chat "$@"
```

Run `autocode-tui` from your project. It accepts the usual chat arguments,
including a quoted task or `--run-dir RUN`. Use `autocode chat` to return to
your usual setup.

On an Apple M1 Max, AutoCode 0.10.2 (`5835efc75`) ran the same scripted task
three times per setup in an already-open VS Code integrated terminal. Each number below is the median of
the three runs, measured above the idle editor and terminal. Typical memory
is the median during a run, including its 12-second wait for approval.

| Terminal chat setup | Typical | Waiting for approval | Peak |
| --- | ---: | ---: | ---: |
| Python 3.14, warm helper | 229.3 MiB | 144.2 MiB | 334.2 MiB |
| Python 3.14, helper disabled | 180.9 MiB | 91.6 MiB | 332.0 MiB |
| Python 3.12, helper disabled | 157.3 MiB | 76.0 MiB | 285.7 MiB |

## Unattended callers (agents)

`autocode unattended` (or the internal compatibility wrapper
`autocode unattended` / `scripts/autocode-unattended` from a checkout) runs AutoCode
for another agent without letting that agent make the operator's decisions. It takes
AutoCode's own arguments but refuses every decision or recovery flag (`--answer`,
`--delegate*`, `--approve-*`, `--resume-paused`, `--retry-*`, `--feedback`, `--follow-up`,
`--accept-completion`, `--close-finding`, `--close-reason`, `--resolver-response`, …, including
abbreviations) and every flag that sets operator policy instead of a person: `--skip-requirements`
(answers Requirements questions by default), `--skip-to-build` (approves the plan),
`--allow-uncontained-tools` (lifts the tool boundary) and `--accept-source-edit`. Setup, routing
and start-time budgets (`--max-seconds`, `--unlimited-iterations`, model flags) stay allowed. The two
classes are `DECISION_FLAGS` and `START_FLAGS` in `tools/autocode_decision_flags.py`; a test fails
when a parser flag is in neither, the command word `resume` (on a paused or blocked run it stands for
`--resume-paused`; a bare relaunch still continues a run that is not paused)
and the `intervention`, `tasks`, `ui`, `registry`, `capture` and `compare-baseline`
subcommands. It forces `--no-chat` with no stdin, and when AutoCode stops it prints
`--status` and tells the caller to report and stop. Exit codes are AutoCode's.

When a run completes, the wrapper prints the command to analyze it:
`autocode unattended --analyze --run-dir RUN [--out DIR]`. That launches no stage; it
reads the saved run and reports the outcome, each acceptance criterion with its
recorded status and evidence, findings, stages (role, time, exit, tokens, report
path), cost by role (model calls, seconds and tokens per role, with report-format
repair calls counted separately), and the code changes against the task's base commit,
including new untracked files, plus a summary of the run's always-on [activity log](execution.md#activity-log).
`--out` saves `analysis.md`, the full `changes.diff` and a copy of `activity.jsonl`.

To lock a Claude Code agent to it, launch the agent from a copy of
[`examples/agent-operator`](../examples/agent-operator): its `.claude/settings.json`
allows only `autocode unattended` and read-only tools, denies edits and other
AutoCode or provider commands, and uses `dontAsk` so anything else is refused
without a prompt. Its `CLAUDE.md` has the agent report stops verbatim and, after completion,
analyze the work read-only. Keep that directory outside the target workspace.

## Exit codes

| Code | Outcome | When | What `--json` prints |
| --- | --- | --- | --- |
| `0` | `completed` | The task completed: `view.done` is true. | The status payload; with `result` when the invocation also acted. |
| `0` | `saved` | A user action (an approval, answer, review decision, feedback and the like) was saved. | The status payload plus `result`, whose `saved` is true. |
| `0` | `read` | A read printed what it read: `--status`, `runs`, or `events` without `--follow`. | That output; `--status` prints the status payload. |
| `2` | `stopped` | The run stopped short of completing: it waits on a person (a question, an approval, a review, a requested pause) or on its environment, a provider or AutoCode. `view.pause_category` says whose action it needs and `view.next_command` what answers it. `wait` also exits 2 for a stopped run, and for endings that are not stops (below). | The status payload; with `result` unless the run printed the payload itself as it stopped. `wait --json` prints its own outcome object instead (below). |
| `2` | `refused` | The input was refused and not saved. A new run refused for a setting may already have created its task worktree and branch (without `--in-place`). | For a refused action on the loaded run, or a setting the run's configuration refuses (such as `--single-model` or `--spec-first` on a saved run, or `--allow-uncontained-tools` where it does not apply; the `--json` option above lists more), the status payload plus `result`, whose `error.code` is `input_rejected`; for a refusal before the run loads, or a setting refused before a new run's first checkpoint, that `result` alone. A refused setting still ends stderr with `autocode: …`. A native visual run saves a refused setting as a `PAUSED_INVALID_OUTPUT` pause instead (`stopped`, `error` null). |
| `2` | `usage` | The arguments did not parse, or a later check of them ended with argparse's error. | Nothing on stdout: argparse's usage text on stderr. |

`autocode wait` only watches a run, and its `outcome` says why the wait ended. It exits 0
for `complete`. It exits 2 for `needs_you` (the run waits on you) and `stopped` (the run
stopped otherwise), and also for three endings that are not stops of the run:
`controller_lost` (the saved status says RUNNING but nothing owns the run), `timeout`
(`--timeout` elapsed first) and `unreadable` (the checkpoint could not be read). It also
exits 2 when it cannot tell which run to wait on (none is saved, or several are and no
`--run-dir` names one), with `autocode wait: …` on stderr and nothing on stdout. Otherwise
`wait --json` prints that outcome object (`outcome`, `status`, `reason` and, when it has
one, `next_command`), never the status payload.

`tests/test_json_contract.py` holds the CLI to this table on a fake run that stops only to
wait on you (`view.pause_category` is `your_decision`): at a requested pause
(`--pause-after-stage`), a question, the plan approval and a human review, then it
completes. At each stop the test runs `--status`, a plain relaunch, the command
`view.next_command` offers (resume, answer, approve the plan, approve the review), that
command with stale tokens, `wait --json`, `runs --json`, `events` and a usage error. It
validates each status payload the main command prints under `--json` or `--status` against
[status-view.schema.json](schemas/status-view.schema.json), and the lone `{"result": …}`
against its `properties.result`. It validates each `events` line against
[run-event.schema.json](schemas/run-event.schema.json), and checks that `wait --json` and
`runs --json`, which print their own shapes, report the same status and `next_command` as
the status view. The fake run never stops for its environment, a provider or AutoCode.
`tests/test_json_output.py` covers those: the iteration and time limits (AutoCode), and a saved
auth or rate-limit pause (`your_environment` / `model_or_provider`) under `--status` and `--json`.

Because 2 has several meanings, scripts should prefer `--json`: `view.done`, `view.needs`
and `view.pause_category` say which outcome it was, and after an action `result.saved` and
`result.error.code` say whether it was saved or refused. The exit codes stay 0 and 2 for
compatibility.

### Subcommand exit codes

Subcommands exit 0 on success, 1 on a domain check or operational failure, and 2 when a run stopped short, input was rejected, or command arguments failed parsing. Under `--json`, results or error codes are reported in structured JSON.

| Subcommand | Exit code 0 | Exit code 1 | Exit code 2 |
| --- | --- | --- | --- |
| `autocode plan` | Plan exported, verified matching front matter (`--check`), or rendered (`--render`). | — | Stale plan text (`stale_plan_text`), missing plan error (`plan_error`), or usage error. |
| `autocode prune-run` | Settled evidence bytes pruned (`--yes`) or listed in dry run. | — | Active stage refusal (`stage_active`), or usage error. |
| `autocode merge` | Worktree branch fast-forward merged into base. | Merge refused (branch not delivered or diverged). | Ambiguous worktree argument, or usage error. |
| `autocode pr` | Checked, or pushed and the pull request opened or updated. | Refused, nothing opened (not done, no run branch, source changed since validation, no GitHub remote, GitHub refused). | Usage error. |
| `autocode verify` | No defect found, or nothing changed; with `--show CHECK_ID`, the saved check had no defect. | A test the change breaks, a changed test that fails, or a blocking finding of the review; with `--show CHECK_ID`, the saved check holds a defect (its own status). | Not a Git checkout, an unknown base, an unreadable project setting, a bad `--files` or multi-line `--goal`, a snapshot Git refused, an id that is not a check (`--show CHECK_ID`), or usage error. |
| `autocode simplify` | Simplified, no safe simplification, or nothing to simplify. | — (exit 20, not 1: the baseline tests are not green, or there is no test command) | Not a Git checkout, an unknown base, bad `--files`, `--apply` refused, or usage error. |
| `autocode clean-worktrees` | Completed worktrees removed (`--yes`) or listed in dry run. | Worktree removal failed with error. | Usage error. |
| `autocode checkpoint` | Checkpoint inspected (`--compare`) or restored (`--restore`). | — | Checkpoint refused (`checkpoint_refused`), or usage error. |
| `autocode tasks` | Flow completed (`COMPLETE`) or dry-run validated. | — | Flow stopped (`PAUSED`, `WAITING`, `BLOCKED`, `FAILED`), or usage error. |
| `autocode wait` | Watched run completed (`view.done` is true). | — | Watched run stopped (`needs_you`, `stopped`), timeout, lost controller, or usage error. |
| `autocode doctor` | Environment, engines, tools and dependencies are ready. | Check missing or not ready. | Usage error. |
| `autocode models` | Models available and default routes verified. | Missing required default model route. | Usage error. |
| `autocode probe` | The estimate was shown, or the probe ran and saved its results. | — | Usage error, a cap that is not more than 0, a Planner or Builder candidate no `--checker` of another family may check, a Builder probe without `--planner`, or a Plan Reviewer probe without `--planner` or with no candidate of another family than it. |

See also: [Install](install.md) · [Workflow](workflow.md) · [Execution](execution.md)

## Exact tool output

Use `--tool-output-mode raw|conservative` for AutoCode capture/file-read display.
`autocode output read FILE` returns exact sections with retained originals;
`autocode output retrieve SHA256 --raw` recovers exact bytes. See
[exact output transport](exact-output.md) for options, recovery and measurement
limits. Native provider tools keep their existing behavior.

A failed read-only workflow job exposes an exact `retry_job` action in status.
After inspecting the archived attempt, retry with `--resume-paused
--retry-failed-stage --job-retry-token TOKEN` using its current
`needs.job_retry_token`. Plain resume does not repeat the job. Unrestored source
blocks retry until the exact original source is restored. The CLI verifies file
bytes, modes and Git HEAD even when a capture artifact is missing; changed
model/limits still invalidate the retry. An attempt with no saved original
identity cannot be retried, whoever stopped it: status shows `continue`, and the
next plain resume ends the run with that recorded cause (`no_source_identity`).

A stop with nothing for a person to decide is AutoCode's, not a retry button. A job that
exited without a report, hit a provider error, a rate limit or a capacity failure, or found
its provider's database locked is retried once on the same model and deadline, as the
provider-error retry below is. When it stops that way again, its tool was denied a
directory outside the project, or the attempt saved no original source identity, the run
ends with a recorded `could_not_finish` outcome naming the cause, the attempt and its
automatic retries (`autocode_job_end`, `autocode_job_failure.conclude`). A checkpoint saved
at such a pause shows `needs.kind` `continue`; its next plain resume takes the one retry,
under the same source and configuration checks as an exact retry, or records the end. A
model question, a stop a person made and a source a person changed since the attempt stay
as described here.

A workflow job stopped by its hard stage deadline first settles that itself
(#2605): AutoCode retries it on the same model with the stage deadline doubled,
never past the run's remaining total time, at most twice for that job in a run, and
under the run's money cap. Each extension belongs to that job's retry alone: the
run's own stage limit stays as set, so other stages keep it (#2823). It is recorded
with its reason as a runner `automatic_job_stage_deadline_extended` event, and the
job's exact retry keeps the last deadline it ran on. No question is asked. Only when no extension is left, or the
total time cap leaves no room, does the job pause as below, for its exact retry on the
same model: a stage-deadline stop asks no model question and takes no model answer.

A workflow job whose provider ended the stream on the provider's own API error row
(an `APIError` that is not a quota, rate limit, capacity, refusal, output or context
limit, or authentication failure, such as a gateway's `400 Connection prematurely
closed`) is retried once on the same model and deadline, under the run's caps. It is
recorded with its reason and cause as a runner `automatic_job_provider_error_retry` event. A
second such stop of that job in the run ends the run with a recorded outcome. An
external-directory denial is named only from OpenCode's own `permission requested:
external_directory` line, never from a mention of the word in the job's work.

For an authenticated hard stage timeout that still paused, an operator can preserve the selected
model and save a larger finite deadline with `--job-retry-token TOKEN
--max-stage-seconds N`, without resume or retry flags. This changes only that
deadline, leaves the job paused and issues a fresh retry token. It preserves total
time and money caps, usage, approved plans and source bindings. It refuses idle or
tool timeouts, a stale attempt/source/token, a non-increasing deadline and mixed
configuration changes. Inspect fresh public status, then retry separately with
the new token. This is a public CLI recovery; the status view does not yet offer a
deadline editor to clients.

A failed Builder classification can also offer `retry_job` for the Investigator
at `PAUSED_BUILDER_CLASSIFICATION`. Inspect `needs.retained_evidence` and use the
current `needs.job_retry_token` through `AUTOCODE_JOB_RETRY_TOKEN` with
`--resume-paused --retry-failed-stage --job-retry-token -`. Run this retry
separately from feedback, approval, source acceptance or abandonment. It starts
one fresh read-only investigation of the same task, contract, source and failure;
any queued Resolver proposal stays unassigned until the normal classification
policy accepts the new diagnosis. Previous failures, repair counts, approvals,
Builder allowances and time limits remain in force. When the milestone's
classification allowance or the retained report's failure and repair limits are
spent, or the Investigator is disabled, nothing automatic can classify the failure
any more: the run ends with a recorded `could_not_finish` outcome naming the failure,
the classifications used and the cause (`view.recovery.outcome`), and asks nobody to
edit the plan. A checkpoint saved before this, including one that discarded its failed
request, shows `needs.kind` `continue`; its next resume records the same outcome.

If an exact job retry consumes a queued Stop or boundary pause before launching,
the paused run keeps that job's retry and model-correction actions. They still
require the matching unconsumed authorization, original source and configuration;
changing the model issues a fresh token and launches nothing. An unrelated pause
does not revive an older job's retry.

A job its provider's content filter refused (`PAUSED_CONTENT_FILTER`) or that ran
out of quota (`PAUSED_BUDGET`) pauses the same way, and its stop names the cause
and the model. The same model is likely to refuse again, so `needs.route` carries
the job's model question. `--job-retry-token` is accepted without `--resume-paused
--retry-failed-stage` only together with that answer:
`--answer route-ROLE=MODEL --job-retry-token TOKEN` checks the model the way a launch
would, records a `route_assignment` and issues a new token for the new model. The
old token stops working, and the exact retry with the new token is the only way on:
`--resume-paused --retry-failed-stage --job-retry-token NEW_TOKEN`. After a refusal,
until a model is named, the status view's `needs.action` is that answer and the
recovery card offers no retry, since the exact retry would replay the refused model. The Design Reviewer
and the acceptance-test writer have no `--ROLE-model` flag, so this answer is how they
move. The answer changes only that model: given with a limit or another role's
model, with or without its token, it is refused and nothing is saved. It issues a
new token, so it is given on its own: next to `--resume-paused --retry-failed-stage`
it is refused before anything is read or saved. At that stop `--abandon-stage` is
refused, and a `--ROLE-model` flag for the stopped role is refused with this advice
instead of being saved (saving it would make the retry stale); only a flag that
puts back the model the retry is bound to is saved. The same flag is refused while
the job's attempt is still uncertain, including with `--abandon-stage` in the same
command: run `--abandon-stage ATTEMPT` alone, then answer with the token it shows.
After a quota stop, the unchanged retry with the shown token also works once the
quota resets. A stopped stuck-stage Investigator (`investigate_stuck`) accepts
`route-stuck_investigator`: its answer saves both the preparation pin and the current
route, then issues a new exact-retry token. Use that token for the retry. Changing
`--investigator-model` alone at this stop is refused before saving settings.
An older Investigator stop can expose the same question only when its retained
attempt, launch configuration and original source establish that model. Other
older job stops without a saved model question keep their exact retry.
`autocode modes list` lists the run modes a client may offer for a new run (`--json` for the version-1 list). See [Run modes for clients](task-run.md#run-modes-for-clients).

`autocode connections list|check|login|setup` manages backend setup; list and check return status without inference, and login delegates to the backend in a terminal. `connections setup` (retired with the direct connection, #2049) ends by naming the route each role will use, and `connections list --routes --json` returns the same choice as `routes[]` — both read the connected tool's own model listing and launch no model. See [Connections for clients](task-run.md#connections-for-clients).
