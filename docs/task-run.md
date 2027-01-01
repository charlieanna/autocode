# Task-run interface

[← Back to README](../README.md)

How a program drives one AutoCode task run: start it, read where it stands,
answer what it asks, and let it continue. This is the only supported way for
code outside the runner (the scenario harness, `autocode issue`, the
[coding-agent skill and MCP server](agent-step.md), and the planned
architecture and multi-component layer) to control a run. Such code must not import
runner internals such as `autocode.py` or read `state.json` directly; that file has
about 140 keys and changes without notice.

A task run is bound to one workspace, one Git tree. The multi-component layer drives
several task runs, but all of them come from the same repository; it cannot link runs in
separate repositories. See [Work that spans several repositories](multi-repo.md).

Every step is one CLI invocation, and the run's state lives on disk. A caller
that crashes can reattach to the same run directory with
`TaskRun(workspace, run_dir)`, or with `TaskRun.attach(workspace)` if it never
learned the run directory (it returns the workspace's only run, or `None`). In a
workspace where someone else may also run AutoCode, note `TaskRun.runs_in(workspace)`
before the start and pass it as `attach(workspace, exclude=...)`, so that only a run
created since can be adopted.

### Warm local CLI host

Clients stay thin: they invoke `autocode` as a normal argument array with no shell
and never speak a custom socket protocol. On POSIX systems, when
`AUTOCODE_SOURCE_HOST=1` is set in `autocode`'s environment (which `autocode chat` sets automatically unless `AUTOCODE_SOURCE_HOST` is
already set; `AUTOCODE_SOURCE_HOST=0` disables it), a stdlib-only entry layer routes
read-only polls (`--status`, `status`, `--explain`, `--version`, `stages list --json`,
`modes list --json`, `connections list --json`, `registry list --json`,
`registry location --json`, `worktrees list --json`, and `runs --json`) over a
`0700` per-user Unix-domain socket to a warm local host (`autocode_source_host`,
#1707, #3618).

The warm host keeps both the imported CLI modules and in-memory workspace
`ContentHashes`, applies each caller's `cwd` and environment under a request lock,
and keys its socket path on the Python runtime, Git/config environment, and a
metadata digest of `tools/` and `pyproject.toml` so code edits never hit stale code.
If no host is running yet, the caller starts one in the background. Read-only CLI
callers wait up to one second to connect before falling back to local execution.
Snapshot callers can take their first snapshot locally while the host starts.
If another request holds the warm host for more than a quarter of a second, a
waiting CLI or snapshot request runs locally in its own process. The original
request continues on the warm host. Operators and scripts can run or inspect the
warm host directly with `autocode serve [--idle-seconds S]`,
`autocode serve --status [--json]`, and `autocode serve --stop [--json]`.
Mutating, interactive, and lifeline-guarded invocations always execute directly in
their own process.

## Automatic coordination from chat

For an unresolved bug with grounded external scope, `view.coordination` names
`status_command`, `next_command` and `cancel_command`. The terminal client reads
`autocode coordinate status --run-dir RUN --json` and executes only its named
actions. It does not read child state, select repositories or compose tests.
The cheap anchor offer also publishes `integration` (`workspace`, `run_dir`, or
null), so a viewer can begin bounded public status reads when the joint run is
prepared during a long start action. This display identity grants no advancement
authority; the coordinator remains the sole owner of the action.
`/repos` displays the shared local source catalog; configure its roots with
`autocode registry roots add PATH` and standalone repositories with
`autocode registry repositories add PATH`.

Initial Requirements and Investigator requests receive a pinned, bounded inventory
of all configured sources, including external roots. The launch directory is
optional context. Catalog file citations use `catalog/ID/path:line` and are
accepted only when the cited ordinary file matches the pinned Git blob. The task
retains the inventory at `planning/source-catalog.json`; changed catalogs,
revisions or altered receipts cannot silently replace its evidence. Built-in
read-only intake shells receive only the validated catalog directories as extra
read roots; this grants no Builder write authority. Clear source-grounded bug
requirements flow into the complete plan without a separate Requirements
confirmation. Genuine unresolved business questions still pause for an answer.
This also applies to the coordinator's joint verification task, whose workflow
is `build`: its saved current joint identity or first-start intent authenticates
that machinery. A retired, mismatched or ordinary standalone build retains its
normal Requirements flow. No Requirements confirmation is recorded on the
person's behalf, and the consolidated plan still requires exact approval.

At a safe planning boundary a changed catalog is reported with the changed
bindings. Plain continuation does not adopt it or launch a model. A fresh status
may name an automatic, token-bound `--reconcile-only -` metadata action: it
rechecks discovery, retains the original receipt, records a content-addressed
replacement and returns to Requirements. The old plan's approval cannot carry
across that change. Routes, limits, usage and previous attempts stay recorded;
the new plan requires its own exact approval. Uncertain work, pending decisions,
stale tokens, unreadable sources and incomplete discovery stay held.

`view.request_sources` carries the authenticated live human source texts as
`{id, kind, text}` records, including Requirements clarifications. It excludes
model prose and discarded answers. Coordination pins those exact records and
carries their text into every member and joint brief. A changed source inventory
invalidates the saved coordination and its approval, even if the opening task
and repository scope are unchanged. Older unapproved, idle coordinations adopt
the current inventory and refresh incomplete member briefs through public,
receipted feedback actions. Interrupted feedback is reconciled against its
public chat receipt; an uncertain outcome is never submitted twice. Approved
or active work cannot use this recovery to replace its request.

The coordination view's `accounting` snapshot contains `version`, `anchor`, and
`runs`: one bounded public ledger per distinct source, repository or retained
joint attempt. Each row exposes `run_dir`, the cost's `spent_usd`, `inherited_usd`
and `complete`, and `usage.accounting.tokens`. A not-yet-started repository has
zero usage; missing usage from an observed attempt stays unknown. This snapshot
is display data and changes no spending cap, pricing rule or approval token.
Clients can update the active run's row from its public status while keeping the
other rows, subtract inherited spend when adding ledgers, and retain a known
incomplete total when a price or token count is missing. Reopening reads the
whole inventory again; repository switching must not reset the task total.

The version-1 coordination view identifies the anchor, record revision, phase,
member workspaces/runs/PRs, `done`, `needs`, and optional `next_command` and
`approval`. The joint-test baseline and plan are prepared before any Builder.
One approval binds the original request and its human-source inventory, source-catalog snapshot, repository
membership and pinned baselines, plus every exact member and joint-plan token.
Clients reread before approving. Pass its token privately as `--token -` with
`AUTOCODE_COORDINATION_TOKEN`; providers never receive that variable. A missing
or changed token authorizes nothing. A later revision of the coordinated plans
(after a joint mismatch repair or a replanned joint test) whose every member and
joint plan keeps the approved contract (acceptance criteria, constraints,
permission boundaries, scope exclusions and Git delivery) is approved by the
coordinator under that same approval as the automatic `carry_approval` step,
recorded in the coordination state with the targets it covered; a revision that
changes any of those, or adds a repository the person has not seen, is offered
for approval again. A criterion's source citations are provenance, not a term:
a repair's follow-up instruction becomes a run source and may add citations
without changing the approved work (#2565). Repository-choice actions exist only for
current catalog candidates. After member runs complete, a named
`coordinate bind` action snapshots exact candidate trees, including deletions,
for the already-approved joint test. Cancellation prevents further dispatch and
submits only current members' named boundary-pause actions.

An approved automatic producer member whose due criteria are all `guard:` cases
may deliver preservation tests alone. Its proof requires those named tests to
pass on both the baseline and candidate, without a permission answer. Any product
change retains the ordinary bugfix fail-before/pass-after requirement. Standalone
bug fixes and the joint verification task do not receive this member allowance;
the joint gate still requires the real combined regression to fail on baseline
and pass on exact candidates.
Completion review rechecks the proof when its preservation mode changes, even
after repeated failures on unchanged source. A passing preservation proof also
expires when that mode no longer applies; stable contexts keep normal reuse.
A fresh authenticated preservation proof can retire an obsolete private completion
blocker caused solely by the old product-code-only proof rule. The core archives
the prior runner receipt and private proposal, then runs independent completion
review. It grants no completion or approval and never withdraws published questions,
permission requests, or blockers for other causes.
When the spec-first Tester already wrote every due guard, an unchanged Builder
may submit those exact archived test files for fresh independent review. The core
checks approved producer membership, case coverage, receipt/source identities,
file hashes, ownership and unchanged snapshots. This records a candidate handoff;
regression proof, review and the joint gate still run normally.
Concurrent member checkpoints wait up to ten seconds for the shared approval
record lock. A longer hold still refuses the write; contention never releases
approvals or starts a provider without its ordinary admission checks.
If a linked repository assignment is recorded before its child action is refused,
the coordinator offers that assignment again while the child still holds the
exact scope question. Reopening takes the existing named advance action; it
requires no repository selection or human answer. Other questions and stale
scope identities remain untouched, and assignment grants no plan approval. A runtime-only
repair may refresh the authenticated scope receipt before retiring it, including
a prior refused-action pause. Source, contract, settings, accounting and other
frontier changes still invalidate it; no answer or approval is manufactured.
A fresh authenticated proof can also settle a runner finding on unchanged source
when the retained earlier proof failed entirely at Go test collection because
its disk was full. The core checks owned receipt chronology, matching source,
log hashes and supervision receipts, and refuses any actual failing test name,
mixed error or stale scope. Reviewer findings still require that reviewer
to resolve or retract them; no product edit is manufactured for an environment
repair, and no completion or approval follows from this reconciliation alone.
The same holds when every earlier failed proof of that source refused only
because the old collector chose another parser for a plain `python -m unittest`
suite (#3037): each exited zero with no parsed results and its sole refusal is
the unbounded base suite definition. The core re-reads those owned, intact logs
with the unittest parser and requires complete passes with no failure, skip or
collection error, the same source, base and case scope as a fresh passing proof
in the current approved contract, the same suite command apart from `-v`, and
the same passing suite inventory. The settled finding names the superseded
receipts beside the fresh one; the old receipts are kept unchanged.

At a settled shared-cost stop, `needs.kind=budget` names the current finite cap,
known accumulated spend, accounting completeness, `minimum_cap_usd`, and its own
`next_command` argument array. Terminal chat shows these, fills only its
`--max-cost-usd N` slot with the person's finite amount, confirms the whole-set
total, rereads the offer and sends its token privately using
`AUTOCODE_COORDINATION_TOKEN`. `coordinate budget` rejects changed checkpoints,
active workers, uncertain or cancelled operations, insufficient amounts and
zero/unlimited caps. It retains prior member, integration and verifier costs and
all other settings. An existing sufficient shared cap may be reasserted.
The action acknowledges only the displayed member's cost pause through TaskRun,
with that run's current public recovery token and its derived share of the cap.
It grants no plan approval, proof waiver or general recovery retry. Durable
intent precedes the resume; an uncertain reply is retained for inspection and
never automatically replayed. No saved member state is edited by coordination.

A settled cancellation offers `needs.kind=coordination_resume`. Its named
`coordinate resume --token TOKEN --max-cost-usd N` action retains all work,
attempts and accounting and launches no model. Terminal chat confirms the
selected policy and rereads the exact kind and token. When the saved cap is
still admitted, chat confirms resuming with those existing spending settings
without asking for a new amount. An exhausted finite cap still requires an
explicit budget decision. A finite amount keeps
the planning allocation unchanged; an explicit `0` removes the shared spending
cap and disables its planning allocation limit. The retained allocation and
prior cap stay in history. Subsequent participant advances receive an explicit
zero cap so they cannot silently inherit an old spending limit. Other limits,
routes, approvals and verification gates remain unchanged. A child pause still
requires its own public recovery. An archived attempt with a current retry token
and positively dead owner, keeper and provider may recover coordination while
retaining that child retry gate. If successful abandonment removed the active
metadata, the exact finished, rejected attempt in the public accounting ledger
must instead match the gate's run, stage, attempt and archive, with verified
original-source restoration. Missing or mismatched archival evidence, malformed
metadata and failed process inspection still refuse. Incomplete pricing refuses a finite cap; an
already uncapped coordination may preserve its explicit zero cap and unknown
costs, without inventing prices or authorizing a retry. Active or uncertain work,
changed source/catalog/checkpoint and duplicate requests refuse. Cancellation
receipts are retained; a newer cancellation always takes precedence.

New coordinations with a finite cost cap reserve 70% for implementation and
verification. Their shared planning allowance is 30% of the original cap,
including the anchor's planning, every member's planning, report repairs and
all retained joint attempts. While a run is planning its derived whole-run cap
also respects that allowance; approved implementation uses the remaining task
envelope. Replanning, viewer restart and reasserting a shared cap do not renew
the planning allowance. Exhaustion refuses further dispatch, including when a projected next attempt
exceeds the allowance. Unpriced planning returns `needs.kind=blocked` without
a spending action. Saved coordinations without this policy retain their original limits.
At a settled planning stop with complete pricing and unused whole-set money,
`needs.kind=planning_budget` offers a distinct `coordinate planning-budget`
action. The explicit `--max-planning-cost-usd N` is a total planning allocation,
not an additional grant; it cannot exceed the whole-set cap minus nonplanning
spend. Its token binds the durable coordination and public participant/source,
route, approval, accounting and attempt frontier. The action records the old
allocation and all spending, launches no model and approves no plan. Replaying
its token refuses without changing the allocation. Terminal chat shows the
bounds and unchanged total cap, confirms the amount and rereads before sending
the private token. A child cost pause still needs its separate existing public
acknowledgement. No restart or same-cap acknowledgement increases planning money.
Unavailable, uncertain, active or unpriced work remains blocked.

These are stage-boundary checks, not a guarantee about the price of an in-flight
request; toolchain and baseline readiness remain separate prerequisite checks.

The coordinator drives each member using `TaskRun`. `related_profile` is the
public configuration export: selected role routes, efforts, providers, run limits
and policies, without sessions or approvals. Fresh related runs accept a pinned
`--related-profile FILE --related-profile-sha256 SHA256`; this cannot be applied
to a saved run. `TaskRun.assign_linked_scope(identity)` consumes only a current
core-owned changeset assignment. It retires the exact covered scope question;
it neither invents a human answer nor approves a plan.

An integration task starts from original baselines, then receives the candidate
copies only through the named binding action. It runs the approved joint test and
returns differences to members through follow-ups. A revised plan renews the
single coordinated approval. Publication
requires every member's canonical completion evidence, exact matching integration
copies, and the integration run's current authenticated completion report with
independent criterion verdicts and runner fail-before/pass-after proof. Approved
prose methods and named `test:`/`guard:` bindings remain unchanged. A native
verification receipt has `kind: task_run`; its `record` names the canonical report,
and its binding and digests are rechecked through TaskRun's inspected status before
publication and on reopen. Its model costs are already counted in the joint run.
A completed plan without a native regression-proof record is refused: its external
verifier, the standalone `autocode verify`, was removed (#3010), so a joint check
must be planned with named tests. A present but stale or failing native proof is
refused rather than falling back.
The coordinator owns durable publication intent and reconciles branch/PR identity
before any retry. It never merges. Manual change-set completion alone is not
automatic coordination completion.

A coordinated member names the repositories that own its external work by their
exact member names (or a genuinely grounded repository name); its member context
says so, and a role label such as `Checkout display member` is refused by the
report contract, so the normal bounded report repair attempts the correction. A
repair that does not converge leaves the member stopped on that visible failure;
the refused obligation is never silently dropped (ordinary filtering of ungrounded
scope is unchanged). For labels earlier runs already accepted, discovery resolves
the trailing member role noun against the authorized catalog only, and only when
the catalog's own exact, noun, parenthetical and coordinated matches found
nothing: every alias-prefix identity is enumerated, a job word or phrase naming
another repository refuses the label, one identity that is already linked and
still available reuses that member automatically, and anything else stays the
person's repository gate.

Automatic coordination currently runs in owned terminal chats. A `durable_local`
anchor is refused without changing its saved execution policy. See
[multi-repository setup and limits](multi-repo.md).

## Per-attempt execution identity (#2059)

New provider launches add bounded `execution_identity` to their saved attempt and
public `usage.accounting.attempts` row. Schema 1 records the actual route slot,
engine/tool, model, effective effort, runner source commit when known, a saved
selected-route billing classification/basis, and optional configured endpoint
identity (origin, SHA-256, protocol and API provider slot). It contains no key,
credential URL, tenant path or environment dump. An endpoint hash describes the
configured target, not an observed HTTP redirect or invoice. Opaque backend
endpoints and unrecorded billing remain null; account/model discovery is unchanged.

The effective `reasoning_effort` is separate from `launch_route`'s saved route
configuration: existing fit/first-Builder policies may differ. Empty/null effort
can mean the provider default and is not replaced with a guessed level. Invalid
or contradictory identity records project as unknown; old attempts are not
backfilled from the viewer's current settings/runtime. These are additive
measurement fields, not action authority, route qualification or a new client.

Each `usage.accounting.attempts` row also includes `tool_activity`, a bounded,
count-only diagnostic projection of native tool events for that stage attempt.
`families` counts only the fixed `command`, `read`, `search`, `edit`, `agent` and
`other` buckets; `outcomes` counts `succeeded`, `failed` and `unknown` calls, and
`error_classes` counts `nonzero_exit` and `tool_error` outcomes. Lifecycle updates
with the same call identity count once. The core compares full arguments only
in memory and exposes `comparable_calls` and `exact_argument_repeats`; repeats
can be useful, including tests run again after edits, and are not a waste verdict.
No commands, paths, raw tool names, arguments, results or argument digests are
included in this projection. Tool calls are not correlated with provider requests.

`basis` is `native_events` or `unavailable`, and `complete` requires a supported,
fully observed stream with usable identities, outcomes and arguments. Partial,
unsupported, active or historical observations retain explicit fixed `issues`;
their counts describe what was observed, not zero unobserved calls. These
diagnostics grant no verification, completion or gate authority.

`search_arguments` partitions the observed `search` family into `with_instruction_name`,
`without_instruction_name` and `unknown` calls. The core inspects only string values
in complete structured arguments that already passed the comparison bounds. A mention
is a case-sensitive literal `AGENTS.md` or `CLAUDE.md` token, with neither an adjacent
Unicode word character, dot nor hyphen. Keys, output and rendered queries are excluded.
JSON escapes have already been decoded; regex or shell syntax is never interpreted
(for example, `AGENTS\.md` has no literal known-name mention). A mention in unrelated
prose still counts. No individual name counts are exposed. `unknown` includes unavailable,
unsupported or over-limit arguments; nested `complete` also requires complete native
observation. Zero mentions establishes neither absence of instruction searches nor
file absence, necessity or waste. This covers the whole search family, including web tools.

`tool_activity.version` identifies the diagnostic algorithm (currently `2`). A
saved projection with a missing or different version cannot bypass a refresh, even
when the event-file fingerprint is unchanged. The core refreshes it from the attempt's
declared event file when available. Valid version `1` counts retain their original
meaning when that evidence is unavailable (or no source is declared): the public
projection migrates to version `2`, preserving prior counts, outcomes and issues,
with every prior search call's classification `unknown` and nested `complete: false`.
Unsupported or invalid saved diagnostics remain unavailable. This read-only refresh
or migration does not rewrite saved metrics.

The supported shapes are OpenCode/Kilo `tool_use` parts and Codex-style item
events. A rendered command alone cannot establish its complete original
arguments, so those items retain incomplete comparison coverage. Completeness
describes the supported observed stream, not a guarantee about tools a provider
did not emit. Normal read-only status refreshes older saved receipts when their
recorded event file is still available; it does not rewrite the saved run.

## Remote team service proposal (#2023)

The [single-host team-service contract](team-service-contract.md) proposes an
additive authenticated service over this interface. It is **not implemented or
approved**. Current local tokens and Git/`--as` provenance do not authenticate a
remote person. The proposal records opaque remote envelopes, current named-action
bindings, separate admission/execution/delivery states and explicit public core
gaps. Its [synthetic examples](examples/team-service-v1.json) are design data,
not live responses. No existing client, task policy, route, approval or host
configuration changes through this documentation. The owner decision is needed
before implementing the service extension or its dependent runtime slices.

## Python client

`tools/autocode_taskrun.py` wraps the commands below.

`TaskRun.start(..., run_dir=path)` selects an exact fresh run directory, an
immediate child of `workspace/.autocode/runs`. Existing directories and symlinks
are refused before a provider launches. The optional destination is used by
[saved-run replay](replay.md); the run is created there without moving bound
artifacts afterward.

When the workspace is a Git repository with no commit at all (`git init` and nothing
more), the core makes an empty first commit itself, without the index, so files the
person has staged or left untracked stay as they are, and the run works in the folder:
a worktree of the empty commit would hide what is there. A folder that holds nothing of
the person's is the run's own project, as an empty folder outside Git is, and its
`workspace-bootstrap` message says the first commit was made. No client is told to type
a Git command.

While the branch checked out holds nothing but that empty first commit (in a repository
AutoCode gave it to, or a folder AutoCode made a project of), nothing there is committed
yet: what an earlier task built in the folder, or what the person keeps there, is
uncommitted. A new task then works in the folder itself, whether it was started plainly
or with `--build-in-worktree`, because a task worktree would start from the empty commit
without any of it. `--worktree-branch` still names its branch. Once the branch has a
commit of the person's, tasks get worktrees of their own again.

When the workspace is a folder of code that is not a Git repository, the core makes it
one where it is (`git init` and an empty first commit, with none of the person's files
added) and the run works on the files there, starting from what the folder holds
(owner decision, 2026-11-13). Installed dependency directories (`node_modules`, `.venv`,
`venv`) are kept out of the new repository through its own `.git/info/exclude`, never a
`.gitignore` among the person's files. The core decides this itself from the folder's
entries (`autocode_folder_adoption`) and never asks: the folder holds code, holds no Git
checkouts of its own, is not the person's home folder or a folder above it, and holds at
most 2,000 files and 100 MB outside installed dependencies. The launch says so, and so
does the chat history after the first approved plan (`workspace-bootstrap`). The status
view's `worktree.kind` is `folder`. `conversation start` keeps the private project below.

When the workspace is any other plain, non-empty folder, the core bootstraps a private
scratch task project in the folder's own store, `workspace/.autocode/projects/ID`,
and runs there, so a chat that never builds leaves nothing among the person's
files. When a build or bug fix completes there, the core delivers its source to a
named project beside those files, `workspace/NAME`, a Git repository on branch
`main` whose remote `autocode` is the scratch project; a later turn of the chat
fast-forwards it when it has no changes of its own. The chat history says where
(message id `project-delivered-TURN`). Projects bootstrapped earlier under
`workspace/autocode-projects/` keep working where they are. A destination
named under the selected folder's `.autocode/runs` keeps its name: the run is
created under the bootstrapped project instead, and commands may keep using the
selected folder and that name as the run's handle. The status view names the
effective `workspace` and `run_dir`. When the launch does this bootstrapping, the
run also says so once in its chat history (`view.chat.messages`, message id
`workspace-bootstrap`), so a client shows it instead of leaving the person to infer
it from `view.workspace`. The message follows the first approved plan, the first
point the run writes files: a chat that only talks (a greeting, a question, a
review) says nothing about folders. It names the selected folder; a private scratch
project's own path stays in `view.workspace`.

This example accepts the displayed plan and uses defaults for questions marked
delegable. An interactive client should collect the person’s answer instead,
using the token from the view they saw. Operational recovery needs a separate decision.

```python
from autocode_cli.autocode_taskrun import TaskRun, TaskRunError

run = TaskRun.start(workspace, brief, options=("--engine", "codex"))
view = run.advance_until_input()
while not view["done"]:
    need = view["needs"]
    if need is None:
        break  # Preserve an actionless incomplete result; no action is authorized.
    if need["kind"] == "answer" and need.get("resolver_scope") in ("blocker", "operational_exhaustion"):
        break  # Inspect recovery guidance; respond_operational() handles these requests.
    if need["kind"] == "approve_plan":
        view = run.approve_plan(need["token"])
    elif need["kind"] == "answer":
        # One question per pass: an answer consumes the request, and the questions
        # left come back in the returned view under a new resolver_token.
        question = need["questions"][0]
        if not question.get("delegable") or not question.get("proposed_default"):
            break
        view = run.answer(question["id"], question["proposed_default"], resolver_token=need.get("resolver_token"))
    elif need["kind"] == "continue":
        view = run.advance_until_input()
    else:
        break   # review, planning_budget or resume: a decision for the caller or a person
```

`TaskRun.start` works directly in the given workspace (`--in-place`): the caller
owns the workspace, typically a worktree it created, so start one run per
workspace at a time. Files uncommitted or untracked there at the start are the
code the run starts from (`base_commit`), not part of its change. `options`
(engine and model flags) are passed whenever the run starts or advances. Any
rejected command raises `TaskRunError` with AutoCode's message.

An AutoCode self-build requires an executing controller outside the task
workspace, so the task cannot edit the code that runs it. With such a controller
(an installed `autocode`, or another checkout), an AutoCode checkout is an ordinary
project and `TaskRun.start` or `--in-place` works in it directly, main checkout
included; an ordinary CLI launch creates its own worktree by default. An unsafe new run
or advancing invocation is refused before starting a provider. Saved status,
explanations and dry runs remain readable without changing the checkpoint.

An existing checkout with `HEAD` may run Requirements in place under the explicit
`--in-place --workflow discuss` exception. Requirements uses its assigned route in
verified kernel read-only containment and cannot provision a worktree or write source
or Git metadata. A discussion completes there; a request needing changes stops before
Planner with a named action to select an isolated controller. `TaskRun.start` can pass
those exact `start_args`, and advancing the same Requirements-only run preserves the
boundary. Neither the prompt's wording nor another role's engine grants this exception.

`view.runner` and `view.evidence.runner` identify the controller that last saved
the run: its package directory (`path`) and source revision (`commit`, with
`+modified` for local source edits). `view.evidence.base_commit` identifies the
Builder's starting code separately. Legacy runs without a saved identity report
`runner: null`; an installed package without source revision metadata reports
`commit: null`. Status never substitutes the current installation or Builder
revision for this saved identity. The existing resume warning names a change
in the controller revision.

Before a self-build, `autocode worktrees list --workspace FOLDER --json` checks the
executing controller's resolved package location, including editable installations.
Choosing **New worktree and branch** does not bypass this check: Requirements still
starts in the opened folder. Select a CLI installed non-editably outside that folder,
or sourced from a separate checkout kept fixed until the run stops. Use that CLI
for the next request. See [Worktrees for clients](#worktrees-for-clients).

Inputs fixed when a run starts, such as `--ui-run`, `--test-root` and `--package`, belong in `start_options`
instead of `options`: `TaskRun.start(workspace, brief, options=("--engine", "codex"),
start_options=("--ui-run", str(design_run)))`. They are passed once; later advances
and reattachment use the saved settings. For scoped Python proof, use
`start_options=("--test-root", "components/api/")`; the root selects tests, not
generic write ownership. Generated component runs bind their original ownership
declaration to this caller-selected root before plan approval and execution.
An older shipped component run with no saved root uses only its exact, single
original generated ownership declaration to derive a transient root for admission
and regression proof. It does not rewrite the original task, settings, approval,
user events or historical evidence. An explicit root must still match; generic
rootless tasks gain neither a test root nor write authority from model text.

At `PAUSED_COMPONENT_PLAN`, `needs.kind` remains `resume` for compatibility.
First check `needs.new_run_required`: when true, `needs.action` is `fresh_run`,
`needs.edit_required` is false, and `needs.feedback_action` is null. The original
caller declaration is missing/ambiguous or the saved root disagrees with it.
These immutable inputs cannot be repaired by editing the model's plan. Preserve
the stopped run and use `TaskRun.start` for a fresh component run in a separately
caller-owned workspace, with the correct generated declaration and matching
launch-only root. That new plan still requires approval. Feedback at this stop
is rejected before recording an event or scheduling a new model draft. Never
change the original task or saved root to make the old approval usable.

With a valid caller binding, `needs.edit_required` is true instead: incorrect
body paths or deferred/prohibited mandatory flow can be repaired. Follow
`needs.action` (`--edit-goal FILE`) or `needs.feedback_action` (`--feedback TEXT`),
then inspect and approve the new draft with its newly displayed token. The old
approval token cannot approve it. Plain resume leaves the checkpoint unchanged
and launches no Builder; adding `--test-root` on resume cannot repair a
launch-only setting. A valid older rootless run needs no root flag to edit its
plan. The recovery card, progress line and issue/finder guidance distinguish
these two cases without promising that an unchanged resume repairs either one.

A caller that keeps each invocation's output, such as its `stdout.log`, `stderr.log`
and exit code, reads it from the client:

- `TaskRun.last_advance` is the `subprocess.CompletedProcess` of the latest call that
  starts or advances the run (start, advance, resume and retries), also when AutoCode
  rejected it. Status reads and user actions never replace it.
- `TaskRunError.process` is the `CompletedProcess` of the CLI call that failed. It is
  `None` when the error is not a failed call: a call that could not run or did not
  finish (a missing working directory, a timeout), `attach` finding several runs, or a
  guard such as `advance_until_input`'s no-progress check, which is raised after its
  calls finished; `last_advance` still holds the latest advancing call. A start that
  fails may still have created its run: `TaskRunError.run_dir` names it when it
  created exactly one.
- A call that outlives `timeout` raises `TaskRunError` naming the call and its limit
  (`status did not finish within 60 s`), followed by the end of each stream that reached
  the caller before the limit, or `no output reached the caller before the limit`.
  `TaskRunError.partial_output` holds that `(stdout, stderr)` whole; it is `None` for
  every other error. It is what arrived, not everything the call printed: unless
  `PYTHONUNBUFFERED` is set, the CLI's stdout to a pipe is block-buffered, and a call
  stopped at its limit can lose what is still in that buffer.
- `TaskRun.cwd` (`cwd=` on `start` and `attach`) is the CLI's working directory, so
  relative paths in `options` and `start_options` resolve against it. `None`, the
  default, keeps the caller's. A continuation from `restore_checkpoint` keeps it.

Operator-declared prerequisites can be supplied once with `--task-preflight`
in `start_options`. A failed prerequisite pauses before paid dispatch and is
visible in the additive `task_preflight` status field. See
[task-preflight.md](task-preflight.md) for phase selection, copied input checks,
receipt reuse and supported correction; readiness does not replace proof.

## Chat projection for ordinary task runs

A clean user-requested pause may set `needs.confirmation_required: false` on
its ordinary `resume` offer. The person's Resume click then needs no second
confirmation dialog. The need remains person-only: clients must not automatically
resume it. Missing or true preserves the client's existing confirmation policy;
failure recovery, held operational pauses, retained attempts, report repairs and
terminal stops do not receive this exception. Numeric allowance changes still
need their explicit confirmation. Named commands and CLI admission checks are
unchanged.

The additive `view.chat` contains `messages` (stable `id`, `role`, `text`),
an opaque `context`, and an optional `input` offer. Messages project existing
human receipts and saved completed replies. At a follow-up, the prior reply is
retained under that turn's historical record; display text grants no approval
and does not become a new requirement. Status reads do not write a transcript.
The Requirements question the run waits on is a message whose `id` starts with
`requirements-question-` and names that question, so each new question is a new
message a client shows once (#1792).

During a running step, optional `progress` is an array of core-authored display
lines: the inspected current activity, saved task/requirement counts and up to
three recent finished attempts in this turn. An attempt finishing does not mean
its report was accepted or its checks passed. Unknown activity stays unconfirmed;
queued and stopped steps are not described as running. Clients render these lines
without deriving stage names or success from private state. Older cores may omit
the field.

While a supervised step works, optional `activity` is an array of at most 20
display events from the running attempt's own provider event file, oldest first:
`{kind, text, status}` with `kind` one of `command`, `edit` or `tool`, `status`
one of `running`, `done` or `failed`, and, for an `edit`, the `paths` it names
(relative to the project when they are inside it, at most 8). `text` is one
bounded line: a command's first line, the files changed, or the tool called,
in plain words for the tools agents use to look around (`Read src/a.py`,
`Searched tools for “context_packet”`, `Looked for files matching *.ts`). A
`tool` event also has `summary`, a short phrase that groups repeats of it
(`Read files`, `Searched code`, or `Used <tool>` for any other tool), so a
client can show four searches as one line.
Model prose, reasoning and tool output are never copied, and only the tail of a
file inside the run directory is read. `done` and `failed` describe the tool
call, not the work: a command that exited 0 is not a passed check, an edit is
not an accepted change, and nothing here is proof, approval or authority to
retry. Activity that is not confirmed as supervised, a finished or stopped step
and a paused run have none, and the field is then omitted. Codex-style items
(also what the built-in Claude provider writes) and OpenCode or Kilo tool parts
are read; other event shapes show nothing. Older cores may omit the field.

Under the same guards, optional `last_output_at` is when that event file was last
written (UTC, to the second): the one fact that tells a quiet stage from a busy
one before it fails. It says when the provider last emitted anything, not what,
and is never proof of progress or a liveness decision; the terminal chat's status
row shows it as "last output 12s ago" and, after two minutes, "no output for 4m05s".

While a supervised step or parallel Builder works, optional `log` is the
terminal chat's live agent log (owner decision 2026-10-21): an array of display
entries `{id, agent, kind, text}` from each working attempt's own provider event
file, oldest first per attempt, at most 40 per attempt and 8 parallel Builders.
`agent` is the job's screen name, with the task for a Builder
(`Builder · task M2`); `id` stays the same across reads so a client can keep
entries beyond the newest and update a growing one in place. `kind` is
`thinking` (model reasoning), `message` (model prose), or one of `activity`'s
`command`, `edit` and `tool` with the same `status` and `paths`. Unlike
`activity`, reasoning and message prose are copied: collapsed to one line,
credential-shaped text redacted, and bounded to 400 characters: a finished
thought or message keeps its first words and ends with `…` where it was cut, and
one still streaming keeps its newest words behind a leading `…`, starting at a
sentence where they hold one, and ends with `[partial]`. A numbered or bulleted
list keeps its items apart with `;`. A finished thought that shares most of its
words with the thought before it is left out, so a model restating its plan before
each tool call shows once. Beside the log, `now` has one entry `{agent, text}` for
each agent in it, saying what that agent is doing from its newest entry
(`searching the code`, `reading files`, `thinking`, `running a command`). Tool
output is never copied. The Orchestrator runs no model, so its newest dispatch since the person's
last turn appears as one `message` entry from agent `Orchestrator` with the
runner's own summary, such as which tasks it builds in parallel or that one
Builder takes the next task. A review running one level below the person's saved stage
choice, or a hard plan's Planner or Plan Reviewer running one level above it (see
[models](models.md#reasoning-effort)), starts with one `message` entry from its own agent saying
the level and why. Each parallel Builder's attempt must itself be confirmed
as supervised, and only a file inside that attempt's run directory is read. The
entries are display only, never a report, proof, approval or authority to retry.
The field is omitted when nothing is working. Older cores may omit the field.

During spec-first Requirements chat, `phase: "requirements"` lets clients show
the conversation without an empty task panel. An assistant message may
have `streaming: true`; its text is provisional display content from the active
Requirements attempt, never an answer, approval, report or tool receipt. Kilo
text deltas are filtered to the current assistant message; reasoning and tool
output are excluded. Requirements reuses its own saved provider session while
independent plan reviewers retain separate sessions. Requirements answers
the first message of a spec-first run, whatever it says: a greeting or an
off-topic question gets a short answer and a question about what to build or
change. Until Requirements finds work to do (it names a job or states a requirement),
the person's newest reply becomes the task; an answer to its question about a request it
already named is an answer, never a new task, so the branch and the plan keep the person's
request (#4367). The source log keeps the first message and each reply as separate
sources. Requirements names the job it understood (#1846), as it does on every
run (#1860). A discussion with nothing to write is answered by Requirements itself, without a
confirmation, and the turn ends with that answer (the status view's `workflow` is `discuss`,
`evidence.workflow_result.outcome` is `answered`); the next message is a follow-up turn. Any
other job starts once the person approves what Requirements understood; when Requirements
named no job, it is planned as a build. Model access probes for
planning and execution roles wait until the user confirms the requirements.

When the only pending question is the core's current requirements review,
`review` offers its `question_id`, exact `answer`, `label` and bound `summary`.
A client may display that summary and submit the ordinary named answer action.
This confirms the understanding and starts the job Requirements named: plan
preparation and review for a build, the investigation for a bug fix, the review
or the design work. The `label` and `spend_confirmation` say which.
The resulting execution plan still needs its own displayed-token approval.
`chat.gate` identifies a conversational understanding or plan approval. Typed
replies go through `chat.input`, including approvals, rejections, questions and
qualified replies. Requirements interprets replies to its understanding; the
saved Plan Reviewer interprets replies to its reviewed plan. This bounded exchange
uses saved evidence without rediscovering repositories or rewriting the plan.
The returned `gate.decision`, when present, binds the interpreted confirmation to
that gate. The client rechecks the conversation context and gate, then submits
the existing named answer or exact-token plan approval action. Interpretation
alone neither approves implementation nor changes spending limits. A requested
change goes through the normal planning and review gates; discussion preserves
the current artifact. Clients show the planning-spend detail before inviting a
conversational understanding reply, rather than asking for a second yes/no reply.
For clients without conversational gates, the optional `review.spend_confirmation` supplies the modal's `title`, `detail`
and confirm-button `label` before submitting that review's planning answer.
`match: "trim_lower"` mechanically matches the answer after whitespace trimming
and lowercasing, as the core does; corrections do not trigger the planning modal.
This spend confirmation never approves an execution plan.
The optional `notice` explains a stop or ongoing work in ordinary language;
chat clients keep diagnostic headings, empty counts and pause categories in
Run details. A notice never grants an action beyond the view's named command.

A build plan can explicitly request local delivery with
`git_delivery: {"kind": "atomic_commit", "message": "…"}`. Use null when no local
commit is requested; older reports may omit the field without granting delivery
authority. This field is part of
the sealed plan and is shown alongside its approval. A fresh passing runner
regression proof allows the controller to create the scoped commit before the
independent Tester inspects it. The committed revision receives fresh runner proof
and independent verification before completion. Plans without executable regression
cases retain the final completion boundary. Existing Git hooks are honored.
Stage workers must leave delivery to the controller. Push, merge and deployment are separate actions.

Delivery refuses preexisting dirty launch work, staged changes, changes outside
the approved affected paths, or an unrelated moved HEAD. If a worker nevertheless
commits, the controller can reconcile a clean, linear chain witnessed by this
run's successful Builder source captures under the same approved plan. It preserves
the checked files and replaces that chain with the approved atomic commit, records
the original commits in the delivery receipt, and requires fresh proof and review.
Unwitnessed commits, merges and dirty trees remain refused. A durable receipt prevents repeating
a successful commit after a lost response. Uncertain Git writes or source changes
in a hook stop for reconciliation. The supported routes are the ordinary build
review workflow and the bugfix workflow. Older plans promising an atomic commit only in prose require
a revised, explicitly approved structured delivery contract; prose cannot authorize
a Git write and cannot silently satisfy the completion gate.

`input` is null when free text is not an admitted action. Otherwise it names
`kind` (`feedback`, `follow_up`, `resolver_response`, or `message`), a display `label`, and `next_command` with
one literal `MESSAGE` placeholder. A client replaces that argument with the
person's text, checks that the command names the same workspace/run, and runs it
as an argument array without a shell. Compare against the view's `workspace` and
`run_dir` fields: after bootstrap relocation they name the run's effective
location, which can differ from the handle the client started with. The headless
conformance client's `message_command()` implements this same parsing boundary.

While a capable spec-first run works, `message` offers the pending-only
`intervention submit --kind message` action. It also has a `REQUEST_ID` placeholder;
the client creates one identity for the submission and reuses it when reconciling
an uncertain receipt. This saves the person's text without approving a plan,
changing requirements or interrupting the active provider. Requirements answers
at the next admitted saved boundary. A question preserves the saved plan; an
explicit change takes ordinary planning and review. The confirmed receipt's
`message_id` is the public chat message ID, so a local echo is shown only once.
The terminal keeps an unconfirmed draft, including when a plan prompt arrives
before its receipt is reconciled. An older worker without message support and
a coordinated member viewed on its own do not advertise this action.

When the run's runner records `supports_message_now`, the `message` input also names
`now_command`: the same submission with `--now`, which ends the step that is running (as
`view.pause.stop_now` does, keeping its partial work and logs) and has Requirements answer the
message at once, with no pause (#3259). A question then returns to the ended step, which runs again
from its partial work; an explicit change takes ordinary planning and review, so the Builder never
acts on the message's text. A client shows it as a second send button ("Send now") and fills it
exactly as `next_command`.

A coordinating owner may include `--context-file PATH` on a message submission.
The file is bounded to 128 KiB and contains `kind: coordinated_task` and one to
12 `participants`, each with an exact `target` label, `status` and public `plan`
(object or null). It confers no path, repository or execution authority. The
original text and context together bind the receipt and its idempotent retry.
A runtime must advertise `interventions.runner_capability.supports_message_context`;
older writers refuse this context instead of silently ignoring it. Requirements
returns its assessment and `affected_targets` (empty for a question). A routed
change does not alter the source run: its owner must reconcile and route the
original human text through ordinary planning and review. The assistant row in
`chat.messages` may mark a message `format: "plain"` when its text is a literal
Requirements reply or question or an approved-plan summary. Clients render it as text, preserving punctuation,
both while it is open and when it appears in history. Older views omit this field.

`chat.messages` exposes optional `conversation` metadata: `request_id`, `intent`,
`affected_targets` and `context_sha256`. A question restores the source checkpoint
and never becomes a new requirement. The coordinated owner schedules this assessment through its existing advance action. New coordinations
also bind the source run's ledger in their budget: later Requirements replies
count toward the same task and planning allowance. The current full source ledger
replaces its frozen initial snapshot in calculations; that original snapshot is
retained for evidence and legacy records. Unknown prices remain unknown.


Coordinated status includes the stable coordination `id` and an optional `conversation` object with `requests`,
`results` and a pending-only `input` offer. Its `coordination_message` command is
`autocode coordinate message --run-dir RUN --request-id REQUEST_ID --text MESSAGE --json`.
The client fills only those placeholders and binds the command to the displayed
anchor. Exact retries return the same receipt; different text under the same
identity refuses. Publication closes new submissions. Accepting a message does
not approve, resume or dispatch work. The terminal retains the anchor offer while
a member owns the live display. Questions and changes can also be typed at the
coordinated plan prompt; free text never approves. Unconfirmed submissions keep
their request identity for exact retry, and saved Requirements replies are shown
once across polling. Switching to another chat clears the old task offer.
After a command fails, terminal chat also accepts a reply through a fresh
`coordination_message` offer. It keeps the same sender for uncertain receipt
reconciliation. A message is pending input, never approval or authority to retry
the failed command; without a public message offer, no text is submitted.

The existing coordinator asks active participants for their named boundary pause,
waits for saved work, and invokes source Requirements with current public plans.
Its observer never starts a second worker. Questions preserve plans, approvals
and joint evidence. For a change, the coordinator archives superseded authority
and routes the original human text to affected authorized members and their
dependents through ordinary feedback/review. It resumes only its own exclusively
held pauses. If its boundary pause hid an authenticated repository-scope
question, the participant first names `--resume-paused` to restore that exact
question. This step acknowledges the pause without answering scope, approving a
plan or launching a provider. Source, contract, settings and accounting changes
still refuse restoration; only the existing runtime-only receipt refresh is
permitted. Separate user stops, operational holds and uncertain receipts remain
held. All Requirements usage counts against the same task and planning limits.
Once every participant has settled, an independent queued participant hold does
not prevent Requirements from assessing a task message. The hold is neither
consumed nor resumed. A captured answer appears in `conversation.results` while
its routing is still held; that display is not permission to apply a change.
Questions can finish without changing participant authority. Changes wait for
the independent hold to be reconciled before invalidation or feedback delivery.
Unreadable intervention evidence and source conversation holds still refuse.

`TaskRun.intervention_status()` reads the existing public status document's
`view` and sibling `interventions` together, so coordinators can verify pause
ownership without reading another run's private state. Missing or malformed
intervention evidence refuses instead of implying that no hold exists.


A client compares the displayed `context` with a fresh status before submitting;
if it changed, retain the draft and ask the person to review the new checkpoint.
The ordinary CLI independently rechecks admission when saving the action.
At a semantic Resolver or completion stop (`RESOLVER_PENDING` or
`PAUSED_COMPLETION_GATE` with `needs.kind=resume`), permitted corrective feedback
uses this same named offer. Terminal chat lets the person type the correction at
the Continue prompt. A held operational pause, blocker or human-review gate does
not gain a feedback bypass; the existing pause-authority policy still decides.
One blocker stop does gain it, as its own decision rather than a bypass: after a
blocker was answered with `provide_information` and the response holds the current
frontier at an approved contract, that hold exists to take the contract decision it
asked about, so the view offers the same `feedback` action and the CLI admits
`--feedback` (and, consistently, the `--edit-goal` path the stop reason names).
The correction invalidates the approval and starts ordinary re-planning toward a
fresh, unapproved draft and a fresh approval — fresh set approval too, for a linked
run. The informational reply alone still changes nothing (#2434).
An operational `resolver_response` offer binds `provide_information` to the current
Resolver request ID and token in `needs`. It supplies corrective information only;
retry grants, scope changes, model routing and resuming remain separate actions.
Resolver frontier bindings also include the runner's Python source contents,
using relative names rather than its installation path. A runner repair expires
an old response hold so ordinary continuation can reconsider the stop. This
grants no approval, permission or additional recovery allowance; unchanged runner
contents retain the hold even when installed in another directory.
In spec-first chat runs, a message at plan approval is interpreted by the saved Requirements
route when the client continues. Questions receive an assistant reply while preserving the reviewed
plan and its token; requested or mixed corrections enter normal requirements/review again and need
fresh approval. Free text, including approval-like messages, never approves the plan. The existing
`--feedback` action and `feedback` input kind remain the client contract; no client intent parsing
is needed. Exchanges are stored as `plan_message` user-event receipts (ID, original text, contract
token, return stage, then intent and `reply_after`). They are not requirement sources unless a change
is forwarded once as ordinary brief feedback. Legacy nonchat feedback keeps its correction behavior.

Saving feedback or a follow-up launches no model. A button explicitly offering
to send **and continue** may then follow the ordinary `needs.kind=continue`
action. It may never infer a plan approval, answer another question or release
an operational pause. Approval remains bound to the displayed plan token.
At a clean requested pause, `chat.input` also offers corrective feedback. Saving
it retains that pause and its receipts, invalidates the old plan approval, and
routes explicit resume through discovery and fresh approval. A pause interrupting
an operational hold, active or uncertain work, pending questions and terminal
stops keep their existing restrictions.
Older cores without `chat` leave free-text input disabled for an existing run.

This projection is separate from the explicit Requirements journal below:
ordinary run clients do not create or drive a second conversation controller.

## Core Requirements conversations

`TaskRun.start_conversation(workspace, text, request_id="first-message")` starts a
core-owned journal and one ordinary task run. `attach_conversation(workspace,
run_dir=...)` validates an existing conversation; `read_conversation()` reads its
journal and current public run view without changing either or invoking a model.
Provider, model, effort and budget selections use the same ordinary runner
settings as `start()`, through a creation allowlist shared by Python and the CLI.
The core session always uses joint planning, stops for explicit plan approval,
and accepts `--planning-v2` for separate Planner and Plan Reviewer stages.
The default joint flow presents a Requirements planning draft and an independent
Plan Reviewer. Ordinary planning review limits still apply: a budget pause remains
a pause, and conversation refresh grants no extra review calls or approval.
Creation inputs belong in `start_options`; later advances use saved settings.

`send_conversation(text, request_id=..., expected_revision=...)` queues a human
message only. Use the revision returned by the inspected conversation and retain
the request ID for a retry of that same message. It does not call feedback,
answer, or a model. `refresh_conversation(request_id=..., expected_revision=...)`
explicitly commits the pending human batch through the ordinary saved-action
boundary, then advances the same controller to its next question or approval
stop. A question refresh also supplies its `question_id` and current
`resolver_token`; exact answer and operational-recovery rules still apply.
Stale revisions, conflicting request IDs and stale question tokens are refused.

During joint planning, technical decisions with a proposed default are resolved internally and
sent through drafting and review again. They are retained as `user_events` receipts with
`actor=autocode` and `kind=technical_decision`, outside the human `answers` ledger and chat history.
They cannot authorize a protected contract change or approve a plan, and they never renew the
plan-review allowance: the redraft continues the planning cycle that asked, carrying its spent
review calls, its first review and its revision (`planning.inherited_review` in the saved state),
and with one review call left the final review decides on the redraft. Genuine questions about the
requested outcome, behavior, cost, permissions or side effects still require a human answer, as do
unresolved facts and rejected assumptions. A repeated identical technical question goes to report
repair instead of another planning loop. Non-joint runs keep their existing question path.

A question about the plan's own defect is not the person's either, in joint planning or not (#3818,
`tools/autocode_plan_defects.py`): when two parts of the plan contradict each other or a criterion
cannot be carried out as written, a planning stage asks it with `kind=plan_defect` and names the
plan's criterion or milestone ids in its question or why. When a named id is in the plan, AutoCode
records its own correction request (a `technical_decision` receipt with `settled_as=plan_defect`,
the `plan_parts` it named and the reason) and the Planner corrects those parts, keeping every
requested outcome; plan review and the person's plan approval follow as usual. One that names no
part of the plan, concerns a rejected assumption, or follows another settled plan defect before the
person has answered anything reaches the person as an ordinary decision, with that reason in its why.

AutoCode raises one such defect itself (#4015, `tools/autocode_plan_tool_admission.py`). When a run's
code stages launch in the kernel tool boundary (OpenCode or Kilo, without the saved
`--allow-uncontained-tools`), each draft's criterion commands are admitted, without a model, by the same
`autocode_toolchain.discover` the launch applies. A command whose program the boundary has no rule for
(`uv`, `make`, `bundle`, `yarn`) or cannot find becomes a `plan-tool-boundary` plan defect naming those
criteria, so the Planner corrects it before the plan is shown for approval. A second refusal in the same
round reaches the person as a decision about the test environment. A plan already approved with such a
command (approved before this check, or whose admission changed since) is reopened the same way before its
next launch: the approval returns to draft, the Planner corrects the plan and the person approves the
correction. Only a second refusal in the same round pauses `PAUSED_TOOL_CONTAINMENT`, naming the plan's
program rather than the tool.

AutoCode also checks each guard's example against the original code (`tools/autocode_plan_base_guards.py`).
A `guard:` criterion says the behavior already works and names the test that shows it, and the regression
proof needs that test to pass on the original code. When a draft is installed, AutoCode looks each guard's
test name up in the original commit's test files and, without a model, runs the files that define one on an
original tree with the runner the proof uses. A guard whose test fails there becomes a `plan-guard-base` plan
defect naming those criteria and the failing tests, so the Planner corrects the plan (usually to a `test:`
criterion) before approval, instead of the Builder spending a repair loop on a guard it cannot satisfy. A
guard naming a test the original code does not define is a new test the Builder writes, and is not checked
here. Where it cannot observe (no original commit, no recognized runner, a run that does not finish within
five minutes, a setup error) it says nothing and the proof decides as before.

The boundary admits git, Python and pytest, Node with npm and npx, Go, Cargo (#4017) and the
POSIX shells (`autocode_toolchain.ADMITTED`), each read past a leading `env` and `NAME=value` assignments
(`autocode_toolchain.program_words`, which the plan's command extraction reads too). For rustup's Cargo
proxy, the same proxy and arguments run inside the boundary. Its writable metadata lives in owned scratch;
the selected installed toolchains remain read-only, and a selected `RUSTUP_TOOLCHAIN` is preserved. Owned
aliases for verified proxy peers keep their original position in `PATH`, including earlier tool choices.
`CARGO_HOME` stays the stage's scratch directory, so the person's registry credentials are never readable.
A command the boundary refuses alone,
for any reason (unsupported, missing, or a launcher it cannot qualify), is the plan's to correct.

`handoff_conversation(expected_revision=..., expected_plan_token=...)` records the
reviewed current draft's handoff to that same run. It does not approve the plan or
start a second task. Read the current plan and use the separate `approve_plan()`
action only when the operator authorizes implementation. The original handoff
source digest stays immutable; later human feedback retains its own provenance.
Assistant text and unapproved drafts never become mandatory requirements merely
because they appear in the journal.

The additive `view.conversation` is `None` for ordinary and legacy dashboard
runs. A core conversation exposes actionable `status`/`needs` (including current questions and resolver tokens),
`messages`, `pending_message_ids`,
`revision`/`applied_revision`, saved human actions and request acknowledgements,
accepted `planning_records`/history, `current_draft`/draft history, and Reviewer
findings under `review`. Each accepted record identifies its actual saved role,
model and effort; `declared_seed_routes` records only explicit creation context
and uses `runner-default` when no model was named. A queued message makes the
shown draft stale until refresh completes its ordinary independent review.

A completed identical refresh or an unchanged revision with no pending human
messages dispatches nothing. If a client exits after saving a request, its
runner-owned acknowledgement reconciles that exact source event on restart.
If it exits after marking planning delivery as advancing, an unresolved outcome
is held for ordinary inspection/recovery; repeating refresh never blindly
replays a paid call. The immutable initial handoff and all accepted/rejected
stage artifacts remain evidence on the same run. `read` and `attach` save
nothing and cannot approve it.

The public CLI has the same operations:

```sh
autocode conversation start --workspace "$PROJECT" --text "Build a greeting CLI" \
  --request-id initial -- --provider opencode --joint-planning
autocode conversation read --workspace "$PROJECT" --run-dir "$RUN"
autocode conversation send --workspace "$PROJECT" --run-dir "$RUN" \
  --text "Use standard-library Python" --request-id language --expected-revision 1
autocode conversation refresh --workspace "$PROJECT" --run-dir "$RUN" \
  --request-id draft-2 --expected-revision 2
```

Every conversation command prints JSON on stdout. Provider/model/effort/budget
options follow `--` on `start`; unit overrides, approval and automatic approval
are refused. Attach/read are read-only. Sending several messages does not
silently refresh between them. Only an explicit refresh asks the ordinary
controller for its next result.

A rejected conversation answer can be corrected without replaying it. Read the
current question and token first. If the runner retained an input rejection,
queue the corrected text with `send_conversation(...,
supersedes_request_id="old-message-id")` or CLI `send --supersedes-request-id
old-message-id`, at the current revision. The original message and sealed
rejection remain visible. Only that rejected, unapplied message leaves the
pending batch; saved actions, active or unknown delivery, and unattempted inputs
cannot be replaced. Refresh the correction with a new request ID and the current
question/token. A stale supplied token is refused before a request is sealed.

## The Requirements reading-time overlap (removed)

AutoCode does not assume an answer to its own question. When Requirements pauses
on blocking questions, no model call runs until the person answers, in the
terminal chat and in every client (owner decision, 2026-11-19).

From #3580 until that decision, a terminal chat ran the full Requirements pass in
the background while the person read, assuming each question's offered default,
and kept its report when the typed answers matched. A run saved while such a pass
was running still resumes: the pass's report is never adopted, the provider it
owned is stopped only through its verified process identity (a reused PID is
never signalled), and its observed spend is accounted once, as an attempt with
`{"speculative": true, "outcome": "discarded", "reason": …}` in
`usage.accounting.attempts`. Spend its events cannot establish stays an explicit
recorded uncertainty. A saved run's earlier kept or discarded attempts keep those
fields too. See [Status view](#status-view).

## Controller ownership and recovery

`status()["controller"]` reports the current invocation's birth-bound owner,
last saved checkpoint and completed stage, declared CLI return code, and ready
or stopped disposition. A hard exit has no collected return code; that field
stays `null`. Deliberate answers, approvals and unit handoffs retain an explicit
ready receipt and keep their ordinary continuation behavior. A rejected user
command records its actual exit code `2` while retaining the ready checkpoint;
it does not imply a lost controller or a successful action.

If the controller disappears between stages, status projects
`PAUSED_CONTROLLER_EXIT` with a concrete `--resume-paused` command. That stop,
a stage keeper's `PAUSED_PROCESS_CLEANUP` other than the host's own refusal to
start a provider, and the `PAUSED_STAGE_ABANDONED` that setting the attempt aside
leaves, are AutoCode's: when their only action is a plain resume, `needs.kind` is
`continue` with `action` `--resume-paused`, so a client takes it and never shows
the person the flag (#4358, `autocode_interrupted_run`). Reading
status or attaching does not rewrite the checkpoint. The next advancing CLI
saves that pause under the existing run lock; `resume_paused()` acknowledges it
and continues the saved stage. The checkpoint digest must still match before
the receipt identifies that stage or return code as the current boundary.
Retained provider attempts and runner checks keep their existing recovery
actions. A live owner or provider and a busy exclusion lock remain active;
unverifiable ownership is reported precisely without guessing absence.
Existing approval, source and provider cleanup gates still apply.

A controller exit while applying a returned, accounted report also projects this
pause after fresh inspection confirms all supervised processes stopped with
successful cleanup and the regular report file remains inside the run directory.
`status()["controller"]["completed_stage"]` is `true` at that boundary. Resume
revalidates the retained report without abandoning it or replaying that provider
call. Usage, model routes, limits and plan-approval gates stay in force. An
unaccounted, interrupted or missing result keeps its existing recovery controls.

When an internal report-rejection incident holds a completed attempt and the
validator has changed, status may name one `continue` action to recheck that
same report. A bounded observation checks the incident, run, source and pinned
artifacts; the locked writer repeats those checks. Acceptance and the incident's
checked receipt commit together before ordinary continuation. A report still
rejected stays held with its new diagnostic; the check grants no repair attempt
or allowance and starts no provider retry. Missing or changed evidence, a
pending intervention, a different run or an uncertain owner keeps the hold.
An automatic offer is a `continue` need with `automatic_reconciliation: true`
and the exact `--resume-paused --expected-recovery-token -` action, bound to the
recovery token through its private environment channel. A client may take that
named action without asking the person; the token only binds the observed pause,
and the locked owner still validates all evidence and ordinary work admission.

### Pausing a working run

While a run works (a live stage, a fresh birth-bound controller, or a controller
holding the run's locks), `status()["pause"]` names the boundary pause of
[queued interventions](interventions.md): `label`, `effect`, `requested` and
`next_command`, an argument array following `autocode` for
`intervention submit --kind pause --json`. Its `REQUEST_ID` placeholder is the
client's own id for this request, so a retried submission returns the original
receipt instead of queueing another. The current step finishes and is saved,
then the run pauses with its next stage selected; the ordinary
`--resume-paused` action continues it. While a pause request waits for that
boundary, `requested` is true and `next_command` is null. The field is null when
nothing is working, when the recorded runner cannot consume interventions, and
for a stopped run. It never interrupts a step in progress or stops the run.

The nested `pause.stop_now` offer ends the running step instead. Clients take only
its named `next_command`, with their request ID. That offer comes from the live
controller's birth-bound capability, independently of saved checkpoint flags.
The request is observed during
both model execution and runner-owned local verification, including regression
baselines and mutation checks. The current owner cleans up the command and its
descendants before the request is applied. Partial output is retained as
interrupted evidence and cannot supply a passing proof; uncertain cleanup keeps
the ownership hold. Explicit resume runs the interrupted step again.

### Durable local workers

Durable execution is an explicit new-run choice. `modes list --json` adds an
`execution` object with default `owned` and a `durable_local` availability row.
The latter carries the exact `next_command` argument-array envelope:

```json
["autocode", "worker", "launch", "--workspace", "WORKSPACE", "--run-dir", "RUN_DIR",
 "--checkpoint", "CHECKPOINT", "--"]
```

For a fresh run, fill its absolute selected workspace, fresh immediate run
destination, and `CHECKPOINT` with `-`; append the ordinary literal new-task
arguments. Continuing a durable run uses `view.execution.next_command`, whose
paths and checkpoint are already bound, followed by the existing named action
and its exact human tokens. No shell is involved. The wrapper owns workspace,
run-directory and noninteractive flags; do not repeat those inside the action.
The core checks the checkpoint again under the existing run lock before
configuration, reconciliation, a new controller epoch or provider dispatch.
An admitted human answer, feedback, approval or resume keeps that same controller
in the ordinary loop until the next human boundary; it does not depend on a
viewer taking another Continue action. Explicit unit stops and inspection
actions retain their boundaries. Attaching to an idle saved durable run reads
only: the TUI offers Enter to take its current named Continue action, after
rechecking that exact boundary. It does not silently dispatch on reconnect.

`worker launch` seals a private launch-intent receipt before calling the service
manager. The default request ID fingerprints the exact action, checkpoint and
private authorization-token fingerprints; an explicit `--request-id` may instead
identify the caller's request. Identical repeats reconcile that one receipt;
changed content conflicts. A dispatching receipt can never re-arm itself, even
if the service was collected or its response was lost. `worker inspect ID`
and `worker launches --workspace PATH [--run-dir PATH]` are read-only. The launch
reply's `inspect_command` names the inspection action. `ready` acknowledges a
matching committed run/controller binding; it does not assert worker liveness,
successful provider execution or task completion. Those remain in normal status.

The first adapter uses an already configured Linux systemd user service, `Type=exec`,
without a PTY or inherited input/output pipes, persistent private output, no
automatic restart and existing linger. Admission refuses an unavailable manager,
systemd before 254, missing linger or editable controller/launch storage inside
the task workspace. Only the manager's matching MainPID and InvocationID can
enter the exact receipt on the pinned runtime and host boot. The existing core
controller, task lock, checkout lock and provider supervision retain ownership.
Runtime changes, missing run folders and uncertain persistence refuse adoption;
reboot is interruption, not automatic replay. The launcher never enables a
service or changes host login policy.

`TaskRun.start_durable(workspace, run_dir, brief, ...)` returns `(run, receipt)`
without waiting for model completion. `run.inspect_launch(receipt)` reconciles
its named read and adopts effective bootstrap paths only after binding. Read
the normal status, retain the action and exact human decision tokens, and call
`run.dispatch_durable(named_command, view=inspected_view)` to launch one action.
It returns another receipt. The synchronous `start`/`advance` APIs retain their
ordinary owned-worker semantics; using them to write a durable run is refused.
The client driver reads no private task or launch file. Other clients may observe
a durable run; they need the named worker transport before writing it. An ordinary
root CLI write is refused rather than silently changing worker lifetime.

`view.observation` contains the selected effective paths, a token for canonical
committed checkpoint contents and the read's `sampled_at`; it is neither an
atomic snapshot of every artifact nor action authority. `view.execution` records
the saved mode, launch ID and controller epoch and, for durable mode, the named
transport. Service inspection is separate from the existing controller/liveness
and completion evidence. Legacy absence never implies detach support.

### Asynchronous viewer direction (#1879; implementation pending)

**Owner-approved direction, implementation pending (2026-10-23).** The owner
approved [PR #1985](https://github.com/charlieanna/autocode/pull/1985)'s lifecycle
direction in the Codex chat: "Approve the proposed lifecycle." The source
inventory below was checked against master `348670930`. Current runtime behavior
remains in force until the dependent implementation qualifies. The field examples
describe the agreed semantics; clients cannot assume they are exported yet.
This decision and read-only attachment do not approve an individual task plan or
authorize an additional model call.

Existing guarantees should be extended rather than replaced:

| Foundation | Existing evidence and limit |
| --- | --- |
| Single controller/writer and surviving provider exclusion | `autocode_controller_owner`, the run lock and `autocode_checkout_lock`; `tests/test_controller_owner.py` and `tests/test_checkout_lock.py`. A second viewer is not a second owner. These checks alone do not prove SSH survival. |
| Checked liveness and unknown inspection | `autocode_liveness` separates owner, keeper and provider; `autocode_wait_command` observes controller loss. Access failure is not proof of a dead worker. |
| Boundary pause | The current `pause.next_command` uses a client request ID; intervention tests cover identical retry and conflicting payload, including after application. This is not a blanket guarantee for other actions. |
| Core Requirements conversation | `send_conversation` and `refresh_conversation` bind message IDs/revisions, reconcile saved acknowledgements and hold uncertain advances; `tests/test_conversation_session_cli.py` and `tests/test_conversation_policy.py`. Ordinary/legacy runs need not have this journal. |
| Approval, recovery and restore | Current plan/review/request tokens, recovery token and exact comparison control their own actions; see Commands, Exact stopped-run recovery and Saved code checkpoints. There is no universal retry receipt across all families. |
| Responsive observation | Bounded polling and its cancellation tests already exist. TUI history/verification display is E1; no whole-view freshness or durable detach guarantee follows from it. |

#### Agreed lifetime and authority

The agreed first delivery is **opt-in durable local execution on persistent
Linux**, with a core-owned launcher and the ordinary task controller. The TUI
observes it through this interface. The launcher must establish independent
terminal/session lifetime, persistent output and a reconciliable launch identity
before returning a durable-ready receipt; a separate process group alone is
insufficient. A local user-service arrangement is the preferred first host
adapter, provided its existing configuration survives SSH/session loss. A host
without that demonstrated capability retains the current owned-worker mode.
Enabling a service or changing host login/linger policy is a separate operator
action, never a silent prerequisite installed by the TUI.

The launcher is part of the core runtime, not another task controller. It starts
the existing loop under the existing locks and birth-bound ownership. A service
name is not proof of ownership, and a lost launch receipt is reconciled by the
core before any retry. At a human gate the controller can finish with its ready
receipt; continuing later is another serialized invocation of the same run.
The exact launch action/capability schema and host adapter must be reviewed with
their deterministic qualification before this opt-in mode is exposed.

| Event in the agreed durable mode | Required outcome |
| --- | --- |
| Normal viewer quit, Ctrl-D, SIGHUP, viewer SIGKILL or SSH disconnect | Only the viewer leaves. It neither pauses nor signals the worker. Reattach is read-only and launches no provider. |
| First or repeated Ctrl-C | Request the currently named boundary pause; repeated keys do not escalate to an implicit worker kill. An unavailable pause offer is reported as such. |
| Explicit pause | Submit the existing request-ID-bound pause offer. Save the active step, then wait at the core's boundary. |
| Explicit stop or interrupt | Use a core-named action with its own confirmation and scope. No new immediate-kill control is included in the first delivery; missing controls remain unavailable. Stop, when offered, remains terminal for the conversation. |
| Worker/controller loss while a viewer survives | Show the current controller/liveness inspection and retained attempt. Use the existing reconciliation action only when offered; never infer a paid replay from a quiet log. |
| Lost ordinary supervisor | Fresh status may name private `--reconcile-only -` when owner, keeper and provider are positively dead (and for `durable_local` runs, when fresh service inspection positively confirms the prior service is absent alongside an ended controller). With clean controller-loss cleanup, a source-read-only stage and unchanged launch inputs, Core archives the unfinished response, keeps usage and current independent evidence, and spends one existing recovery allowance. Its next named continuation passes normal stage, model and spending admission; missing independent evidence returns to verification. No response is adopted and reconciliation itself launches no provider. Other uncertainty stays held. A changed checkpoint, live/unknown role, live/uninspected durable service or stop refuses, and status does not offer it while a stop is applied or pending. Native visual workers remain outside this control. |
| Source inventory unavailable | Keep the failed read and retained attempt. Fresh ordinary status may name `--resume-paused --expected-recovery-token -` as a `continue` only after source is readable and any retained supervisor is positively stopped with confirmed cleanup. The writer rechecks under its run lock, records runner recovery and preserves all limits, usage, model choices, failure history and Resolver/report allowances. Existing reconciliation and approval gates still apply. Unreadable source, unknown cleanup, stops and native/durable authority stay held without asking a person to operate Git. No trust setting is changed. |
| Host reboot | Work is interrupted, not transparently resumed. After reconnect, inspect ownership and attempts and expose the ordinary recovery boundary. Unknown provider outcomes stay uncertain. |
| Two viewers act on one gate | Both may inspect. The first current action admitted under the core's locks changes the run; a competing stale token is refused and refreshed. No client leader or second controller is introduced. |

The current owned-worker Ctrl-C sequence remains documented for legacy mode
until an explicit migration decision. It must not silently acquire durable-mode
semantics. Multiple viewers initially share the same authorized local OS
identity; this proposal adds no remote authentication service or Jira/RPC API.
Jira/Fargate orchestration remains a separate layer using `TaskRun`.

#### Observation, decision and attention requirements

Keep `controller`, `liveness`, `status`, `needs`, `delivery`, `verification` and
the named actions authoritative for their existing meanings. Add only the
missing capability and observation metadata, for example:

```json
{
  "execution": {
    "version": 1,
    "mode": "durable_local",
    "detach_supported": true,
    "launch_id": "opaque-core-launch-id",
    "controller_epoch": "opaque-owner-receipt-id"
  },
  "observation": {
    "version": 1,
    "workspace": "/project",
    "run_dir": "/project/.autocode/runs/run-a",
    "checkpoint_token": "opaque-committed-checkpoint-token",
    "sampled_at": "2026-10-24T00:00:00Z"
  }
}
```

`checkpoint_token` identifies committed checkpoint bytes; it is not a sequence
number or a token granting an action. `controller_epoch` distinguishes owner
incarnations, not task completion. `sampled_at` describes the read, not meaningful
progress or an atomic snapshot of every external evidence/log file. Existing
attempt/log identities keep their narrower scopes. Clients bind each local read
to its requested identity and request generation, discard cancelled/older local
results and never order checkpoints by a wall clock or a hash. A failed read
retains the last view as unavailable; it does not rewrite worker state.

Before applying a decision, obtain a current view and retain the exact plan,
question, review, recovery or comparison token the person inspected. A newer
view cannot silently answer or approve on their behalf. Each action family
needs its own conflict/lost-receipt contract:

| Action family | Required reconciliation rule |
| --- | --- |
| Read, attach and detach | No run writes, provider dispatch or approval. Detach is local viewer exit, not a new core task-state transition. |
| Pause/intervention | Reuse the existing request ID and exact payload; return its original receipt. A changed payload is a conflict. |
| Core conversation send/refresh | Reuse its existing request-ID/revision and acknowledgement rules. An unresolved advancing outcome holds rather than dispatching again. |
| Plan/review approval and answers | Validate the displayed token under the lock. Preserve existing per-family replay behavior; a missing command receipt requires fresh inspection, not a synthesized success. |
| Feedback, follow-up and plan messages | Verify their existing context/revision/request-ID coverage separately. Add missing conditional receipts in the core before claiming automatic reconnect retry for that family. Unsupported cases remain explicit handoffs. |
| Retry, recovery and restore | Keep the exact attempt/source/recovery/comparison binding and current cleanup evidence. A transport failure or reconnect grants no extra retry, model substitution or limit change. |

Persistent attention (#1885) is exposed in `view.attention` and each `runs --json`
row. Version 1 identifies a pending human boundary using the saved run incarnation
and existing decision context. A completed outcome uses the existing same-chat
turn receipt, so an identical follow-up's completion has a different ID. Missing
saved identity means unknown; it is never invented from text or source equality.
The item contains its workspace/run, kind, fixed label and bounded, redacted task
snippet. It carries no answer or approval authority.

`attention.acknowledge.next_command` is an exact argument array for
`autocode attention ack --workspace W --run-dir R --item-id ID`.
`TaskRun.acknowledge_attention(view)` submits that offer without advancing the run.
An acknowledgement never changes the task checkpoint, current question, plan
token, delivery acceptance, provider attempts or budgets. New acknowledgements
require the item still be current. Repeating an acknowledged ID returns its
original receipt even after the task resolves; a different run cannot inherit it.
A lost reply is uncertain until that same ID is inspected or explicitly retried.
This reconciliation applies to acknowledgement only, not other action families.

The authorized local OS identity shares receipts across viewers. Storage defaults
to `$XDG_STATE_HOME/autocode/attention` (otherwise
`~/.local/state/autocode/attention`); `AUTOCODE_ATTENTION_HOME` selects an isolated
profile. It must be a private owned directory outside the editable task workspace;
receipts are private atomic files bound to the local UID and run paths. Reads
create nothing. Unavailable, corrupt, unowned, symlinked or unsupported storage
projects unknown and offers no acknowledgement action. There is no remote
identity service, notification service or workspace-owned acknowledgement file.

The TUI's F8 or `/attention` drawer restores current saved alerts, including after
a viewer restart. Cold-start inventory is silent; a newly observed unread ID is
announced once in that viewer's current bounded cohort. An acknowledged item
stays inspectable while current but does not announce again. The selected run
uses its own prompt and the global unread badge. Background runs and the prior
run while composing a local new-chat draft receive the notice. Independently
running viewers may each announce a newly observed item; delivery is not a
universal exactly-once alarm guarantee.
Resolved/superseded items disappear from current inventory; this is not an alert
history journal. Unread storage is durable, while delivery of a notice is an
observation. Completion says to inspect evidence, not that current delivery passed.

Inventory uses `runs --all --json` in the existing two-child bounded read pool,
normally every ten seconds. Per-run status reads take precedence over an inventory
started before them. The UI retains at most 256 rows and reports overflow;
an empty `runs --json` inventory returns success with `runs: []` rather than prose.
`/runs` remains available for the full public list. Failed discovery retains a
labelled last snapshot and shows unavailability. Drawer rows stay frozen until
explicit refresh so incoming items cannot change which ID a queued key targets.
Acknowledgements are asynchronous with a five-second viewer timeout; a slow
receipt cannot block draft editing. Closing the drawer restores the draft/cursor
and viewport without switching runs. Opening an item reads current status;
submitting an answer or approval still uses the exact token the person inspected.

The terminal's `/runs` also uses that bounded pool for its project and global
listings. The command returns immediately while a refresh is outstanding; its
completion notice invites `/runs` to inspect the new snapshot. Displayed numbers
appear automatically for the first requested list, then
stay fixed until that explicit inspection, so a later read cannot retarget an
`/open N` being typed. Listing a chat does not open a tab or subscribe to its
individual status; only chats explicitly opened in this viewer join that set.
An uncached `/open N` finishes its viewer navigation after fresh listings arrive.
A newer navigation or a changed source chat/question cancels that pending open;
a failed listing cannot complete it.

#### Acceptance and rollout before implementation is enabled

| Design case | Required deterministic and supported-host proof |
| --- | --- |
| A1: one worker, two viewers | Both observe; competing starts/continues and token decisions admit one writer. Receipts reconcile the exact launch/action without a second provider call. |
| A2: viewer, worker and host loss | Kill each separately with an in-flight fake provider. Real PTY/SSH loss preserves a healthy durable worker; worker loss projects recovery; reboot never claims continued execution. Uninspectable ownership remains unknown. |
| A3: stale/out-of-order data | Hold an old read across a newer decision, refresh, run switch and controller epoch. Release it; it cannot replace the current view or authorize an action. Stale human tokens are rejected by the core. |
| A4: old/new pairs | Omit every proposed field independently. Legacy clients ignore additive fields; new clients show unknown and retain legacy lifetime semantics without advertising detach. A source/controller version change cannot rewrite a held provider attempt. |
| A5: accepted request, lost response | Lose launch, action and provider receipts at each persistence boundary. Inspect the same launch/request/attempt; no blind provider replay. Identical supported retries return their existing receipt, conflicts refuse, unsupported uncertainty holds. |

Use fake providers and controlled clocks for authority/race cases, then actual
terminal and SSH/service tests for host lifetime. No paid model is needed.
Measure keyboard-command response and healthy-read completion while another read
hangs; propose a controlled-host input target of 250 ms, report actual samples
and load, and derive fairness from the configured subscription/read bounds rather
than promising a fixed 25-run freshness number. No spinner, poll or notification
acknowledgement counts as work progress.

Implementation order after owner agreement: #1881 owns durable launch/reattach
and host capability; #1882 D2 owns active switching and per-run draft/cursor/view
context; #1883 E2 consumes observation/identity metadata; #1885 owns durable
attention and conditional decisions; #1884 F2 consumes separately approved stage
policy; #1886 owns the integrated fault/terminal/SSH matrix. Existing E1/F1 and
D1 results remain regression evidence, not proof of these new outcomes.

The consolidated owner decision above covers these lifetime/authority, metadata,
first-host and response-target choices. Dependent issues should not ask the same
policy questions again. Exact additive
schema/actions, compatibility fixtures, host adapter and measured A1–A5 results
are readiness evidence before enabling the opt-in capability, not a second owner
approval gate unless the agreed semantics change. Keep current defaults and all
saved routes, efforts, usage, limits, histories and approvals unchanged. Cross-host
delivery, host administration and stage-selection policy remain separate decisions.

## First interaction timing

`status()["interaction_timing"]` reports the saved first useful interactions:

| Field | Meaning |
| --- | --- |
| `launched_at` | UTC timestamp at CLI main entry, before workspace setup and provider preflight. Interpreter startup and module imports precede this boundary. |
| `first_question_at` | First published question or decision request rendered for the caller. |
| `first_plan_at` | First approval-ready plan rendered for the caller. |
| `first_builder_at` | First successful Builder dispatch: provider supervisor launch in serial execution, or Builder worker process launch in parallel execution. |
| `first_question_seconds`, `first_plan_seconds`, `first_builder_seconds` | Wall seconds from `launched_at` to the corresponding event. |

Builder dispatch measures the runner's job handoff; it does not claim the provider
has accepted a request or emitted its first token. A parallel worker can still
fail its own preflight after dispatch. Failed process creation, report repairs,
dry runs and scheduling alone do not count as Builder dispatch.

The first timestamps are retained across repeated displays and resumes. Durations
include human answer/approval time and time between invocations; compare automated
runs with automated runs rather than treating human wait as model latency. Status
reads do not stamp an event or perform a model listing. An unreached event is
`null`, and all seven fields remain `null` for older runs without a recorded
launch. A later resume does not fabricate their history. Canonical completion
reports bind these facts and show them in JSON and Markdown. The generated
[reliability table](reliability-table.md) lists dated samples and medians of
recorded values, keeping fake and live profiles separate.

## Delivery timing

`status()["delivery_timing"]` (`tools/autocode_delivery_timing.py`, #4381) measures one run's time per
delivery and keeps the person's waits apart from execution:

| Field | Meaning |
| --- | --- |
| `launched_at` | The same launch time as `interaction_timing`. |
| `first_question_seconds`, `first_plan_seconds`, `first_builder_seconds` | Seconds from launch to the first question, approval-ready plan and Builder dispatch. |
| `verified_result_seconds` | Seconds from launch to the saved completion of a run whose view says `done`; `null` otherwise. |
| `elapsed_seconds` | Seconds from launch to completion, or to now for a run that is not done. Includes every wait. |
| `human_wait_seconds` | Every plan shown for approval (by its exact token) and every question shown (by its id) until the person's matching saved event (the approval, the answer, brief feedback), and every answered AutoResolver request; overlapping waits count once. |
| `active_seconds` | `elapsed_seconds` minus `human_wait_seconds`. |
| `stage_wall_union_seconds` | The stage attempts' wall union, the `efficiency` measurement's number. |
| `stage_wait_overlap_seconds`, `other_runner_seconds` | Stage time that falls inside a wait, and runner time inside neither, so that stage + wait - overlap + other = elapsed exactly. |
| `open_waits` | Requests still waiting for the person, each with `kind`, `id` and `shown_at`; an open wait counts up to now. |
| `complete`, `unknown_reasons` | `complete` is true only for a done run with every part measured and no open wait; anything that cannot be measured is `null` and named here, never zero. |

The first display time of each request is latched in `interaction_timing` (`plan_displays`,
`question_displays`) when it is shown. A run started before those maps existed reports its wait as
unknown. The usage ledger takes the same record into a run's `usage.jsonl` row whenever the run is not
running, and `autocode usage report` groups it per cohort as `delivery_timing`: the delivered runs' times,
every recorded attempt's elapsed, active and waiting time, and elapsed time per verified delivery (all
attempts' elapsed over the deliveries). An early stop therefore never counts as a faster delivery.

## Canonical completion evidence

Every newly completed task publishes `evidence.json` and `evidence.md` beside
its `state.json`. The version 1 JSON schema is
[`tools/autocode-schemas/evidence-report.schema.json`](../tools/autocode-schemas/evidence-report.schema.json).
Markdown is rendered deterministically from that document. The report records
the approved plan, checked source snapshot, criterion results, independent
commands and their exit codes, artifact paths and hashes, roles/models and
attempt durations, reported usage, regression proof and remaining gaps. The report of a build,
bug-fix or design run (the run's `workflow`, or none for a run saved before workflow
recognition) also has `approvals`: the status view's `approvals` rows when the report was
written (who approved each plan and review, accepted completion, edited the plan or resumed a
pause, with its recorded provenance, never verified), shown in the Markdown as an Approvals
table after the intended outcome, or as `None recorded` for a run with none
([Who approved](execution.md#who-approved)). Review and discuss reports, which have no approval
step, have no `approvals` field and no such section, even when the status view lists a resume.
Neither do verification reports, nor reports written before AutoCode listed approvals, so
older pairs still authenticate. A components report lists its child runs' approvals
(below). An older build, bug-fix or design report
gains the section when AutoCode saves the completed run again; reading its status does not.
A task report whose approved plan is in the status view also has `plan.goal_hash` and
`plan.plan_file`, copied from `approved_contract` (#720); the Markdown says them after the
agreed plan's token. Reports written before AutoCode cited them have neither field and still
authenticate; a completed run saved again rebuilds its pair with them.
When the proof's mutation check left survivors, `regression_proof.mutation_survivors` lists
them per test case, keyed like `case_tests`, and the Markdown names each one under
the regression proof. For current task proofs, `verification.changed_code_evidence`
binds execution, mutation observations and independently checked per-line reasons
to the exact source/proof context. `verification.changed_code_repairs` retains
the bounded Builder returns and Investigator handoffs. Legacy report-only proofs
without this field grant no new changed-line evidence. Review-only mutation reports
are kept separately in `workflow_result.mutation_check`, with survivors keyed
by the reviewed tests' actual IDs. Local
artifact paths are references, not hosted evidence. Unknown usage stays unknown;
historical price estimates remain separate from provider-reported cost.
Usage records the public accounting snapshot captured at the completed checkpoint,
including its unknown quantities. It does not attest every later raw event-log byte.
Inspection compares the report's bound evidence and accounting facts with the
supplied current public projection; a changed finding, reproduced case, base
revision, attempt or usage fact makes the report stale. Log timestamps and other
inspection bookkeeping that do not change those facts do not rebind the report.

```python
view = run.status()                         # small additive evidence_report metadata
report = run.evidence_report()              # authenticates current completion and both files
markdown = report["markdown"]               # exactly the bytes in evidence.md
document = report["document"]               # parsed evidence.json
historical = run.evidence_report(require_current=False)
```

`status(inspect_evidence=True)` includes the authenticated document and Markdown
without writing files, launching a provider or replaying checks. Availability is
`missing`, `export_failed`, `recorded` (historical), `current`, `stale` or `invalid`.
The default `evidence_report()` raises `TaskRunError` unless the report pair,
approved contract, completion and current source are authenticated. Historical
inspection permits an intact old delivery record after source or approval changes;
it conveys no authority to publish that record as current. A missing old report
is never reconstructed by a status reader. Reports do not add approval or relax
the existing completion gate. Read-only workflows can record job completion with
explicitly unverified code checks.

Declare provider evidence when starting: `--evidence-provenance live`, `fake`,
`mixed` or `unknown`. This is a caller disclosure, fixed at launch, not a model
attestation. A fixture executable named `codex` remains fake when declared fake;
provider names and model names cannot distinguish fixtures from real inference.
Without a declaration, custom configurations and older runs are unknown. A resume
cannot relabel their prior attempts live. The scenario harness declares fake,
live or mixed according to the route it actually launches. Tests using a fixture
must pass `--evidence-provenance fake`. Human plan approval remains a separate
decision.

Completed component builds publish it beside `.autocode-components/manifest.json`;
the component CLI summary and `MultiComponentBuild.evidence_report()` expose it.
Aggregate documents reference authenticated child `TaskRun.evidence_report()`
documents and retain simulated runtime/deployment scope and unknown totals.
Their existing inheritance and integration gates authorize accepted historical
child deliveries; the aggregate reader does not claim fresh child verification.
Aggregate completion timestamps and elapsed wall time remain unrecorded when the
coordinator has no owned timing record. A child's completion time does not stand
for later integration checks or runtime smoke.
An aggregate also lists, under `approvals`, the approvals each child's own report lists
(#722): child by child, in its `children` order, each row as that report has it plus `child`,
the child's id. Its Markdown shows them as an Approvals table with a Child column, and says
what it leaves out: a components run does not list approvals of the architecture it was built
from. That run's own report lists them. A program report an older checkout wrote (before
`autocode program` moved to the `archive/program` branch) also says that its agreement records
no approver and that it does not list the approvals of the plan run it was derived from. A child whose
report lists no approvals, because it was written before AutoCode listed them, is named in the
aggregate's not-verified list rather than taken to have recorded none. When no child's report
lists approvals, the aggregate has no `approvals` and no such section, as before.
For component `--run-local`, `--runtime-evidence-provenance fake|live|unknown`
separately discloses the runtime smoke route. Its HTTP results and sanitized local
receipt are included in the aggregate; simulated smoke does not prove real
containers or database behavior. The harness supplies this known declaration.

`autocode issue pr` requires a current canonical report before staging source and
embeds its exact Markdown in the PR body. Oversized reports are refused rather
than truncated. The common writer masks text matching the shared credential policy
before binding canonical JSON and Markdown; it discloses masking and preserves
raw artifact/source hashes and plan bindings. Raw evidence is not rewritten.
Readers refuse unsafe historical pairs, and issue delivery refuses any wrapper
that the GitHub transport would change, including unsafe Git-quoted source names,
before staging or pushing. Committing tested dirty source changes Git HEAD: the issue adapter
records an owned delivery receipt with the tested manifest, plan/report bindings
and resulting commit/tree. A later `pr --open` requires that exact clean tree and
intact historical pair; changed bytes, modes, deletions, untracked source, approval
or report digests refuse publication. The body distinguishes the tested snapshot
from the later delivery commit and does not call historical evidence current.
The owned `evidence_export` state field stores only paths, hashes,
binding and publication error; the export adapter owns writes, while status and
TaskRun consume it. Cross-run coordinators use public child reports, never child
`state.json`.

## Commands

All commands take `--workspace WORKSPACE`; commands on an existing run add
`--run-dir RUN`.

| Step | Command | Exit status |
| --- | --- | --- |
| Start | `autocode "BRIEF" --in-place --no-chat [options]` | 0 complete, 2 stopped for input |
| Status | `autocode --status` | 0; prints JSON, the view is under `"view"` |
| Display brief | `autocode --show-goal` | 0; prints the current brief for human review |
| Export the plan as a plan file (`TaskRun.export_plan(path)`) | `autocode plan --export PATH`: the plan shown for approval, or the approved one, as the file a team reviews in a pull request ([Workflow](workflow.md#reviewing-a-plan-in-a-pull-request)); changes nothing in the run | 0 written, 2 refused (no plan yet, or the file cannot be written) |
| Continue | `autocode --no-chat [options]` | 0 complete, 2 stopped for input |
| Resume a pause | `autocode resume --no-chat [options]`; after editing the design at `PAUSED_DESIGN_CONFLICT`, `autocode --resume-paused --no-chat [options]` | 0 complete, 2 stopped for input |
| Grant N recoveries after resolving the cause | `autocode --resume-paused --grant-recovery N --no-chat [options]` | 0 complete, 2 stopped for input |
| Accept a changed OpenCode transport | `autocode --resume-paused --accept-transport-change --no-chat [options]` | 0 complete, 2 stopped for input |
| Answer | `autocode --answer QUESTION_ID=TEXT --resolver-token TOKEN` (`--answer` repeatable; `TaskRun.answer_many(...)` batches multiple open answers into one invocation); a question with `options` accepts custom free-text when `allow_custom` is `true` (#3650), and otherwise takes only one of its option labels or its `proposed_default`, matched modulo formatting | 0 saved, 2 rejected |
| Respond to an operational Resolver request | `autocode --resolver-request ID --resolver-token TOKEN --resolver-response provide_information --resolver-message TEXT`; the next resume re-evaluates it once ([below](#operational-information)) | 0 saved, 2 rejected |
| Name the model a role stopped on quota, a content-filter refusal or an authenticated output limit continues on | `autocode --answer route-ROLE=MODEL --resolver-token TOKEN`, then resume the pause | 0 saved, 2 rejected |
| Name the model a stopped workflow job continues on (`retry_job` with `route`) | `autocode --answer route-ROLE=MODEL --job-retry-token TOKEN`, then retry the job with the new token | 0 saved, 2 rejected |
| Choose an effort the model declares for a role whose named effort it does not (`PAUSED_EFFORT_UNSUPPORTED`, `TaskRun.assign_effort(role, effort)`) | `autocode --answer effort-ROLE=EFFORT`, then resume the pause | 0 saved, 2 rejected |
| Approve the plan | `autocode --approve-goal TOKEN` | 0 saved, 2 rejected |
| Approve a review | `autocode --approve-review CRITERION --review-token TOKEN` | 0 saved, 2 rejected |
| Reject a review (`TaskRun.reject_review(criterion, token, note)`) | `autocode --reject-review CRITERION --review-token TOKEN --review-note TEXT` | 0 saved as feedback for revision, 2 rejected |
| Plan feedback | `autocode --feedback TEXT` | 0 saved, 2 rejected |
| Follow up a finished run | `autocode --follow-up TEXT` | 0 saved, 2 rejected |

Answers and approvals never launch a model; continue afterwards. A follow-up
is the next request in the same conversation: on a finished run it records a
new turn (`turn` in the status view) and reopens the run at Requirements,
which names the kind of job again from the new message, with the earlier turn
as context (its job, a review's verdict and finding counts, a design turn's
documents, and for every job the result the person was shown, the files it changed and its
plan's criteria with how each was checked, each bounded), and continues in the same run
directory (#1860). A question about the finished work ("what did you change?", "was it
tested?") is a discussion: Requirements answers it from that record and by reading the
changed files, in its read-only session, and the turn ends with the answer; nothing is
planned or built. After a review, a
follow-up that asks to act on the findings is a build planned from them: the
review's blocking findings are the task list, so no requirements questions are
asked, and the plan still goes to the user for approval. The rewritten task names what the previous turn wrote (its report or
note, then the files its stages changed; at most eight paths). After a design
turn, a follow-up that asks to build the design names that document, so the
build goes from Requirements to checking it against the repository
(`check_design`). The build is planned afresh from the design: the design
turn's contract and requirements move to the run's history rather than being
revised, and the new plan still needs approval. After a design review, a
reply to it (an answer, a correction) is named design and the Architect
revises the same review: concern ids are kept, settled concerns stay as resolved,
and `review/design-review.json` records every revision
([CLI](cli.md#replying-to-a-design-review)). Only a finished run takes
a follow-up, and a finished run takes no answer, feedback or edited plan: either
mistake exits 2 and changes nothing (see [CLI](cli.md#waiting-or-finished)). A usage error
also exits 2, with a message starting `usage:` on stderr; the client checks for
it so a mistyped flag is not mistaken for a pause. A rejection also exits 2,
starting `Input rejected:`, and startup can exit 2 before any run exists;
`TaskRun.start` raises with the tail of the CLI's output so a startup failure
is never mistaken for a pause.
`TaskRun.respond_operational()` uses the separate Resolver response command;
an operational request cannot be answered with `TaskRun.answer()`, except the
model question of a quota stop or a content-filter refusal (`needs.route`, see [Models](models.md#when-a-roles-quota-runs-out)):
At a cross-model independence stop, `TaskRun.answer()` and `assign_model()`
use the current status view's route question without a resolver token: the core
derives that decision from saved routes and checks the replacement again. Other
resolver questions still require their current request token.

`TaskRun.assign_model(role, model)` answers `route-ROLE` with a model a person
named, updates every existing `--ROLE-model MODEL` or `--ROLE-model=MODEL`
occurrence in the client's `options`, and leaves the run paused for
`resume_paused()`. A refused model raises and leaves the run paused with the
question open. At a stopped workflow job (`retry_job` with `route`, see
[Failed workflow jobs](#failed-workflow-jobs)) the same call answers with the job's
`job_retry_token` instead of a resolver token and leaves the run paused for
`retry_job()` with the new token.
That stopped job's view also names the answer as a command, `needs.route.command`, in the same
shell-quoted form as `next_command` and carrying the job's token, beside the retry `next_command`
names; a client that shows the retry as a yes/no takes a typed model through it (#2005).
Each answer consumes the Resolver request whose token it carries, and the
questions still open come back under a new `resolver_token`, so a token read
before an earlier answer is rejected. Without `resolver_token`,
`TaskRun.answer()` reads the status view and uses the current request's token
after checking that the request lists the question. When a person chose the
answer, pass the token of the view they saw, so it cannot apply to a request
they never saw. When multiple questions are open, `next_command` emits one
`--answer ID=ANSWER` slot per pending question so clients and `TaskRun.answer_many()`
submit the batch in one invocation (#3650). When a question declares `delegable`,
the view keeps that boolean. A value of `false` requires an explicit decision even
when the question suggests a default. Older questions may omit the field.
Each projected question carries boolean
`allow_custom`: product and assumption clarifications set `allow_custom: true` and
accept custom free-text directly through `--answer ID=TEXT` without wiping sibling
pending questions, while operational, route, effort, scope and rewording questions
set `allow_custom: false` and require one of `options` or `proposed_default`, matched
modulo formatting (#1013). On a strict choice question, any other text is rejected with the valid labels
(`Input rejected:`, exit 2; `TaskRun.answer()` raises): nothing is saved, the token stays
current, and something the options do not cover goes in `--feedback` (`/feedback` in
`--chat`, which asks again after a rejected answer). A question without options takes any
nonempty text. When the current turn has an accepted Requirements handoff, `view.requirements`
projects `{handoff_ref, intended_outcome, requirements, proposed_assumptions, acceptance_tests, constraints, conflicts, job, clarity, understood}`
(`null` otherwise; `job` and `clarity` are what that report named, each `null` when it named none, #3630;
`understood` is what Requirements said it understood, in its own words: the chat reply, or the report's
`summary` on a run without a chat, `""` when it said nothing. The terminal CLI and the channel bridge show it
above Requirements' own questions, so the readings it offers are read against what it understood and found),
and, when available for the current source, `suite_reports`. These bounded historical provider reports
name their exact command, whether they report collection or execution, test count and reported paths;
`omitted_paths` marks a truncated path list. They are explicitly not independently verified, and
collection never establishes execution or a free-text assumption. `--delegate-all` / `--reject-assumption` bind `--review-token` to
`handoff_ref` before a goal contract exists (#3650). The terminal CLI also shows the remaining question IDs and
the exact `--answer` command on stderr after each successful answer and on `--status`; that
command names `--resolver-token -`, which reads the current token from the run it names, so the
value never appears in a terminal, a log or a relayed message (#2958). `--status`
also prints the run's cost line there (`Cost: ...`, from the view's `cost`), then, when the run has
escalated, one `Escalations: ...` line and a line per escalation (from the view's `escalations`);
the status JSON on stdout and the returned TaskRun view keep their existing shape.
`TaskRun.accept_transport_change()` uses the explicit transport-change command
after a person inspects the new route and the saved run reports
`PAUSED_TRANSPORT_CHANGED`.
At an eligible OpenCode/Kilo pause with no retained attempt or report repair,
`needs.action` and `next_command` name `--resume-paused --accept-transport-change`;
`needs.recovery_hint` explains that confirming accepts the changed connection
settings after model/billing checks. It requires a person's confirmation and does
not approve a plan or replace selected role models. Separately selected per-role
tools retain their immutable identities and receive no acceptance offer. Other
engines, uncertain attempts and unrelated pauses keep their existing recovery;
clients must use the current named action rather than add this flag themselves.
`TaskRun.accept_source_edit()` uses `--resume-paused --accept-source-edit` when
a repair is paused at `PAUSED_STALE_HANDOFF` because a person edited the source.
The approved contract, task, budget, proof and evidence pins stay.

## Reviewed Figma input changes

Start with native references (`--figma-file` and repeatable `--figma-additional-file`)
or a complete exported bundle (`--figma-manifest`) in `start_options`. Both inputs
produce the same durable coverage and plan ownership, exposed in `view.design`.
See [figma.md](figma.md) for collection, responsive derivation and source receipts.

At a stopped, reconciled boundary, `run.revise_design(manifest_path,
view["design"]["manifest_hash"], reason)` proposes a new complete bundle. It keeps
the old references, approvals and independently recorded evidence, pauses for a
new plan review, and launches no model. A changed hash, active worker or pending
control rejects the correction. Resume through `TaskRun.resume_paused()` to
review the updated coverage; existing plan and completion gates still apply.

## Exact stopped-run recovery

The additive `view.recovery` projection describes a saved pause: what happened,
what is retained, recorded failure groups and specific next actions. Its `token`
binds the run, task, scope, settings, attempts and failure history. It does not
grant approval, increase limits or confirm that a human request is authorized.
Current AutoResolver request and approval gates remain authoritative. Running
and complete tasks have no recovery card. Unknown pause types retain inspection
and corrective feedback rather than offering a guessed execution command.

A caller displaying this card can append `--expected-recovery-token TOKEN` to
an existing `--resume-paused` or `--abandon-stage` command. The runner rechecks
the token under its run lock before applying settings or writing the checkpoint.
If the pause changed, it refuses: refresh and inspect the new card. Existing
CLI callers can omit the flag; all ordinary liveness, scope and approval gates
still apply. Abandoning an interrupted attempt preserves partial work and does
not resume automatically. Stop remains terminal for that conversation.

Each card action that runs a control names its exact flags in `args`, for
example `["--resume-paused", "--retry-builder", "M3"]` or
`["--abandon-stage", "004/builder-02"]`. A repair paused on an edited source
offers `accept_source_edit` with `["--resume-paused", "--accept-source-edit"]`,
the same command `needs.action` names. At a recovery novelty hold, where `needs`
is the AutoResolver request with a `retry_action`, the card also offers
`retry_failed_stage` with `["--resume-paused", "--retry-failed-stage"]`: the
one explicit retry of the held step. Before that request is published
(`RESOLVER_PENDING`), a plain resume would only hold again, so `needs` is a
`resume` whose `action` and `retry_action` both name that retry, and the card
offers the same `retry_failed_stage` (#1770). When the hold cannot take it yet, the
card offers no retry and `needs.retry_unavailable` names what must happen first.
A hold for an incident that repeated with nothing new does not reach the card
while its source, settings and scope still hold: AutoCode takes that one scoped
retry itself and, if the incident repeats again, ends the run with a recorded
outcome (`recovery.category` `stopped`, `recovery.outcome` with its reason and
evidence, #2485), so the card shows a finished, failed run and no retry.
A run this runtime cannot continue (saved at a retired stage or under the old route
names, `needs.new_run_required` with `needs.action` `fresh_run`) is also a
`stopped` card, titled "This chat can't continue", whose `what_happened` is
`needs.reason` and whose actions are `inspect` and `new_conversation`. Its
`next_command` only explains the stop (`--explain`), which is not an action a
client takes for the person. The card is the same while the earlier runtime that
started the run still runs it (`status` `RUNNING`, `next_command` null): this
runtime cannot drive it, and `what_happened` says it is still running there.
The view and `--retry-failed-stage` apply one shared admission rule
(`autocode_recovery_limits.scoped_retry_refusal`), so the view never offers a
retry the CLI refuses on saved state. A client runs
`autocode --run-dir RUN --expected-recovery-token TOKEN ARGS...` and never
derives flags from the action's `kind`, so a new action needs no client change.
Inspection, feedback, decision and conversation actions have no `args`: they
open a view or ask the person for input instead of running a command.

An operator changing the Resolver's model at its no-progress hold supplies
`--resolver-model MODEL` (and optionally `--resolver-reasoning-effort EFFORT`)
together with `--resume-paused --retry-failed-stage`. This records the exact
Resolver route change alongside one invocation-local retry. The original incident,
usage and spent allowances remain intact; changing another role, engine, source,
contract or scope is refused. A model change alone cannot authorize a call, and a
rejected combined change saves no settings. Clients continue to use only named
view actions; this operator control does not add a client-side route override.

When the provider refused the Resolver's retry (quota or a content filter), the stop
asks for a model instead, and no scoped retry is involved (#3159): `--abandon-stage
ATTEMPT`, then `--resume-paused --resolver-model MODEL` records the usual route
assignment, and the incident's binding treats the model, its effort and their origins
as that one assignment. A call the provider stopped with no response ran no experiment,
so AutoCode's own retry of the held incident is still there for the named model. A held
Resolver change the CLI cannot take now names why, never a retry it would refuse.

### What went wrong (`recoveries`)

`view.recovery` describes a stop. `view.recoveries` is the history of what went wrong while the
run carried on by itself: a list, oldest first and at most the newest 20, built by
`autocode_recovery_history.project` from the run's own records. Each entry has the same keys:

| Key | Meaning |
| --- | --- |
| `id` | Stable for the entry, so a client says each one once |
| `kind` | `rejected` (a stage's answer was not accepted), `report_repaired` (the work stood and only its report was rewritten), `sent_back` (the changed-code gate returned the Builder for lines with no test that fails when they break and no checked reason), `investigated` (a stage stopped making progress and went to the Investigator), `resolver_decision` (the Resolver chose a next step; a retry or hold is not a successful resolution), `interrupted_attempt` (AutoCode retained a cleanly stopped attempt and scheduled a fresh one under its saved limits; completion remains unproven) |
| `at` | When it was recorded (UTC), or null |
| `job` | The stage's screen name (`autocode_roles`) |
| `headline` | One line, such as `Builder stuck`, `Tester rewrote its report` or `Builder sent back for untested lines (round 1 of 2)` (the round the record names, out of the rounds the gate allows; a record saved before rounds were recorded has none) |
| `problem` | What went wrong, or null |
| `action` | What AutoCode did about it |
| `by` | The job that recorded or handled the entry: the stage itself, `Investigator` or `Resolver` |
| `detail` | The Investigator's diagnosis and advice, or null |
| `handled` | True only when the saved record proves the recovery succeeded; a Resolver retry or hold is false |

The text is redacted and bounded, and a sentence that names a command is left out, since a client
never shows a person a command to type. A rejection the Investigator was called for appears once,
as its `investigated` entry. The field is display only: it names no action and grants nothing.
The terminal chat shows each new entry as a `Recovery ·` notice, the newest three in its side
panel, and all of them under `/why`.

An `investigated` entry whose Investigator advised a retry says what actually ran between that result
and the next investigation of the same stage (#3927): a later or running attempt of the stage ("the
Tester tried again with its advice"), a local re-check of a retained report without running the stage
("AutoCode re-checked the saved tests without running the Tester again"), or nothing yet ("the Tester
has not run again yet").

### The Tester's retained report (`acceptance_verification_retry`)

When the Tester's finished report is retained after its local verification failed, the next resume
re-checks the saved tests without a model call. `view.acceptance_verification_retry` says what that
resume does, from the one answer `autocode_acceptance_retry_next.decide` that dispatch, `needs`,
`next_command`, the recovery card, the chat input and `progress` also read. It is null without a
retained report, else `{next, rechecks, allowed}`:

| `next` | The next resume |
| --- | --- |
| `recheck` | Runs the saved tests again without a new Tester attempt. The card's resume is labelled `Re-check the saved tests`; `progress.needs_you` is `resume to re-check the saved tests`. |
| `tester` | In-force Investigator advice places the cause in the written tests or report (a recorded cause other than `environment`): the retained report is retired, its attempts and failures kept, and the ordinary Tester step runs with that guidance. One Investigator result retires at most one retained report. |
| `exhausted` | Nothing is left to re-check. `needs` and `next_command` are null, and the recovery card is `blocked` (`No re-check of the saved tests is left`) and says how often the saved tests were re-checked of how many allowed times. It does not ask the person for machinery feedback. |
| `blocked` | The retained report, source, approval, task or evidence cannot be verified, or work remains uncertain. No re-check is offered; the recovery card describes the hold and preserves the saved evidence. |

`rechecks` counts the local re-checks spent and `allowed` the re-checks this report may spend (one, one
more per bound Investigator result with an `environment` cause or none, and the one authenticated
provenance re-check); `allowed` is null for a test runner that never started or a blocked report. A
runner that never started is re-checked on each resume. The field is display only. A stale, changed or uncertain retained report never executes,
is retired or grants acceptance, whatever this field says.

## Inspecting current verification

`autocode --run-dir RUN --status --inspect-evidence` performs a read-only source
and evidence inspection. The additive `view.verification` field lists every
planned criterion and method, its recorded result and current checked / failed /
unchecked state. A normal status projection labels saved results `not_inspected`;
a saved PASS alone never establishes current proof.

The inspection checks the report's source, task, plan and criterion identity,
then hashes its pinned project-local evidence. It rereads the source and checkpoint
to detect work changing during inspection. Missing, stale or unavailable evidence
keeps current requirements unchecked while retaining the old report. Human
acceptance remains a separately authenticated requirement. The inspection never
runs tests, changes the checkpoint, approves work or substitutes for the full
completion gate. A client may use this supported inspection for a selected task's
detail; list polling does not hash every project checkout.

## What a start answers before its first checkpoint

A new run saves its first checkpoint only after it has prepared the workspace and
resolved which model each stage runs, so the window a person watches right after their
first message has no `state.json` to read. `--status` does not refuse during that
window: where the run directory holds a launch note and no checkpoint, it prints the
note and exits 0.

```json
{
  "version": 1,
  "workspace": "/abs/path/project",
  "run_dir": "/abs/path/project/.autocode/runs/recording-replay",
  "starting": {
    "phase": "resolving_models",
    "label": "resolving which model each stage runs",
    "at": "2026-11-09T12:00:41+00:00",
    "started_at": "2026-11-09T12:00:00+00:00",
    "owner_alive": true
  }
}
```

| Field | Meaning |
| --- | --- |
| `phase` | `preparing_run` while the workspace and run directory are made ready, `resolving_models` while the model and reasoning level each stage runs is chosen. Boot phases, not stages: no model runs in either. |
| `label` | The words a client shows for the phase. |
| `at` | When the launcher entered the current phase. |
| `started_at` | When this start began, kept across phases so a client can count the whole wait rather than this phase alone. |
| `owner_alive` | Whether the process that wrote the note still lives: `false` when the launcher stopped reporting rather than still working, `null` when the check cannot tell. |

There is deliberately no `view` key. The answer names no `needs`, no action and no
`next_command`, so a thin client can show what the start is doing and can do nothing
else with it — least of all take a second launch of a start that is already running. A
client that reads only `view` sees what it saw before, "no view yet"; what changes is
that it can now say why.

The note is `launch.json` in the run directory, written by `autocode_launch_record`. It
is display only: nothing reads it as a checkpoint and it grants no authority. The run
clears it as soon as its first checkpoint is saved, so a status read sees one of the
two and never both. A start that is refused before saving anything leaves no run
directory behind — `autocode_run_destination.discard_unsaved` removes one holding only
the note and the writer lock.

A run directory with neither a checkpoint nor a note still exits 2 with the `has no
state.json` refusal, so an unreadable run stays unreadable rather than looking like a
start. The terminal chat renders the answer as
`Starting the run · <label> · on <engine> · <mode> · <elapsed>` in place of the line it
used to freeze on, and says each phase once in its line form. The engine and mode are
the choices that chat launched the run with, taken from its own flags; a run it did not
start is named only by what the note says.

## Status view

Produced by `tools/autocode_run_view.py` from the saved state. Fields may be
added; existing fields keep their names and meanings, and `schema` changes if a
meaning must change. [schemas/status-view.schema.json](schemas/status-view.schema.json)
describes the status payload `--status` and `--json` print, with this view under `view`:
every field it requires is always present, and a consumer must ignore fields it
does not know.

`action()` is the same composition of `needs`, `pause_category` and `next_command`
that `view()` returns those three fields from, without the evidence, usage and
completion accounting around them. A caller that only needs the next action takes
it from here; a caller that needs any other field takes `view()`. Nothing else may
derive a recovery command from saved state.

`autocode events` is this contract's streaming form: one JSON line per event the
run recorded, and `--follow` ends the stream where `action()` says the run ended —
exit 0 on a completed run, exit 2 with `next_command` named on stderr for a run
that needs a person. The envelope is
[schemas/run-event.schema.json](schemas/run-event.schema.json).

`autocode wait` is the contract's blocking form: it ends where `action()` says the
run reached a person, or where `COMPLETE` says it finished — and, because a saved
status is only a claim, it also ends when a fresh controller inspection finds
nothing owning the saved `RUNNING` checkpoint. Every other read in this family
surfaces that gap only after the fact.

`task` is the exact saved request text, including literal shell syntax and line
breaks. `task_sha256` is its UTF-8 SHA-256, also recorded when a new run starts or
a follow-up rewrites its request. The read-only view computes the digest from
saved text for legacy runs too; absent task text gives null for both fields.
A legacy request that cannot encode as UTF-8 remains visible with a null hash.
These fields identify what AutoCode received; they cannot recover text expanded
by a shell before CLI invocation. Use `--brief-file PATH` or `--brief -` to read
the original UTF-8 bytes without shell expansion.

```json
{
  "schema": 2,
  "pause_category": "your_decision",
  "pause_category_label": "Your decision",
  "status": "AWAITING_GOAL_APPROVAL",
  "next_command": "AUTOCODE_APPROVE_GOAL_TOKEN=... autocode --run-dir RUN --approve-goal -",
  "done": false,
  "needs": {"kind": "approve_plan", "token": "..."},
  "phase": "AWAITING_GOAL_APPROVAL",
  "next_stage": "orchestrator",
  "iteration": 1,
  "stop_reason": null,
  "current_task": {"id": "task-1", "objective": "...", "milestone_id": "M1"},
  "workflow": "build",
  "turn": 1,
  "evidence": {
    "outcome": "...",
    "base_commit": "...",
    "acceptance": [{"id": "AC1", "criterion": "...", "status": "passed", "evidence": "...",
                    "validator_status": "PASS", "human_reviewed": false}],
    "validator_source_revision": "...",
    "findings": [{"id": "F1", "status": "resolved", "severity": "minor", "finding": "...", "source": "sol"}],
    "regression_proof": null,
    "unverified_risk_claims": []
  }
}
```

`pause_category` groups a stopped run's cause as `your_decision`,
`your_environment`, `model_or_provider` or `autocode`; `pause_category_label`
is its readable label. The exact `status` and every existing field retain their
meaning. Both category fields and `next_command` are null for active or completed
runs. A typed quota/refusal route retains the provider category; an operational
request uses the additive `needs.pause_origin` when its published request names
that cause.

`status_label` is the status in a person's words, the same words the registry list gives each
chat (`tools/autocode_status_label.py`), and `next_stage_label` is the next stage's job name
(`Planner` for `draft_plan`), or null. A client shows these, never `status` or `next_stage`.

`next_command` formats the current `needs` and existing recovery controls. It
contains the owned run/workspace paths, and issued tokens travel through their
paired environment variables with the `-` selector; the AutoResolver token needs no
assignment at all, because `--resolver-token -` reads it back from the run the command
names (#2958). Replace `ANSWER`, `MODEL`,
`N` or `GOAL_FILE` with a decision; presentation never chooses one or grants
approval. An uncertain attempt offers abandonment first; inspect status again
before resuming. Missing issued tokens offer a noninteractive display, and a
missing original source or immutable caller binding offers inspection. A terminal
stop or dependency wait offers no recovery command. CLI gates still validate
freshness and authority when a person executes any displayed command.

The structured status command carries the exact issued token in its environment
assignment so clients can launch it without putting tokens in argv. Human-readable
headers, trailers and recovery messages mask those assignments as `NAME=-`;
that displayed copy is guidance, not an executable token binding. Clients use
the structured action from a fresh status read, never parse the displayed prose
or replace an expired action's token with one from a newer view. The same rule
applies to separate numeric offers, model retry offers and chat recovery replies.

An authenticated operational-exhaustion request whose runner receipt identifies
an internal recovery failure is reported as blocked in the conversation. It keeps
the saved attempts and the existing operator `needs` and `next_command`, but the
chat offers no machinery question or recovery reply. The card's `what_happened`
names the step that stopped and why, from the receipt's saved stage and pause status
("The Plan Reviewer step stopped: its model provider ended the call without a
confirmed result, and AutoCode's own retries for it ran out."), and every blocked
card offers `new_conversation` beside `inspect`, so a person is never left with
nothing to do. This does not apply to a
saved spending or time bound, a connection stop, or a model-route question.

AutoCode uses a dedicated retry limit for confirmed external-directory denials.
With the default unchanged-batch limit, a denied tool call does not count as a
finished Builder batch. An explicit unchanged-batch limit still counts denied
Builder attempts. If permission recovery stops, the status view names the denial
and the saved attempt keeps the attempted path.

A stopped, source-bound job may separately offer `needs.job_time_controls`. Each
row describes one finite integer and a complete save-only `command`, bound to
`needs.job_retry_token` through `AUTOCODE_JOB_RETRY_TOKEN`. A total-time row is
offered when a finite total is saved; a per-step row is offered only for the
matching hard stage timeout. The minimum exceeds the saved total and active time,
or the saved per-step deadline, respectively. Saving changes no model route and
does not authorize a retry. The job issues a new token, so a client must read a
fresh view before offering or taking any subsequent action.

At `needs.kind=approve_plan`, the same field may offer one `max_seconds` row
when the finite total active-time limit can be increased safely. Its `purpose`
is `approval`, and its `binding` is the exact `needs.token` for the displayed
plan. The command uses `--extend-plan-time-limit`, `--max-seconds N` and
`--expected-goal-token -` with that token in `AUTOCODE_EXPECTED_GOAL_TOKEN`.
`arg_index` counts the `N` after removing the executable and owned
`--run-dir`/`--workspace` pairs. The minimum exceeds both the saved limit and
active time already consumed. This metadata-only action changes only
`max_seconds`, leaves the exact plan awaiting approval, and launches no
provider. The plan still needs fresh approval.

An intervention boundary (the person's own pause) offers no `needs.command_inputs`:
resuming it asks for no number. The per-step time limit is a setting, not a field on
the pause (owner request 2026-11-16): `--max-stage-seconds` or `max-stage-seconds` in
`.autocode/config.toml` for new runs,
and `--resume-paused --max-stage-seconds N` on the command line for a paused run.

`needs.command_inputs` describes the one number a pause leaves to a person, so a
client can ask for it instead of handing the command off (#2044). Every bound a
budget pause names is described, with the same row shape:

| Pause holding the run | `id` | `flag` | `label` | `used` reports |
| --- | --- | --- | --- | --- |
| `PAUSED_TIME_LIMIT` | `max_seconds` | `--max-seconds` | Total active time (seconds) | `elapsed`: active seconds |
| `PAUSED_COST_LIMIT` | `max_cost_usd` | `--max-cost-usd` | Cost cap (whole USD) | known spend in USD |
| `PAUSED_ITERATION_LIMIT` | `max_iterations` | `--max-iterations` | Total iterations | the current iteration |
| `PAUSED_PLANNING_CALL_LIMIT` | `max_planning_calls` | `--max-planning-calls` | Planning model calls since your last answer or feedback | planning calls counted |
| `PAUSED_MILESTONE_TIME_LIMIT`, `PAUSED_MILESTONE_BUDGET` | `max_milestone_seconds` | `--max-milestone-seconds` | Milestone active time (seconds) | the milestone's counted seconds |
| `PAUSED_MILESTONE_STALLED` | `max_milestone_replans` | `--max-milestone-replans` | Milestone replans | replans used |
| `PAUSED_NO_PROGRESS` (its unchanged-batch bound only) | `no_progress_limit` | `--no-progress-limit` | Unchanged implementation batches allowed | unchanged batches counted |

For each, `minimum` is one more than the larger of `current` (the saved bound;
the cost cap may be fractional) and the count, `maximum` is the largest safe
integer, and the command is `--resume-paused FLAG N --expected-recovery-token -`
with the current `recovery.token` in `AUTOCODE_EXPECTED_RECOVERY_TOKEN`. The row
is offered wherever that bound holds the run: at its own pause, after
AutoResolver published its operational request for it, and once corrective
information has been reviewed and held (not while that review is pending). It is
not offered while the run is active, while an attempt or report repair is
unreconciled, or where the need names another control (a retry, an edit, a
model question, a new run).

Where `next_command` is that raise, the row binds to it. Where it is not, because
the need is a plain `--resume-paused` or AutoResolver's operational response, the
row also carries `command`: the raise itself, a complete command with the run's
paths and the private token channel. A client fills the row's `arg_index` in
that command and takes it, never in `next_command` or in a reply. The terminal
chat offers it at the pause's yes/no and at the operational reply. The shared
validation is in `tools/autocode_client_actions.check_input`.

For the finite total-time recovery, for example:

```json
{"id":"max_seconds","kind":"integer","flag":"--max-seconds","placeholder":"N",
 "arg_index":2,"label":"Total active time (seconds)","current":2700,"elapsed":2800.5,
 "minimum":2801,"maximum":9007199254740991}
```

The field is an array containing this one descriptor, and is offered only when
the named action requires `--resume-paused --max-seconds N`. `arg_index` counts
the arguments after removing the executable and owned `--run-dir`/`--workspace`
pairs. The complete remaining command must be `--resume-paused --max-seconds N
--expected-recovery-token -`, with the current `recovery.token` in
`AUTOCODE_EXPECTED_RECOVERY_TOKEN`. A client validates the exact command,
descriptor and token binding before substituting that one argument. A person
must enter a whole number between `minimum` and `maximum`; there is no default
and no extraction of numbers from chat. The minimum exceeds both the saved cap
and consumed active time. An empty, zero, fractional, unsafe or out-of-range
value grants nothing. An `N` with no row is a client gap.

This choice changes only the total active-time cap. It neither changes other
limits or model routes nor approves a plan. Recovery freshness is rechecked
under the run lock, including the saved active-time accounting. Ordinary CLI
callers retain the existing `--max-seconds 0` behavior; this finite input does
not expose disabling the guard. Corrective information still authorizes no
allowance: its pending deterministic review must first reach the held decision.

At a reconciled `PAUSED_PLANNING_BUDGET` checkpoint, the same array can instead
describe the existing finite planning-review allowance:

```json
{"id":"planning_review_call_limit","kind":"integer","flag":"--planning-review-call-limit",
 "placeholder":"N","arg_index":2,"label":"Total plan-review calls","current":2,"used":2,
 "minimum":3,"maximum":9007199254740991}
```

Only two exact remaining command shapes are supported, each followed by
`--expected-recovery-token -` with the current token in the same private channel:
`--resume-paused --planning-review-call-limit N` (index 2, explicit resume requested) and
`--planning-review-call-limit N` (index 1, save only). The latter is the held
operational-information action; a client must not insert Resume. Its next fresh
status determines whether a separate continuation is available. Both inputs say
"Set review allowance": even the explicit-resume form can save first and leave
a separately named Resume. `current` is
the saved finite allowance and `used` is the charged review-call count. Both
are integers; the minimum exceeds both, and there is no default or unlimited
choice. Planning accounting participates in the recovery token's freshness.

The person confirms the exact total number of calls. This uses the existing
allowance setter and preserves charged calls, recovery history, other limits,
routes and plan approval. It does not reset a cycle, change allowance policy or
approve the plan. Ordinary CLI callers retain their existing explicit zero
semantics.

An exhausted automatic recovery allowance (`PAUSED_TIMEOUT_RECOVERY`) names no
choice for a person. The Investigator looks first; once it has, AutoCode ends the run with a recorded `could_not_finish` outcome naming the recoveries used, the limit, the last cause and the Investigator's look (`autocode_recovery_exhaustion`).
A checkpoint saved at that pause, whether still paused there, published as a
`WAITING_FOR_USER` `operational_exhaustion` request or held at `RESOLVER_PENDING`,
shows `needs.kind` `continue`; its next resume withdraws the held request and records
the same outcome. The `--grant-recovery N` CLI option still authorizes more recoveries
for an operator who passes it before the run has ended; the view never offers it.

This takes the existing grant action: choosing 1 replenishes one spent slot
(for example, 3 counted becomes 2). It does not add to the fixed allowance or
bank an excess grant. The existing action clears the consecutive-timeout streak,
retains historical attempts and appends its ordinary grant receipt. Accounting,
legacy fallback inputs and prior grant receipts are bound into recovery freshness.
Routes, global time/spend/stage limits and plan approval remain unchanged.

`evidence` is what the run agreed to deliver and what supports it, for reports
made outside the runner (such as a pull request body, docs/issues.md):
the approved contract's intended outcome, the base commit, one row per
acceptance criterion with its latest recorded outcome and evidence, the
findings ledger, and, for bug fixes, the runner's own fail-before/pass-after
regression proof (`verdict`, `fail_to_pass`, `failures`, `unverified`,
`commands`, `source_revision`, and `case_tests`: each English test case's
proving tests; `null` otherwise). Optional
`follow_up_baseline`, when present on the proof, identifies the immutable completed-turn
source freshly checked for new follow-up guards. Inherited regressions still use the
original run reference; this field does not reuse a previous proof or approve a plan.
Each acceptance row also carries
`validator_status`: the latest saved validation's result for that criterion
(`FAIL`, `PASS` or `NOT_VERIFIED`), or `null` when that validation has no row
for it. A failed criterion must be distinguishable from an unchecked one; the
decision report's own `status` is a separate field and a separate vocabulary
(`verified` / not). `validator_source_revision` is the source revision that
validation checked, or `null` before one. The view does not read the
workspace: after rework, `validator_status` still reports that validation
until a newer one replaces it, so compare `validator_source_revision` to the
workspace before treating the status as current. `test_cases` lists a
reproduced bug's regression tests in plain English (`id`, `given`, `when`,
`then`; empty otherwise; see [Bug fixes](workflow.md#bug-fixes)). `check_replay`
is the current validation's checks as the runner itself re-ran them in a clean
copy: `verdict`, `source_revision` and one row per command (`command`,
`exit_code`, `timed_out`, `output`); `null` before a PASS validation and for
validations that predate it (see [Execution](execution.md#the-runner-re-runs-the-validators-checks)).
It also carries the runner's own observations of promises a person declared:
`brief_acceptance` (exact CLI output formats) and `risk_acceptance` (process
recovery of a declared lease queue or transactional outbox, and a race between
three interpreters when the request also promises atomicity under contention:
`verdict`, `source_revision`, `summary` and one row per observation with its
pinned supervisor transcript), each `null` when the request declares none. A failed
`risk_acceptance` makes the replay's `verdict` `FAIL` even though the Tester's
own checks passed (see [Execution](execution.md#process-recovery-proof-for-declared-lifecycle-apis)).
Each `findings` row also has `source`: `tester` (Tester), `task_planner` (Completion
Reviewer) or `runner` (a failed runner lifecycle observation or, in a
`--package` run, the files changed outside the package, one blocking row naming
each path ([Monorepo packages](workflow.md#monorepo-packages))). No model
report closes a `runner` finding: the runner closes it when a later check of its
own passes, and a person can close one with `--close-finding`. Closing the
package finding accepts nothing: the next check before review opens a new one,
and `--accept-completion` refuses while the change is there.
`unverified_risk_claims` lists the person's own sentences that
promise durability or concurrency but that no runner protocol exercises (`kind`
`durability` or `concurrency`, `source_id`, `quote`, `reason`); `[]` when there
are none. It is a disclosure, not a check: a PASS never verifies them.
For a completed code-review workflow, `workflow_result.outcome` and its artifact
hash name the runner-derived verdict. Its optional `review_attribution` object
contains `pre_existing` and `inconclusive` counts, `submitted_verdict` and
`verdict_adjustment`. The summary distinguishes nonblocking pre-existing
observations from blockers with inconclusive attribution. The findings artifact
preserves each executable blocker's `disposition` (`kind`, `reason`, `runner`,
`inputs`, `base_proof`, `changed_proof`); proof references carry `path` and
`sha256`. Only a validated runner disposition of `pre_existing` exempts a
blocking finding. Identical failures only support that exemption when the cited
file and line range are verified unchanged in the actual applied scratch source;
changed, unknown and out-of-range locations retain the blocker. Legacy findings
and reviews without an explicit patch retain blocking behavior. This attribution
applies to review findings, not the task's acceptance criteria. See [patch attribution](bugs/2026-10-19-review-patch-attribution.md).

`proof_stability` is the proving tests' repeats: `repeats`, `unstable` (each
test, which side, its kind and the run outcomes), `unrepeated`, `next_step` when
a test disagreed, and `note`; `null` when the proof did not repeat tests.
`diff_coverage` is the same proof's line coverage of changed product hunks
(`collected`, `tool`, `note`, `files`, `uncovered`, `unmeasured`, and
`measured_lines` for the changed lines only); `null` when the proof did not record it. The raw coverage report alone grants no completion
authority. Current task proofs combine authenticated producing receipts with
mutation evidence in `verification.changed_code_evidence` (#2474).
`mutation_check` is the same proof's mutation check (#699, #2474, see
[Named test proof](named-test-proof.md#mutation-check)): `collected`, `note`,
`limit_per_file`, `budget_seconds`, `files` (each `path`, `notes`, and `mutants`
with `line`, `operator`, `before`, `after`, `outcome` `killed`, `survived`,
`timeout` or `not_run`, and `survived_tests`) and, once collected, `survivors`,
keyed by the same English test-case ids as `regression_proof.case_tests` (a
diagnosis's `T1` for a bug fix, the acceptance criterion's id for a planned build): each
case's proving tests that still passed with a product line changed (`test`,
`path`, `line`, `operator`, `before`, `after`, `text`), `{}` when every mutant
that ran was killed. Every proof that did not pass, including one refused before
any test ran, has the note `not run: the proof did not pass` and no survivors;
`null` when an older passing proof had no due test case, or there is no proof.
Current task proofs enumerate eligible Python sites within the existing command
budget and require observed named-test failures; setup, collection, timeout and
unrun outcomes never demonstrate a kill. `verification.changed_code_evidence`
lists exact gap IDs, file hashes/lines, `tested`, `reason_required` or `excepted`,
the reason/evidence, and the chosen fallback.
Where a nonpositive mutation spans a changed line but starts elsewhere, the line's
optional `overlapping_mutations` lists its start, end, operator, outcome and evidence
for review; `overlapping_mutations_omitted` counts observations beyond the first three.
This is diagnostic context; a parent mutation never proves the child line.
Missing tools never trigger a
project install: demonstrated per-line mutation evidence is the deterministic
fallback, otherwise an explicit independent per-line judgment is required.
Two direct repairs precede the existing Investigator path within saved run
limits; no person question is added for these gaps. A review can instead report the original tests in its
explicit patch: `subject` is `reviewed_patch_tests`, `patch_path` and
`patch_sha256` identify that patch, `selected_files` and `selected_tests` record
the independently run pool, and `survivors` is keyed by actual test IDs. These
are separate from reviewer-delivered finding tests, which must still fail on
the reviewed code. Not-run notes never mean that all possible mutants were
killed. The same report appears in `workflow_result.mutation_check` and the
canonical document's **Review test mutation check** section; no named proof is
manufactured for a review.
`regression_proof.unstable` lists the same unstable tests.
`finding_scope_moves` appears once an approved revision moved a criterion that
open findings cite to another milestone: one row per finding it re-attributed
(`finding`, `from` with the old `milestone_id` and `criteria`, `to` with every
resulting finding's `id`, `milestone_id` and `criteria`, `contract_token`,
`at`). A finding split across milestones appears in `findings` once per part
(see [Execution](execution.md#open-findings)).

`usage` is the run's tokens and cost so far: `stages` (finished), `active_stage` (the stage
running now, or null), `tokens`, `cost_usd` (`reported`, `estimated`, `complete`, and `basis`, which says in the view that `estimated` is a comparison figure, not the spend; #3335), `unknown_stages`,
`by_role` (by route) and `by_job` (by the job on screen; see
[Cost reporting](cost-reporting.md#every-task-continuously)). Unknown cost is
not zero: `complete` is false while a stage has none or is running.

`cost` is the run's spend against its money cap ([Money cap](execution.md#money-cap)), priced at the
dated table `autocode models --prices` prints: `estimated_usd` (stages priced from the table),
`reported_usd` (stages whose provider reported a cost), `inherited_usd` (the spend a restored
checkpoint carried from the run it was restored from), `spent_usd` (their sum, which the cap is
compared with), `cap_usd` (the saved `--max-cost-usd`, or null for no cap), `unpriced_stages`
(stages on a model without a rate, or with no token counts recorded; not counted), `complete` and `prices_as_of`. Each stage counts
once. A null amount is unknown, never zero: `estimated_usd` and `reported_usd` are null when no stage
has that basis, and `spent_usd` is null when no stage is known at all; while `complete` is false,
`spent_usd` is a floor. `running_usd` is what the running stage has spent so far, which none of
those amounts counts until the stage finishes: its provider's reported price when every request so
far carries one (a zero is not a price), otherwise its tokens so far at the same dated table; null
when no stage runs or the running stage cannot be priced. It is not part of `spent_usd` or the cap
check. A client showing spend so far adds it to `spent_usd` and to the running stage's row, as a
floor, so a run on its first stage does not read as nothing spent while its tokens climb.
A stopped attempt whose report is still awaiting reconciliation counts in `spent_usd`,
its breakdown and the cap check, even while the checkpoint retains it in `active_stage`.
The runner's saved finish timestamp or accounting marker establishes that boundary;
the paused status alone does not. Archiving the attempt does not charge it again.
Partial usage remains a floor, and an unpriced attempt remains unknown.
`usage.cost_usd` keeps the frozen comparison rates its reports are bound to,
so its `estimated` can differ from `cost.estimated_usd`. Those rates price every input token at the
input rate, cached or not, so on a run whose input is mostly cache reads `usage.cost_usd.estimated`
is about twice `cost.spent_usd` (#3268: $26.30 against $12.40). It is a comparison figure: the run's
cost is `cost.spent_usd`, and a client that shows one cost shows that.

`planning_calls` counts planning's model calls against the cap on them ([Planning-call
cap](execution.md#planning-call-cap)): `used` (calls by Requirements, the Planner and the Plan Reviewer,
their report repairs and Investigator calls about a planning stage, since the person's last answer or
feedback), `cap` (the saved `--max-planning-calls`, or null for none) and `renewed_at` (when that answer
or feedback was given, or null before any). At the cap the run pauses `PAUSED_PLANNING_CALL_LIMIT`
before the next planning call, and `needs.action` is `--resume-paused --max-planning-calls N`.

`run_metrics.single_model` splits what is not the Builder's into `planning_usd` (Requirements,
Planner and Plan Reviewer) and `review_usd` (testing, review, proof and recovery), with
`planning_share` and `review_share` of `spent_usd`; `checking_usd` stays their sum (#3268).

`cost.breakdown` groups that same finished-stage ledger in three alternative ways:
`by_stage`, `by_process_outcome` (`completed`, `failed`, `interrupted`, `unknown`) and
`by_billing` (`subscription`, `pay per token`, `unknown`: how the stage's model bills, from the
billing discovery saved for an automatically selected run, else the model ID's account; an OpenAI
model's login is not recorded, so it is `unknown`). A subscription stage's `estimated_usd` is the
API-equivalent figure, not the plan's bill.
Each row has `stages`, `spent_usd`, `reported_usd`, `estimated_usd`, `unpriced_stages`,
`partial_stages`, `failed_stages`, `interrupted_stages` and `complete`; stage rows
also name the `stage` and routing-aware `job`. The groupings overlap and must
not be added together. `cost.breakdown.unpriced` says why the finished unpriced stages have no
cost (#1713): `usage_missing` (no input or output token count recorded), `model_unknown` (counts
but no model identified) and `rate_unavailable` (counts, but the price table has no rate for the
model), with those models in `models_without_rate`. They are counts of stages, never an amount.
`cost.breakdown.price_bases` lists the dated rates the estimated stages were priced at, one entry
per model and rate: `model`, `input`, `output`, `cached_input` where published, `source`,
`retrieved`, `until` (the UTC date the rate stopped applying; null for the current rate) and
`stages`. Each stage is priced at the rate in force when it finished.
Each grouping plus `inherited_usd` reconciles with the known
run total, subject to six-decimal rounding. Inherited spend has no stage attribution.
Active attempts and unaccounted workers are excluded, just as in the money-cap
ledger; the overall `cost.complete` remains false while they run. Unknown cost is
not zero. A completed process may return a rejecting review, and another attempt
may be required work: these labels do not claim acceptance or wasted spend.
The cost line calls out repeated stages and failed/interrupted attempts. For
observed repetition reasons, consult the existing `efficiency.repeats` projection.

`run_metrics` (schema 1, `tools/autocode_run_metrics.py`) restates the projections above for a
client to show where a run could cost less, without computing anything itself: `spent_usd` and
`complete` as in `cost`; `by_job` (each job's `stages`, `attempts`, `spent_usd`, `complete` and
`share` of the run total, costliest first, from `cost.breakdown.by_stage`, with `seconds`, the summed
run time of that job's own stages' attempts in `usage.accounting.attempts`, and `seconds_complete`,
false while one runs or did not report it, so a share of the cost is never read as a share of the
time); `tokens` (`input`,
`new`, `cache_write`, `cache_read`, `output` from `usage.accounting.tokens`, the known part when a
count is incomplete, with `complete`, `cache_read_share` and `cache_write_share` of input); `waste`
(`failed_attempts` and their `failed_usd` from the deduplicated attempt costs, `repeated_jobs` that
ran more than once, each with all its `attempts` split into `runs` of the job and `report_repairs`,
attempts that only rewrote a rejected report (`original_stage` names the stage they repair), and
`report_repair_usd`, the report-repair stages' spend from `cost.breakdown.by_stage`, the same prices
as every other figure here); and `single_model`: the Builder's `builder_usd` and
`builder_share`, the rest as `checking_usd`, that rest split into `planning_usd` and `review_usd`
with their `planning_share` and `review_share` (above; #3268), a `basis`
saying the Builder's spend is a stand-in for
one model building the change alone and not a measured run, and `produced`, counts from the run's
own evidence (criteria requested and accepted, regression-proof verdict and fail-to-pass tests,
clean-replay checks, mutants tried and killed, review findings and blocking ones, and recoveries
handled). Mutants tried counts recorded `killed`, `survived` and `timeout` outcomes; `not_run`
and unknown outcomes do not count as executed work. An amount no source knows is null.
The terminal chat shows it in its Spend section and
`/spend`.

`escalation_outcomes` counts the run's escalations and Builder retries by the outcome the runner
stamped on them (`passed`, `paused`, `open`; `tools/autocode_route_ladder.py`). The runner stamps
every one still open `passed` when the run completes on work a validation passed (including when
completion is accepted via `--accept-completion`), or when the Completion Reviewer or Resolver assigns
the next task while the last validation passed, and `paused` at the Builder's retry-limit pause. At that
assignment it leaves the Builder's own (its climbs, its retries and its stronger attempt) open when the
work was sent back after that validation's attempt started (a retry-policy charge or a correction task
anywhere in the run; `escalations` takes the same two as a failure after a PASS of the escalation's own
milestone), or when that attempt's start is not in the run's records, so a send-back cannot be ruled out.
A stamp is the struggle's: every entry still open when the struggle ends takes its end, so a climb a
later climb replaced reads `passed` there and `failed_again` as a row, and before the struggle ends a
stamp is `open` while its row may read `passed`. Read a row's `outcome` for how one escalation ended.
`escalations` lists each escalation the run made, oldest first (`tools/autocode_escalation_view.py`, #612):
a role's climb on its effort ladder (`kind` `effort_climb`) and the Builder's stronger attempt
(`stronger_attempt`; see [Models](models.md#builder-retry-policy)). Each row has the route `role` that moved,
the `stage` that struggled and its `job` as the screen names it (from the role when the stage is not
known; null, never a code name, when neither names a job), `at`, `trigger` (`validation_rework`,
`rejected_output`, `no_progress` or `abandoned_attempt` for a climb, `execution_failure` for the stronger
attempt), `detail`, `struggle_id`, `task_id` (for the stronger attempt, the task of the failed attempt its
decision names), the route it climbed `from` and `to` (`model`, `reasoning_effort`, `profile`),
`deferred_by_parallel_builder` (a parallel Builder left the stronger attempt to this run, which made it
serially), `inherited`, `attempts`, `cost` and `outcome`:

- `attempts` are the role's stage records launched on the route it climbed to, from the escalation
  until the first of: a validation of its work that passed (that attempt included), unless one of its
  attempts was then charged as a failure (see `outcome`), or the role's next escalation of either kind
  (its next climb, the Builder's stronger attempt). The running one is included (`active`); dry runs
  and the runner's own stages are not attempts. A climb lasts for the rest of the run, so a later
  milestone's attempts on the climbed rung count until one of those ends it. A stronger attempt's
  attempts are this run's own Builder records: a parallel Builder's records the parent holds
  (`worker_milestone`) are its worker's, whose own stronger attempt is recorded only in its worker
  run. A validation judged an escalation's work when one of its attempts produced it, or, for the
  Builder, whose work another role validates, when the Builder's last attempt before it is one of its
  attempts. No other role is judged by another role's validation: a Tester PASS of the Builder's work
  is not the work of a Completion Reviewer's or Resolver's climb. Nor is a validation of another
  milestone's work, or of work on a route the role was moved to. The runner assigns every task, a
  rework included, a new id, so an attempt's milestone is its task's contract hash and milestone ids
  (`current_task`, `task_archive`): an attempt whose task is of another milestone than the attempt the
  escalation was made from (a later milestone, or a replanned contract's) is not its work, and for the
  Builder neither is a validation whose own task is: a replanned contract's first task may be a
  validate task, whose Tester runs before any Builder attempt. When either task is not recorded, they
  are not told apart. The Builder's retry policy's charge names the record of the attempt that failed:
  the Builder's own, or the Tester's or Completion Reviewer's that sent its work back, whose work is
  the Builder's last attempt for that record's task before the decision; when no Builder attempt of
  that task started before it (a validate task: unchanged work sent back to the Tester; a record that
  names no task), the Builder's last attempt of that task's milestone (of any, when it names none)
  before that record. A review that sends the work back also assigns a correction task (an implement
  task whose `decision` is `REWORK`), which charges the Builder's last attempt of that task's
  milestone before it was assigned: with the retry policy off (`settings.workflow` set, or
  `builder_retry` disabled), nothing else records that a review sent passed work back.
- `cost` prices those attempts as `cost` prices a stage: `usd` (reported plus estimated),
  `reported_usd`, `estimated_usd`, `unpriced_attempts`, `unrouted_attempts` and `complete`. An attempt
  with no usage record is unpriced, never zero: `usd` is then a floor (`complete` false), or null when
  no attempt is priced. A stage record saved without a launch route (before 2026-10-01) cannot be
  shown to have run on the route it climbed to: the role's such records in that span are counted in
  `unrouted_attempts`, not listed in `attempts`, and no validation of them decides the outcome; while
  there are any, the cost is unknown the same way (`complete` false, `usd` null when no listed attempt
  is priced). An escalation whose attempt never launched (a cost-cap or time-budget stop before it)
  cost `0`.
- `inherited` is true for an escalation made before this run was created: in a checkpoint
  continuation (`autocode checkpoint --restore`), one the restored run made. Its attempts there are not
  in this run's stage records, so its `cost` is unknown, never zero: `usd` is null (a floor of its
  attempts since the restore, when it has any) and `complete` false. What that run spent is in `cost`'s
  `inherited_usd`.
- `outcome` is `passed`, `failed_again`, `paused` or `running`, and `outcome_basis` says what decided
  it, the first that applies: the first decisive record after it (`validation`: a validation of its
  work passed, unless one of its attempts of its milestone was then charged as a failure: by the
  Builder's retry policy, as it charges a review that sends passed work back, or by any correction
  task of its milestone assigned after that PASS, also one that sends back a later attempt that
  failed its own check; `later_escalation`: the role climbed again, the milestone made another
  stronger attempt, or the Builder made its stronger attempt after climbing, or climbed after it,
  from this escalation's attempt), the Builder's retry-limit pause (`recorded`: the runner's `paused`
  stamp, or the `pause` decision that charged one of its attempts of its milestone, since the runner
  does not stamp an escalation it already stamped `passed`), a validation of its work failing or blocked
  (`validation`), else such a charge (`recorded`: a retry, the stronger attempt, the retry-limit pause
  or a correction task charged to one of its attempts of its milestone), the runner's `passed` stamp
  (`recorded`), for a role other than the Builder, only when every attempt of its role since it, until
  the role's next escalation, ran on the route it climbed to and there was at least one, else the
  run's status now (`run_status`: complete is `passed`, running is `running`, any pause, wait or stop
  is `paused`). The runner stamps another role's open climb `passed` where the Completion Reviewer or
  Resolver assigns the next task while the last validation passed, whoever's work passed, so that
  stamp is not taken over a failure of its own work, once a person or the Builder's retry policy
  moved the role to another route, or when the role ran nothing since.
  Validations judge the Builder's work, and a run saved by AutoCode before this change (#612) may hold
  a `passed` stamp the runner wrote on the Builder's stronger attempt in the handler that made it, at the PASS the review
  just sent back, before that attempt ran, so the Builder's stamp is never taken. It is a projection of saved records, so it can change as the run
  continues.

A parallel Builder's own climbs and stronger attempts stay in its worker run's state, which the view
does not read; a stronger attempt it leaves to the parent is listed once the parent makes it.

`progress` is how far the run has got, counted only from saved records
(`tools/autocode_progress_view.py`; added by `autocode --status`, which supplies
the accepted milestones, the valid review receipts and the state of the recorded
workers). `line` is the one line a person reads, for example
`Builder working · 1 of 3 tasks done · 1 of 3 requirements checked, 1 failed · 1 open problem · nothing needed from you`;
its wording may change, so programs read the fields beside it:

- `continuing`: a freshly observed controller is applying a saved stop or
  reconciling a closed attempt before saving its next transition. Clients
  show work in progress while its next checkpoint is being saved. The observation
  grants no action; the current `needs` and `next_command` still decide that.
- `headline`: `Complete`, `Waiting for you`, `Paused`, `Waiting for another run`,
  `<job> working` (`Tester writing tests first` while the Tester writes the approved
  tests before the Builder starts; the same stage reads `Tester strengthening tests (round 1 of 2)`
  while it strengthens tests of code the Builder already wrote, and `Tester repairing tests (round 1 of 2)`
  while it repairs a protected test a review sent back, repair first when both are pending, from the same
  record and round the `recoveries` list shows, #3924), `<job> finished` (its report is saved but not applied yet),
  `<job> finished · Next: <job>` when the run already knows the job after that
  finished one (#1711), `<job> attempt ended` (an ended or accounted attempt
  still held for reconciliation, without asserting a successful report or confirmed cleanup),
  `Next: <job>`, `<job> stopped without saving a report` (the
  recorded workers are
  gone; see the top-level `stale` and `next_action`; a stopped runner check is named
  `Runner check (...)`), or the status in words when no stage is known. Job names
  come from `autocode_roles`; `stage` is that name.
- `needs_you`: what a person has to do, in words: what `needs` asks for, the
  top-level `next_action` when the workers are gone, or `plan approval needed`
  while a saved plan waits to be shown for approval.
- `tasks`: one item per milestone of the current plan, proposed or approved (`number`,
  `id`, `label`, `state`, `current`), with `done` and `total`. `state` is `done`
  (accepted under the current contract, or the run is complete), `working` (the run is
  on it now), `waiting`, or `unknown` when milestone checkpoints are off (`known` is
  then false until the run completes).
- `requirements`: one item per acceptance criterion. Its state comes from the newest
  `PASS` or `FAIL` for it across the Tester results under the current contract (the
  current validation and the ones before it); `NOT_VERIFIED` and a missing row leave
  an earlier verdict standing. `checked` is a pass in the current validation with no
  different source recorded since; `checked_earlier` a pass from an earlier
  validation, or from one the source has changed since (`rebuilt_since_check`);
  `failed`; `awaiting_review` (a human-review criterion the Tester passed but no
  person has accepted yet); `reviewed` (a person's review receipt is valid for the
  current validation); `unchecked` otherwise, never `checked`. Each state has a
  count. Results under another contract, or with no contract hash under a contract,
  do not count. The view does not read the workspace. Before a plan has criteria,
  `label` counts the requirements in the published Requirements record (the view's
  `requirements`, #3864): `4 gathered requirements ready for review` while the
  Requirements review question waits for the person, otherwise
  `4 gathered requirements, no plan yet`; `total` still counts only the plan's criteria.
- `problems`: `open` counts the open findings (`items`: `id`, `finding`, `source`,
  `severity`, `blocking`) plus, for a code or design review and a design-conflict
  stop, the findings that job saved instead (`reports`: `kind`, `blocking`,
  `advisory`, `report_path`; a design review also has `questions`, the number of
  questions its report asks, and `revision`, 1 until a reply revises it). A design review's
  `blocking` and `advisory` count its open concerns: a concern a reply resolved
  is not a problem.
- `for_earlier_request`: true after a `--follow-up` until the follow-up's own plan is
  drafted; the previous request's tasks, requirements and review findings are then
  left out.
- `retry`, only while the current stage (the active attempt's, else the next one's) is
  in a run of failures (`tools/autocode_failures.py`): `failures`, how many attempts in
  a row have failed the same way, and `limit`, how many such failures stop the stage
  (`PAUSED_REPEATED_FAILURE`). A later outcome of the stage ends the run and the field
  is omitted. Display only: the retry itself is the core's, and the terminal chat shows
  it as "2 tries left" or "last try" beside the retrying stage.

No field is a percentage or an estimate from elapsed time.

`displayed_plan` is an optional structured approval projection: `revision`, `hash`,
`token`, `acceptance_criteria`, `constraints` and `permission_boundaries`. It appears
only when the last displayed token matches the current sealed contract. It also includes required
`review_summary_markdown`, a bounded overview derived from that same body: proposed approach,
work stages, scope counts, boundaries, remaining decisions and approval status. Duration and
execution cost are explicitly unestimated because the canonical contract records no such estimate.
This overview adds no model call, new recommendation or approval authority. The complete
`review_markdown`: core-generated readable material terms of that same canonical body,
including outcome/user, deliverables, behaviors, failure cases, approach, decisions,
criteria and verification, milestone dependencies/paths, first task, exact-output
examples and local commit intent. It omits file front matter, approval tokens and
opaque runner records. This display text is never parsed as action authority;
structured fields and the exact token remain authoritative. A missing, empty or
malformed review blocks approval with the existing client-gap explanation.
When current-source Planner output is available, `displayed_plan.suite_reports`
describes the historical command, named test count and reported paths. Collection and
execution are separate observations. An execution command with explicit test selectors
sets `selected: true`. The reports have `independently_verified: false`, leave
free-text plan claims unverified and do not change the approval token.
Saved legacy bodies are rendered from their available terms without changing their
identity; older cores lacking this field must be updated before the new editor can
offer plan approval. Missing,
modified or stale contracts do not expose it. Criterion `verification_method`,
`human_review`, the optional `current_behavior` (what happens today, from the
bound diagnosis; #2133) and the optional `supersedes` (original tests the criterion
replaces, each `file` and `test`; #2748, [protected tests](protected-tests.md#tests-an-approved-plan-replaces)) values are copied without interpreting or coercing model-authored
text. Where the body carries them it also includes `milestones` (each with at least
`id` and `objective`) and `end_to_end_flow`: the completion order the approval binds,
so a person approving a member plan can see a coordinator-owned joint-proof milestone
in the milestone list instead of only in criteria summaries (#2434); sealed legacy
bodies predate both fields and simply omit them, keeping every earlier field's shape.
Automation must check these structured fields and bind the token to
`needs.token`; do not infer approval authority by parsing headings or review labels
embedded in `--show-goal` prose. This projection is not approval, execution permission
or completion proof; the existing CLI approval checks remain authoritative.

`approved_contract` is the plan in force: the contract that was approved, for as long
as that approval holds. It has `revision`, `hash`, `token` (the `r<revision>:<hash>`
that was approved), `task_id`, `approved_at`, `approval_source` (`skip_to_build` when the
person chose on starting the run to approve the reviewed plan, otherwise `person`) and `body`, the full approved contract
body (outcome, deliverables, acceptance criteria, constraints, permission boundaries,
end-to-end flow, technical approach, milestones and the rest) copied as saved. It also has
`goal_hash`, the SHA-256 of that body (what `autocode plan --check FILE` prints for a file
holding exactly this plan), and `plan_file`: null, or, when the plan was loaded with
`--goal-file` and not approved, changed and approved again since, the file's `path` and
`goal_hash`, the `revision` it was loaded as and the parts of the plan that `changed` since
then, apart from the runner's records of the plan's review (#720). A malformed record gives
null, never an absent `approved_contract`. It is
absent until the current sealed contract carries an approval of exactly its token,
once a newer draft revision replaces the approved one (a goal change, or the plan a
`--follow-up` drafts), and while the contract itself records an open blocking
question (approval refuses one); a question the run asks after approval does not
remove it. An edited or stale contract does not expose it, and a completed run keeps
it. Until a follow-up's own plan is drafted, and for a follow-up answered by a
review, design or discussion, which drafts none, it is still the earlier request's
approved plan; compare `turn` or `progress.for_earlier_request`. A follow-up that
builds the design the previous turn proposed is the exception: when the design
check passes, the design turn's plan is archived, so `approved_contract` is absent
until the build's own plan is approved. The approval is
normally the user's, but a small bug fix approved under the workflow policy the user
agreed to (the short path for small fixes, off for now; see
[Bug fixes](workflow.md#bug-fixes)) shows it too, and the view does not say which.
`displayed_plan` is what a person is asked to approve; `approved_contract` is what
was approved. A coordinating layer reads a child run's approved criteria here, never
from `state.json`. Like `displayed_plan`, it
is neither execution permission nor completion proof.

`approvals` lists every plan and review approval, completion acceptance, goal edit and
pause-releasing resume the run recorded, oldest first (#722): `kind` (`plan`, `review`,
`completion` for `--accept-completion`, `edit` or `resume`), `at`, `actor` (`user_cli` for a
person, `workflow_policy` for a small bug fix approved under the workflow policy),
`contract_token` (the plan token approved, or the draft an edit installed; null for a review,
a completion acceptance or a resume), `criterion` (the accepted criterion, null otherwise),
`pause_status` (the pause a resume took the run out of, such as `PAUSED_TIME_LIMIT`, or the
one a pause intervention interrupted; null otherwise), `source` (`skip_to_build` for a plan
approved because the run was started with `--skip-to-build`; null otherwise) and `provenance`: `git_user_name`,
`git_user_email`, `host`, `command` (`autocode`, the `resume` command word when typed, and
the invocation's option names, never their values) and `claimed_as` (the `--as` name, or
null). None of it is verified ([Who approved](execution.md#who-approved)). `provenance` is
null for a record saved before AutoCode kept it and for a workflow-policy approval. It is a
history: an approval stays listed after a newer plan or a rejection replaces it, so read what
is in force from `approved_contract` and `evidence.acceptance[].human_reviewed`. It is empty
until the first record.

`routes` maps every configured role to its saved `model` and `engine`, plus
`reasoning_effort` (null when unspecified), resolved per-role `provider`, and
`job` (its primary job's screen name from `autocode_roles`). These are configured
assignments, not evidence a stage ran or a prediction of conditional routing or
escalation. Several slots can serve the same job. The actual history is in
`usage.accounting.attempts`: each attempt now also includes `job`, derived from
its stage and workflow, alongside its recorded model and `launch_route`, and
`route_role`, the slot whose route the stage launched when that differs from its
unit `role` (null otherwise; #2114).
Clients must keep configured assignments separate from actual attempts; changing
a saved route does not rewrite an earlier attempt's model or reasoning effort.

The top-level `provider` names the provider those OpenCode-engine routes launch through
(`opencode`, `claude` for the [built-in Claude Code provider](providers.md#claude-code-provider),
or a configured tool's name); it is null when every role runs on Codex. `route_assignments` lists, oldest first, every model a person named for a
role after its quota ran out or its provider's content filter refused it: `kind` (always `route_assignment`), `role`, `job`,
`from`, `to`, `engine`, `stage`, `attempt_id`, `events`, `pause_status`, `at`,
`actor`, `via` (`answer`, `resume_flag`, or `stage_models` for a model the person changed between stages with
`--stage-model`) and, when `via` is `answer`, the `request_id` it answered. It is empty for runs that never
stopped on quota or a refusal and whose models the person never changed.

<a id="operational-information"></a>
For a diagnosed criterion contradiction, an answer need may include
`recommended_revision` with `acceptance_criteria: [{id, criterion}]` and
`recommended_revision_response: "Accept recommended revision"`. Present the
request's current/proposed wording before submitting that exact response through
`TaskRun.respond_operational(request_id, token, text)`.
Acceptance installs a draft; it does not advance the run or approve the plan.
Follow the next published need through configured plan review and explicit
`approve_plan(new_token)`. The correction is limited to existing criterion text:
at most 32 rows, with IDs up to 128 characters and wording up to 8,192 characters.
All verification, human-review, source and permission fields are preserved.
Replaying the identical response is idempotent. A stale request or changed
diagnosis is refused, and other information keeps the ordinary hold.

`information_review` describes Resolver's one re-evaluation of the corrective
information last sent to an operational request (`--resolver-response
provide_information`), or is `null`: `request_id`, `status`, `cause` (the pause
the request was for), `scheduled_at`, `evaluated_at`, `decision` (`hold` or
`continue`), `reason`, `action` and `receipt` (the runner-owned decision record).
`status` is `pending` until the next resume at that pause (`autocode resume` or
`--resume-paused` with no other recovery flag) evaluates it once, with no provider
call. A run that left the pause first (through another control, or to a newer
request) never evaluates it, and `status` reads `superseded`. Otherwise
it is `held` (still paused, `action` and `needs.action` name the control it
requires, such as `--resume-paused --grant-recovery N`, a raised bound,
`--abandon-stage ATTEMPT` or, at a parallel Builder member's quota or
content-filter stop, `--resume-paused --retry-builder M`, which `action` also names
while the review is `pending`; at `PAUSED_PLANNING_BUDGET` that is the
`planning_budget` need's `action`), `admitted` (the run continued through the normal
admission checks) or `stale` (the run, request, response or evidence changed after
the response, so it was not evaluated and Resolver asks a fresh request). Information never raises a limit, resets
a count or approves anything; a later resume repeats a held decision without
evaluating again.

`tool_containment` says how built-in OpenCode stages other than planning run their
tools: `contained` (inside the kernel tool boundary, see
[Execution](execution.md#native-tool-containment)) or `uncontained_user_accepted`
(the run was started or resumed with `--allow-uncontained-tools`; those stages have
OpenCode's own permission checks only, and each such stage record says
`uncontained_tools: true`). It is `null` for runs that launch no such stage: the
native Codex engine (unless its Investigator is pinned to an OpenCode model) and
configured providers.

`tool_containment_backend` names the kernel boundary the latest contained launch ran
in, read from that launch's own stage record (the running stage first), never from
the machine reading the status: `backend` (`seatbelt` or `bubblewrap`; `null` if the
record names neither), `backend_version` (the macOS release, or `bwrap --version`), and
that launch's `stage`, `iteration` and `started_at`. A launch saved before backends were
recorded reads as `seatbelt` with a `null` version, since Seatbelt was the only backend
then. Launches without a boundary (planning, uncontained, configured providers, Codex)
are passed over, so after a run turns uncontained this still names the last boundary
that applied; `tool_containment` says whether the run's stages are contained now. It
is `null` until a stage launches contained.

`package` is the repository directory a run started with `--package` works in,
or `null` for a run of the whole repository; see
[Monorepo packages](workflow.md#monorepo-packages).

`agent_assistance` records each [Builder or Tester assistance request](agent-step.md), its milestone,
task, source revision, reason, and any subsequent advice or question and answer. An empty list
means no assistance was requested. Only a current `needs` question accepts a response.

`direct_rework_assignments` records a repair assigned directly from a Completion
Owner's accepted REWORK report. Each entry binds the original and assigned tasks,
contract, source, report and evidence hashes, and the ordinary retry charged by
the runner. It is assignment provenance, not a Resolver diagnosis or completion
proof. The list is empty for runs that have never used this path.

Direct assignment is limited to the first ordinary repair of a single serial
milestone, with an independent Tester's executed failure and a complete task
within the same approved scope. Ambiguous or incomplete tasks, repeated failures,
parallel/integrated work and recovery cases retain the Resolver path. Pending
human decisions remain intact and hold the handoff before either route. Modified
sealed evidence pauses before dispatch. Every assigned repair still requires
fresh verification and independent completion acceptance.

`workflow` is the kind of job, named by Requirements, the first stage of every
new run and follow-up turn (#1846, #1860): one of `build`, `bugfix`, `review`,
`design` or `discuss` (see `scenarios/README.md`, "Workflows"). The kind labels
the run and its report; every kind then takes the same path (#3010). A flow
without a Requirements stage (the v2 planning flow, a run without a Requirements
role) is planned as a `build` from its first stage, unless `--workflow` names
another kind. It is `null` until Requirements has named the job, and for runs
that predate it. `workflow_source` is `"model"` when a model decided it
(Requirements, or the Job recognizer an earlier runtime ran), `"user"` when
`--workflow` named it and `"default"` when no stage names it on the run's flow;
`workflow_reason` is `Requirements understood: <outcome>` (`Requirements named
no job; planned as a build` when its report named none), the default's reason,
or an earlier runtime's recognizer's one-sentence reason. Both are `null`
whenever `workflow` is.

`planning_depth` shows how much planning the run chose and why
([adaptive planning](adaptive-planning.md)). It is always present:

| Field | Meaning |
| --- | --- |
| `adaptive` | Whether the run plans adaptively (`--adaptive-planning`, the default where it applies); `false` on the fixed sequence |
| `clarity` | `"clear"` or `"vague"`: the judgment of the request text by Requirements when it names the job (an earlier runtime's recognizer on a flow without Requirements); `null` on the fixed sequence, on a flow without Requirements, under `--workflow`, and before the job is named. It no longer skips Requirements, and since 2026-11-11 it no longer lowers plan review |
| `requirements_skipped` | `true` only on a run saved before 2026-10-22 whose recognizer judged a build request clear and sent it straight to the Planner, `false` where such a run's judgment kept the Requirements stage; `null` on every newer run, which always runs Requirements first (#1860), and wherever clarity decided nothing |
| `plan_size` | `"small"`, `"medium"` or `"large"`, measured from the draft's milestones and the files they touch at its first review; `null` before that review |
| `size_signals` | The counts behind `plan_size`: `milestones`, `affected_paths`, `acceptance_criteria`, `dependency_edges`; `null` before the first review |
| `review_limit` | The plan-review call allowance set at the first review (`0` is unlimited); a large plan gets one more call. A later `--planning-review-call-limit` changes the allowance in force, not this record |
| `challenges` | How many first-style reviews the Plan Reviewer has made |
| `approved_early` | `true` when the Plan Reviewer approved the Planner's draft at a first-style review, with no revision or final review |
| `uncited_sentences` | How many source sentences the latest Planner draft's criteria leave uncited, counted by the runner; `0` when none or unknown |

The Plan Reviewer still reviews every build plan and you still approve it; these
fields only report the decisions.

`plan_review` shows the Plan Reviewer's latest accepted verdict in the current planning cycle
(`tools/autocode_plan_review_view.py`). It is `null` until the first review is accepted; then:

| Field | Meaning |
| --- | --- |
| `stage` | `review_plan` (a first-style review) or `finalize_plan` (the final review) |
| `role` | The job's screen name (`Plan Reviewer`) |
| `model`, `reasoning_effort` | The model and level the accepted review ran on, or `null` when the saved report has no launch record |
| `verdict` | `approved`; `changes_requested` (a first-style review with a blocking concern); or `unresolved` (a final review that left a concern unresolved or a blocking question for you) |
| `blocking` | The blocking concern ids, or the concern ids the final review left unresolved |
| `concerns` | The first-style review's concerns: `id`, `concern`, `blocking`, `requested_change` |
| `from_earlier_plan` | `true` when the review was carried over from an earlier plan after a planning restart, so it judged that plan, not the one shown |

It is display only and grants nothing.

`stage_policy` records which planning path a bug-fix run took and why
([compact planning](adaptive-planning.md#compact-planning-for-bug-fixes)). It is `null` until a
bug-fix run's Investigator has reported (and for every other job); then:

| Field | Meaning |
| --- | --- |
| `version` | `1` |
| `path` | `"compact"` (the runner wrote the draft; the Plan Reviewer reviews it) or `"full"` (the Planner's draft runs) |
| `reasons` | Every trusted signal that kept the full path, in words (`the run did not opt in (--compact-bugfix-planning)`, `the project declares no sensitive-paths, so every path counts as sensitive`, `the fix touches sensitive paths: ...`, `the compact draft was refused: ...`); `[]` on the compact path |
| `basis` | The records the decision rests on: `diagnosis_output_hash`, `diagnosis_source_revision` and `requirements_output` |
| `decisions` | One row for `draft_plan` (the Planner's draft): `decision` is `"omitted"` or `"included"`, with its `reason`, and `covered_by` names what covers an omission (`runner:compact_draft`, `review_plan`, `person:approve_goal`, `runner:regression_proof`) |
| `fallback` | `null`, or `{"from": "review_plan", "reason": ..., "review_call_refunded": true/false}` once a review could not approve the compact draft and the run returned to the full path (the compact review's call is given back to the full path's allowance) |

The record reports a decision the core made from trusted inputs; it grants nothing, and a
client renders it without acting on it.

`stage_decisions` lists which stages the run ran and which it skipped, and why, in one place. It is
always present, `[]` before the first stage launches. The runner already decides whether each stage
runs; this record copies those saved decisions and makes none of its own. There is one row for each
stage the run launched, in the order it first launched, and one row for each stage a saved decision
passed over, placed after the stage that decided it:

| Field | Meaning |
| --- | --- |
| `stage` | The stage's code name (`requirements_gather`, `draft_plan`, `revise_plan`, ...) |
| `job` | Its job key from `autocode_roles` (`planner`, `plan_reviewer`, ...) |
| `label` | The job's screen name (`Planner`) |
| `decision` | `"run"` when the stage launched, `"skip"` when a saved decision passed over it |
| `reason` | Why a stage was skipped, in words; `null` for a stage that ran |
| `covered_by` | For a skipped stage, what still covers its job, in `stage_policy`'s terms (`review_plan`, `person:approve_goal`, `requirements_gather`, ...); `[]` for a stage that ran |
| `launches` | How many times the stage launched; a report repair is not a launch of its own. `0` for a skipped stage |
| `effort_choice` | The latest launch's reasoning-level decision (lowered for a small, clear task, raised for a hard plan), as the stage record saved it; `null` when no rule applied or the stage was skipped |

The skips shown today are:

- the Plan Reviewer (`review_plan`), the Planner's revision (`revise_plan`) and the final plan review
  (`finalize_plan`) on a qualifying fast-lane or auto-lane first draft, or `revise_plan` and `finalize_plan`
  when the Plan Reviewer approved the draft at a first-style review (`planning_depth.approved_early`);
- every remaining spine stage (`draft_plan` through `review_completion`) when Requirements answered a
  discussion itself and the run finished on that answer, credited to `requirements_gather`;
- `plan_task` through `review_completion` when a `--plan-only` run ended at the accepted plan, credited to
  `person:approve_goal`, or `plan_task` (plus `builder` on a validation-first task, and `builder` and `tester`
  when the initial milestone was carried forward) when joint-plan approval assigned execution directly;
- the Planner's draft (`draft_plan`) on a saved compact bug-fix run (`stage_policy`);
- the Tester (`tester`) on a combined-review run (`--review-routing combined`): as the Builder hands its
  work to `review_checkpoint`, which does the Tester's job in one call, the runner saves this skip in the
  run's `stage_skips` record, covered by `review_checkpoint` and `runner:regression_proof`. The row is
  left out once a real `tester` launch followed, as after the checkpoint asked for a targeted consultation.

Current runs record each passed-over spine stage in `stage_skips` (`tools/autocode_stage_gate.py`) at the
boundary transition that advances past it; `stage_decisions` reads `stage_skips` first and merges per stage
with the fallback reconstruction for runs saved by earlier versions, showing each stage at most once and
never showing a stage that launched as skipped.

A stage that launched is never shown as skipped. Whole stages are not reused, so no row says
`reuse`: reused evidence inside a stage, such as a regression baseline or a report repair's
execution, stays in that stage's own record. The terminal chat's Pipeline panel marks a job
`✓` when one of its stages ran and `–` with "skipped" when every one of its stages was skipped,
and `/details` lists the whole record in words.

`pipeline` lists the six pipeline jobs in order (Requirements, Planner, Plan Reviewer, Builder,
Tester, Completion Reviewer) so a client can show the whole pipeline without a table of job names
of its own (`tools/autocode_stage_pipeline.py`). It is always present. Each row is read from
`routes`, `stage_decisions` and `run_metrics` and the saved running and next stage:

| Field | Meaning |
| --- | --- |
| `job` | The job key from `autocode_roles` (`planner`, `plan_reviewer`, ...) |
| `label` | The job's screen name (`Plan Reviewer`) |
| `state` | `working` (one of its stages is running), `next` (its stage runs next while the run waits or is between stages), `ran` (it launched at least once), `skipped` (a saved decision passed over it and it never launched), `pending` (not reached yet) or `not_run` (the run has ended without reaching it) |
| `model` | The model of the route the job runs on (`routes`), or `null`; the models that actually ran stay on `usage.accounting.attempts` |
| `reasoning_effort` | The level it last ran at when a rule moved it (`stage_decisions[].effort_choice`), else its route's level, or `null` |
| `spent_usd` | Its accounted spend from `run_metrics.by_job`, or `null` when none of its stages has reported cost. The job metric's zero floor is not a reported zero; `cost.breakdown.by_stage` distinguishes them |
| `spent_complete` | Whether every stage's accounted cost is known. When false, a numeric `spent_usd` is a floor, displayed as `$X+`, not a whole amount |
| `reason` | Why a skipped job was skipped, from `stage_decisions`; `null` otherwise |

On a combined-review run the Tester job reads `next` while the checkpoint is the next stage and `pending`
while its slot is prepared, never `skipped`, and `ran` once the checkpoint launched.

`ran` says the job launched, never that its work was accepted. The record grants nothing; the VS
Code chat shows it as the strip at the top of a chat.

A finished or accounted attempt retained in the active slot is a job that `ran`,
not one that is `working`. Its failure, interruption or rejected answer remains in
the public usage attempts. A queued job is not labeled `next` while that retained
attempt still awaits reconciliation. This display distinction grants no result,
cleanup, retry, route or completion authority.

A prepared slot, chosen stage and start timestamp precede process launch and do
not establish `ran`. A recorded provider PID or settled legacy attempt establishes
that launch; `working` additionally requires the same fresh, positively supervised
activity observation used by progress, the chat notice and model-choice wording.
Unknown, stopped or unowned activity keeps its existing liveness and unresolved
accounting facts. It never becomes an invented exit, finish or successful result.

`proxied_requirements` lists the requirements the current plan proves only on a stand-in
(#2068): the user-visible result is rendered by code outside this checkout, so the plan's
criteria prove an internal value the result is believed to depend on. Each row has
`requirement_id`, `evidence` (the criteria it cites) and `proxy_reason`. A plan may mark a
requirement `proxied` only with the person's word: a saved answer cited in `proxy_reason`, or
until then a blocking decision question about that requirement, which the run asks before the
plan can be approved. It is `[]` when there are none or no plan yet, and it grants nothing; the
approval screen lists the same rows under "Proven only on a stand-in".

`needs` is `null` when the run is complete. Otherwise its `kind` says what the
run is waiting for:

| `kind` | Waiting for | Extra fields | Answer with |
| --- | --- | --- | --- |
| `approve_plan` | approval of the plan AutoCode displayed | `token` | Approve the plan |
| `answer` | answers to clarifying questions or a decision | `questions` (id, question, why, options, proposed_default, allow_custom, optional delegable), `request_kind`; for a question Resolver published, also `resolver_request_id`, `resolver_token` and `resolver_scope`; with `resolver_scope` `blocker` or `operational_exhaustion` (and no `route`), `action` is the response command; when `pause_origin` is `PAUSED_NO_PROGRESS` because a repeated incident was held, also `retry_action` (`--resume-paused --retry-failed-stage`), the one scoped retry the hold admits after inspection | Answer, with the current `resolver_token` (`next_command` lists every open `--answer ID=ANSWER`); remaining questions return under a new token. A question with `options` accepts free text when `allow_custom` is `true`, and otherwise takes one of those labels or its `proposed_default`. A `blocker` or `operational_exhaustion` request refuses `--answer` and takes `action` (`respond_operational()`), or, after inspection, `retry_action` (`retry_failed_stage()`) |
| `review` | a person to accept specific acceptance criteria | `criteria`, `token`, `question` | Approve a review, per criterion |
| `planning_budget` | more plan-review calls | `reason` | Plan feedback, or `--planning-review-call-limit N` |
| `recover_source` | an investigation's own job without a saved original source identity, or a held native planning cleanup (every other job pause without one ends with a recorded outcome at its next resume, `autocode_job_end`) | retained retry metadata, `recovery_hint`; `action` is null | Inspect the archive and current changes before a new run |
| `replay_stopped` | A stopped workflow job's recording cannot supply a valid next action for the saved attempt and current source | `reason`, `resume_unavailable`, and `stage` when available | Inspect the recorded stop. Replay stays paused and `next_command` is null. |
| `retry_job` | inspection of a stopped workflow job | `job_retry_token`, `archive`, `write_diagnosis`, `recovery_hint`; `retry_unavailable` says when the saved retry configuration requires a model answer before retrying; `route` after quota, a content-filter refusal, an authenticated output limit, authentication failure or a fully stopped exploration-budget timeout (a hard stage deadline is extended by AutoCode and then retried exactly, with no `route`, #2605) | Exact retry after restoring original source; with `route`, name another model first |
| `resume` | a person to inspect a pause and resolve its cause | `reason`; `resume_unavailable` explains a held frontier and the view names no next command; `stale_checks` names failed recovery-packet checks without bound values; `new_run_required` with `action=fresh_run` preserves an immutable caller-binding failure and requires a new run; `edit_required` at a repairable component-plan stop prescribes `action` (`--edit-goal FILE`) or `feedback_action` (`--feedback TEXT`), then fresh approval; at `PAUSED_ACCEPTANCE_TESTS` (the Tester's pause) `action` is `--resume-paused`, which reruns the Tester and a fresh proof on the same plan, `chat.input` offers the `feedback` message that revises the plan and returns the run to plan approval, and `guidance` names both (a yes takes the named command, so it never carries a placeholder for the person's words); otherwise `action` when one command continues, such as `--resume-paused --no-progress-limit N` at a `PAUSED_NO_PROGRESS` its unchanged-batch limit caused, with `no_progress_batches`, the retained count N must exceed (or N is `0`), or `--resume-paused --retry-builder M` at a parallel Builder member's quota, content-filter or output-limit stop whose request was answered without a model, or `--resume-paused --retry-failed-stage` (also as `retry_action`) at a recovery novelty hold whose request is not yet published, where a plain resume would hold again; when that hold cannot take the retry yet, `retry_unavailable` instead says why (an owned or uncertain attempt to reconcile, or a different pending decision), the same reason the CLI gives; an attempt that exited cleanly with a recorded finish (a verification hold or stale source check stands on its result) keeps `abandon_stage` and its `--abandon-stage ATTEMPT then --resume-paused` action as a `resume`, because archiving it would discard that result; at a `PAUSED_REPEATED_FAILURE` whose active attempt, uncertain artifacts or pending report repair its retry gate will not authorize over, `retry_unavailable` carries that CLI refusal verbatim and `action` is the plain `--resume-paused`, never the rejected `--retry-failed-stage` (#1897) | Start a fresh run when required; otherwise correct and freshly approve an edit-required plan, or resume once resolved |
| `dependency` | a bound producer run's delivery (see [Dependencies between existing runs](#dependencies-between-existing-runs)) | `reason`, `producer_run`, `producer_workspace` | `autocode wait --run-dir <producer_run> --workspace <producer_workspace>`: returns when the producer needs a person or ends. Nothing to answer on this run: the dependency worker (`python tools/autocode_dependencies.py ... --watch`) calls `--receive-dependency MANIFEST` (`TaskRun.receive_dependency`) when the producer's verified delivery is ready |
| `continue` | no person input; the core may name a deterministic recovery in `action` (for example, setting aside an uncertain attempt that did not finish cleanly, or resuming bounded recovery when the saved progress ledger proves another slot is unnecessary) | `action` when present | Run only the named `next_command`, then read status again |

On a `retry_job` whose saved model question is the only admissible action,
`effort_drift: true` says the saved and current recognized reasoning levels
differ. It is display information, not permission to retry or to change the
saved route. A concrete model/level answer still passes the normal locked
source, token, provider and configuration checks before a new retry token is issued.

A `resolver_scope` of `operational_exhaustion` or `blocker` means Resolver
stopped the run because it could not continue safely (for example, the
run time limit was reached). That question is for a person who has looked at
the run; a caller must not answer it with a proposed default. Its `action` is
the response command. Its `questions` hold only the sentences meant for that
person: the operator advice AutoResolver saves with the request (flags, a
token's environment variable, `autocode resume`) stays in the saved request and
`stop_reason`, and an option's "with `--flag`" clause is dropped, so a client
can show the question as written (#3145). A `blocker` is often a decision about the approved
contract (a criterion Resolver proved contradictory): the response is retained
as information and never edits the contract, so after it the run holds and
`needs.reason` names the path that applies such a decision, `--edit-goal
body.json` followed by `--approve-goal`.

A retained no-progress question from an older validation-only Builder handoff can
instead offer `needs.kind=continue` and the normal named resume action. The core
authenticates the old question, approved task, independent review and current
source and evidence before returning the unresolved changed-line obligations to
scope review. This action launches no provider and grants no Builder attempt,
counter reset, evidence acceptance or plan change. Clients read the resulting
view for the next action; scope changes still require exact-plan review and
approval. Unrelated pauses and stale evidence do not qualify for this recovery.

When a role's quota ran out, its provider's content filter refused it, or its authenticated response exhausted the output limit, the `answer`
need also carries `route`: `question_id` (`route-ROLE`), `role`, `job`, `current_model`,
`engine`, `cause` (`quota`, `content_filter` or `output_limit`), `stopped_model` and, for a refusal,
`candidates` (configured models that would pass the launch rules; advice only). Its
question has no default and is never delegable; only a model a person names
answers it (`--answer route-ROLE=MODEL`), and the run then needs a resume. A
stopped workflow job carries the same `route`, with the same fields, on its
`retry_job` need ([Failed workflow jobs](#failed-workflow-jobs)).

When a person named a role's reasoning effort and the role's model does not declare
that level (GLM 5.3 declares `low`, `high` and `max`, not `medium`), the run pauses as
`PAUSED_EFFORT_UNSUPPORTED` before any stage launches (#2057). Its `answer` need carries
`effort`: `question_id` (`effort-ROLE`), `role`, `job`, `model`, `requested`, `declared`
(the levels the model offers) and `nearest` (the declared level nearest the requested
one; advice, never a default). Its one question lists `declared` as its `options`, has no
`proposed_default` and is never delegable. `next_command` is `--answer effort-ROLE=EFFORT`
with no token: a client fills `EFFORT` with one of `declared` a person chose, and refuses
anything else. The answer saves that level as the person's own choice and launches
nothing; the run then needs a resume. An effort the runner chose is never asked about:
the launch moves it to the nearest declared level and records the move.

Approving a plan or a review is a real user decision. Automated callers should
do it only when a person has delegated that decision to them, as the scenario
harness does for test runs.

Resolver scopes preserve separate decision authority even when they share a
needs kind. The fast execution matrix in `tests/test_needs_execution_matrix.py`
checks these scopes through the CLI's saved-action pipeline and the public
TaskRun methods; adding a scope or a needs-table row requires an execution case.

| Resolver scope | Need and decision | Authority retained after the decision |
| --- | --- | --- |
| `clarification` | `answer`: answer with the displayed Resolver token | Intent is saved for fresh planning; execution is not approved |
| `goal_approval` | `approve_plan`: approve the displayed sealed plan token | Only that current plan gains approval |
| `permission` | `answer`: select an offered scoped permission answer | The existing approved contract is preserved |
| `goal_change` | `answer`: answer the proposed change with its current token | Fresh planning and approval remain necessary |
| `human_review` | `review`: accept a named criterion with its current artifact token | Source and technical-evidence pins must still match |
| `blocker` | `answer`: use `respond_operational`, not an ordinary answer | Corrective information does not edit the contract or authorize execution |
| `operational_exhaustion` | `answer`: use `respond_operational`, not an ordinary answer | Existing limits hold; information is considered at the next explicit resume |
| `intake` | `answer`: answer the Resolver intake question with its current token | Intent is saved; no project plan or execution approval is implied |

AutoResolver never changes the approved contract itself. The resolver policy defines a `replan`
action (`autocode_resolver.ACTIONS`), but every decision the runner asks of it admits only
`continue`, `retry` and `escalate`, and a diagnosis only `retry` and `escalate`. A contract change
always goes through fresh planning and the person's approval of the new plan token. This is
deliberate: the Resolver adapter does not authorize contract replanning, implementation replay, new
permissions or completion.

## Supervision timing in status

`view.liveness.timing` reports an authenticated supervision receipt's
`monotonic_elapsed_seconds`, `wall_elapsed_seconds`, `admitted_stage_limit_seconds`,
`excess_wall_seconds`, `suspension_tolerance_seconds` and
`likely_host_or_vm_suspension`. Legacy or malformed timing is `null`. A runner
check exposes the same evidence at `view.runner_check.liveness.timing`. This is
passive evidence: stage, idle and tool limits and supervision triggers continue
to use monotonic awake time only.

## Runner checks in status

`view.runner_check` describes a local check in progress before the Tester:
its `stage`, plain-language `summary`, `started_at`, `updated_at`, `command` and
`output` path. It is `null` when no such check is active. These checks do not
consume a model turn. A resumed run saves its running state before the first
test starts, so it does not continue to look paused throughout a long suite.

The CLI also returns `runner_check_workers` with `checked`, `alive` and
`live_pids`, using the controller's recorded process birth identity. An exited
controller makes the checkpoint `stale`; an inaccessible process is unknown,
not assumed dead. Inspect retained test output before restarting a stale check.
The check activity never substitutes for a passing proof or independent review.

## Work in another repository

`view.scope` reports work the request places in another repository (#2066). Requirements
names each part, and the runner keeps it only when its quote is verbatim in the request or
a saved answer, or when it cites a file in this workspace that shows it.

A late Planner discovery uses the same scope gate. For an artifact-backed completed
Planner report, the core retains the report at that gate and applies it once after
the exact linked assignment succeeds. It does not ask the Planner to regenerate
that same report. Source, input, contract, settings, prompt and runtime changes
refuse reuse; ordinary draft validation, independent review and exact-plan approval
still apply. Legacy records without a retained handoff use ordinary planning.
The internal reuse binding is recomputed from current runner-owned inputs during
saved-run replay; no model answer supplies or rebinds it.

- `spans_repositories` and `external_parts` (`target`, `work`) list the kept parts.
- `dropped` names the targets of the parts the runner refused.
- `decision` is `this_repository` once the person chose it, else `null`.
- `uncovered` lists the targets this run leaves out.
- `linked` lists the other runs of this run's change set: the source run and each run
  linked to it (`changeset`, `target`, `role` `source` or `member`, `workspace`,
  `run_dir`, which is `null` while a linked run is starting). It is `[]` for a run in no
  change set.
- `briefs` holds a ready brief (`repository`, `brief`) for each repository the request
  spans, this one first, for a person who stops here and runs them separately.

A kept part stops the run before any plan, with one nondelegable question
(`workspace-scope-<identity>`, kind `answer`). The question binds the current human
turn and feedback to the exact external work; clients use its offered ID. The same
gate applies to a reproduced Investigator diagnosis and a follow-up with an existing
goal. Its only option is `This repository only`. Other
text is refused, and `--feedback TEXT` changes the request instead. After that answer the
plan must record each uncovered part in `scope_exclusions` as
`Not covered: changes in TARGET: WORK`, and `displayed_plan.scope_exclusions` shows it on
the approval screen. The Planner's packet names the exact entries
(`scope_exclusions_required`). A saved answer may correct one authenticated boundary's
exact wording: a user-backed `reworded` declaration whose replacement still names the same
peer moves that entry to the corrected text in every later draft and packet, while the
scope and assignment it was recorded under stay the same; a removal, a moved boundary or an
unbacked declaration keeps the original entry (#2467).

### Linked runs

`autocode changeset link --run-dir RUN --target TARGET --workspace PROJECT [--json] [-- OPTIONS]`
starts a run in another repository for one of the source run's `scope.external_parts`.
It is a layer above this interface: it reads the source run's status view and starts the
linked run with `TaskRun.start`, nothing else.

- `TARGET` must be a target in the source run's `scope.external_parts`.
- `PROJECT` must be an available project in the AutoCode registry (`autocode registry
  list`), named by its path or registry id. A path from the task text or a model's report
  is never used. An operator can register a fresh committed local checkout with
  `autocode registry add PATH`, without starting a task. Linking runs directly in
  that selected checkout; choose a dedicated Git worktree if needed.
- The linked run's brief is the source run's `scope.briefs` entry for `TARGET`. Arguments
  after `--` are the linked run's run options, such as its engine and models.
- The link is recorded in `changesets.json` beside the registry, so both commands need
  the same `AUTOCODE_HOME`. A target is linked once. A link whose run never started is
  dropped, so it can be made again. Linking from an existing member extends its canonical
  set, preserving the original source. The same target or workspace cannot be added twice.
  Ambiguous overlapping records from older versions are refused rather than choosing a
  different set for status and inventory.
- `autocode changeset status --run-dir RUN [--json]` shows the change set of any of its
  runs, each with the status, `needs` kind and `next_command` of its own status view.
  `autocode changeset list [--json]` lists every change set.

Linking does not answer the source run's scope question: its plan still records the linked
target as not covered there. Adding a member withdraws any shared execution release, so
the enlarged set needs a fresh approval of all current plans.

#### Approving the set

`changeset status` shows each run's plan (`runs[].plan`, the complete `displayed_plan` its
token approves) and `approval`:

- `set_token` is a digest of every run's identity and own plan token. It is `null` until
  every run offers a complete plan for approval, including a previously approved plan
  still held after an interrupted set approval. `waiting_on` names runs without an offer.
- `next_command` is the argument array that approves the set, or `null`. It is also `null`
  when every run has already completed under its approved plan: an unchanged completed run
  joins a revised set with that plan, but a set with no new plan has nothing to approve.

`autocode changeset approve --run-dir RUN --set-token TOKEN` reads every run's view again.
It refuses a token that no longer matches, then records a durable hold for the exact
membership before approving any member. Each approval uses the public
`TaskRun.approve_plan(plan_token, changeset_token=set_token)` operation, transported as
`--approve-goal - --changeset-token -` with `AUTOCODE_APPROVE_GOAL_TOKEN` and
`AUTOCODE_CHANGESET_TOKEN`. Each core publishes only its own exact approval at its durable
checkpoint; the coordinator never reads another run's private state.

The shared release is committed only after every member checkpoint has accepted the
same set. A failed/interrupted approval leaves all members held; inspect the current
plans and repeat the offered set approval to finish it. A later plan, task turn or
membership change withdraws the release before that changed checkpoint can commit.
The core checks the receipt before execution, including resumed and parallel Builder
work; an already dispatched attempt retains its normal safe-boundary lifecycle.

An explicit individual `--approve-goal` remains available and releases only that exact
run plan and turn. Reapproval after a held set uses the ordinary AutoResolver plan
request boundary and cannot clear a different pause, pending question or uncertain
attempt. An ordinary resume cannot release a held set. `changeset status.record_revision`
is the monotonic coordination-record revision used to reject stale record mutations.

#### Checking the set together and delivering it

Each run still passes its own completion gate. `changeset status` adds `verification`:

- `waiting_on` lists the runs not yet `TASK_COMPLETE`. Nothing is checked together before then.
- `check` is the integration command the person named, `result` its last run and `waiver` the
  person's reason to accept the set without it. A result or waiver carries `check_identity` and
  `current`. It is current only while the named command and execution target, member run/workspace
  identities, every run's status and every workspace's code (commit, diff and untracked files,
  AutoCode's own excluded) match the recorded evidence. Historical results and waivers without
  the check identity remain readable but are not current; run the check again or record a fresh
  explicit waiver rather than inferring approval for an unknown command.
- `done` is true once every run is complete and either a current result passed or a current
  waiver exists. With no command named, completed runs alone do not make the set done: separate
  green runs do not show the producer and consumer agree. Name a check, or waive it with a reason;
  clients say so while `check` is null and `waiting_on` is empty.
- `merge_order` and `next_command` (the `verify` argument array, while a check is due).

The summary's additive `record_revision` identifies the inspected change-set record. Changing
the check, verifying and waiving use a conditional write against that revision. If a command,
membership, waiver or competing check result changes the record while verification runs, its old
result cannot overwrite the new record or certify a replacement command. The action refuses and
asks for fresh inspection.

The actions:

- `changeset check-command --run-dir RUN --in TARGET -- COMMAND...` names the command, run
  with no shell in that run's workspace. `AUTOCODE_CHANGESET_WORKSPACES` holds a JSON object
  from each run's repository name to its workspace, so the consumer's tests can run against
  the producer's checkout. This is where the shared interface is checked. Naming a command
  clears both the previous result and its waiver, including when changing only the target.
- `changeset verify --run-dir RUN` runs it. A check that changes a workspace does not pass.
- `changeset waive --run-dir RUN --reason TEXT` records a waiver for the named check (or for
  having none), current member runs and code. It grants no waiver for a replacement check or for
  a check named after it.
- `changeset reopen --run-dir RUN --target TARGET [--message TEXT]` sends that run a
  follow-up, by default the failed check's command and output.
- `changeset order --run-dir RUN TARGET...` sets the merge order. By default the source
  run merges first.
- `changeset pr-body --run-dir RUN --target TARGET` prints the Markdown section that run's
  pull request carries: the change set id, every run, the merge order, the check's outcome or
  the waiver, and the parts no run of the set covers.

#### Change sets in clients

Each `runs --json` row carries `changeset`, the id of the change set its run belongs to, or
`null`. A client (owner decision 2026-10-25) may read `autocode changeset status --run-dir RUN
--json` for a run whose status view lists `scope.linked`, and take only the two argument arrays
it names, after showing what they act on:

- `approval.next_command`, after showing every run's `plan`. It carries the `set_token` of those
  plans, so a revision in any run makes the core refuse it.
- `verification.next_command`, the joint check.

Approval displays include each plan's `scope_exclusions` under **Not covered**, including work
left to another repository. The terminal chat and GitHub bridge show these terms
before approval; a set approval shows them for every member. Recorded replay approval matching
also includes exclusions and Git delivery, so changing only those terms still requires a new match.

The shared rule is `autocode_client_actions.changeset_action`. The terminal chat's side panel lists the linked
runs, `/changeset` shows the set and offers these actions, and `/runs` groups the chats of one
change set. The channel bridge posts the set's plans at a plan gate and takes `approve set` only with the set
token of the plans it posted (`docs/channels.md`). The other `changeset` commands stay the
person's own.

## Dependencies between existing runs

An already authorized delivery should not become a request for a person to assemble
hashes and review logs. At an exact stopped permission request, an operator can bind
the consumer to a producer using `--bind-dependency SPEC.json` (also
`TaskRun.bind_dependency`). The specification names `producer_workspace`,
`producer_run`, `question_id`, the current `request_token`, a human-readable `label`,
an explicit `files` list, and a `destination` beneath the consumer run's `evidence/`.
This action delegates only that delivery, records the authorization, and presents
`WAITING_FOR_DEPENDENCY` / `needs.kind=dependency`, with no question to answer.
It cannot consume a plan approval or artifact acceptance request.

Run `python tools/autocode_dependencies.py --workspace CONSUMER --run-dir RUN --watch`
to supervise this binding. The worker uses `TaskRun.status`, never another run's
private state. The additive `view.delivery` exists only for runner-verified current
completion, with the source snapshot, approved contract and independently recorded
Tester/completion review pins. The worker waits without model calls, copies only
the declared regular files into an atomic evidence bundle, checks the producer again,
then calls `--receive-dependency MANIFEST` and continues the consumer. It never imports
source into the consumer itself or accepts the consumer's integration result.

Both the binding and delivered receipt survive restarts. A single worker lock prevents
duplicate transports; a crash after publishing the bundle is safely replayable.
Changed producer source, missing review pins, modified deliveries and changed consumer
source/contracts block transport or resume. Operator feedback or an edited plan cancels
the wait so the new decision can be reviewed. Keep the worker running while waiting;
if it exits with an error, reconcile the reported cause and restart it against the same
run. A failed/incomplete producer cannot release the consumer.

`TaskRun.grant_recovery(N)` explicitly grants a positive number of additional recoveries after the operator inspects saved work and fixes the cause. It preserves recovery history and uses the CLI checkpoint guards. `resume_paused()` and operational guidance do not grant an allowance.

### Retained report repair diagnostics

`view.report_repair` is null without a retained rejected report. Otherwise it exposes
its stage, recorded source revision, attempt count and limit, plus original and
latest rejection diagnostics. Each reason has a fixed `category`, `error_sha256`,
and nullable `command_sha256`, `timeout_seconds`, `exit_code` and `planned`.
Unrecognized messages remain `unclassified`; raw commands, captured output,
report text and control tokens are never included. These are recorded errors,
not independently accepted evidence or recovery actions.

`freshness` is `recorded` when the saved source, task, contract and stage bindings
agree, `stale` when a binding changed or the caller's inspection found stale
repair evidence, and `unavailable` without a valid source digest. Recorded does
not assert that the current filesystem was rehashed. `active` additionally
requires a running report-only attempt for the original stage. No field grants
approval, retry, proof reuse or completion authority.

When the runtime changes, a pending repair with its original handoff binding and
complete artifact pins can be revalidated before another report-only or Resolver
call. The current loader and full result-application gates run against the saved
report and the original execution evidence; the archived bytes and provider
usage remain intact. A failed revalidation is recorded once for that runtime.
Older checkpoints without a handoff binding remain on the existing repair path:
the current handoff cannot authenticate what the original provider saw.
Bounded report edits can append missing array entries at consecutive indices
starting at the original array length. They cannot insert before existing
entries or skip an index, and all ordinary report and evidence checks still run.

### Failed workflow jobs

`job_report_recovery` is always null: it offered an interrupted bug Investigator's report for
adoption, and that stage is retired (every task takes the same path, #3010). The field stays
in the view, which never removes a field.

A stopped workflow job (the Design Reviewer, the stuck-stage Investigator or the acceptance-test
writer) publishes
`needs.kind = "retry_job"`, retaining its owning stage and archived transcript.
Inspect `needs.archive`, `needs.reason` and `needs.write_diagnosis`; then call
`run.retry_job(view["needs"]["job_retry_token"])` for one fresh attempt under the
saved source, route and limits. The CLI equivalent is
`--resume-paused --retry-failed-stage --job-retry-token TOKEN`. A plain resume
keeps the pause. Stale source/configuration, a token for a different attempt,
or unresolved restoration is rejected before any model request.

A job its provider stopped (an exit without a report, a provider error, a rate limit, a
capacity failure, a locked provider database) is retried once by AutoCode itself and is never
a `retry_job` for a person. When that retry is spent, the tool was denied a directory outside
the project, or the attempt saved no original source identity, the run ends with a recorded
`could_not_finish` outcome (`view.recovery.outcome`) naming the cause. A checkpoint saved at
such a pause shows `continue`; the next plain resume retries or ends it.

A person can change only the total time/accounting caps of that exact stopped job with
`autocode --run-dir RUN --job-retry-token - --max-seconds SECONDS --max-cost-usd USD --no-chat`
(`AUTOCODE_JOB_RETRY_TOKEN` supplies the displayed token; either total flag may be omitted).
This standalone settings action checks the original source and captured configuration before
saving anything. It preserves usage and failed-attempt evidence, keeps the job paused and issues
a fresh retry token; it grants no retry or plan approval. Read status again and explicitly retry
with that fresh token. The old token, mixed actions, model/effort changes and other limits are
refused. Clients may use this operator action only when offered by their public status contract;
its availability as a CLI command does not authorize a client to invent a cap increase (#2156).

A job stopped by its provider's content filter, on quota, or by its stage time limit also carries
`needs.route` (the shape of the `answer` need's `route`: `question_id`, `role`,
`job`, `current_model`, `engine`, `cause`, `stopped_model`, and `candidates` for a
refusal). The same model is likely to refuse again, so before retrying, a person
can name another model: `run.assign_model(role, model)` answers
`--answer route-ROLE=MODEL --job-retry-token TOKEN` with the view's token. The spec-first acceptance-test
writer uses its own
`route-acceptance_tester` question; an explicit answer changes only that saved
writer route, leaving the later Tester (`tester`) and Completion Reviewer unchanged.
A retained acceptance-writer timeout without a saved question is projected only
from its matching archived timed-out attempt, source identity and launch configuration.
This read changes no evidence and grants no retry authority. A model the
launch would refuse, or the refused model itself, raises and changes nothing. An
accepted model is saved as a `route_assignment` and the need comes back with a new
`job_retry_token`; the old one is rejected. Its `route` is asked again against the new
configuration: `current_model` is the named model, and `candidates` never lists it
(answering it again is refused). Then call
`run.retry_job(view["needs"]["job_retry_token"])`. `assign_model` updates every existing
split or equals-form `--ROLE-model` in the client's options, so the retry never
passes the old model back; the CLI refuses a `--ROLE-model` change for the stopped role at this stop (it would
make the exact retry stale), unless it puts back the model the retry is bound to.
The answer carries no other setting: given with a limit or another role's model it
is refused and nothing is saved, and the CLI refuses it next to
`--resume-paused --retry-failed-stage` (the retry needs the new token). After a
refusal, output-limit or timeout stop, until a different model is named, the need's `action` is that answer
(`--answer route-ROLE=MODEL --job-retry-token TOKEN`) and the recovery card offers
no `retry_job` action for a refusal or output-limit stop, since the exact retry would replay the stopped model; the
CLI still accepts the shown token. A quota stop keeps the retry in both, for once
the quota resets. Once a model
is named, `progress.needs_you` and the recovery card's `what_happened` ask only for
the retry on it, and `action` and the card's `retry_job` carry that retry. The
same holds when the job's uncertain attempt was set aside with `--abandon-stage`:
the reason keeps the refusal or quota, the model and the provider's words. The Design Reviewer
(`architect`) and acceptance-test writer routes have no flag; only this answer moves them (an
`--investigator-model` in the options pins the stuck-stage Investigator and is left
as it is).

A missing or corrupt capture file does not prevent retry if the current source
exactly matches the identity saved before the attempt, including file modes and
Git HEAD. After manual restoration, the same token can be used; the old
`unrestored`/`write_diagnosis` fields remain historical evidence and the CLI
rechecks the full identity. It does not reconstruct an original identity from
the current checkout.

An attempt that never recorded its original identity cannot authorize an exact
retry, whether its provider, a person's stop or an abandonment ended it. Status
shows `needs.kind = "continue"`, and the next plain resume ends the run with the
recorded cause `no_source_identity`, its archive and diagnosis kept as evidence.
No automatic restart or budget reset occurs. Only an investigation's own job (the
Investigator or the repair Resolver), which its investigation restores, still
exposes `needs.kind = "recover_source"` with `action = null`.

### Saved code checkpoints

`status()["code_checkpoints"]` adds immutable source receipts for recorded,
code-changing Builder steps. A parallel batch's verified integration is one
saved step: its `milestone_id` is `null` and `members` names each milestone it
served with the files that milestone's Builder changed (`members` is `null` on
other steps). Historical step metadata without source objects
is inspectable but cannot be restored. `recorded_check` is historical, never
current proof. This interface does not silently materialize snapshots for old runs.

Use `compare_checkpoint(id)` to inspect all changed paths and a bounded textual
diff (including uncommitted additions). `restore_checkpoint(id, expected_token,
request_id)` requires that exact comparison and returns a new `TaskRun` on a new
managed branch. The original branch, staged changes, run and later work remain
intact. Restoration is supported at an explicit reconciled pause of an ordinary
build run with the same approved contract. Active workers/checks, pending
interventions, human decisions, terminal Stop, progressive contracts and other
workflow kinds refuse with an explanation; no worker is interrupted.

The new continuation is paused, with the exact plan approval, saved settings,
model routes, limits and consumed allowances preserved. All milestones require
fresh proof. Implementation/validation/completion and human artifact acceptance
are not inherited as current. Earlier finding dispositions are restored; later
open findings are marked rolled back, with complete original history retained
in `restoration-history.json` and on the original run. Explicit `resume_paused()`
uses the normal Builder/Validator/completion gates. No approval or provider call
happens during restoration. Replaying the same request reconciles its owned
candidate; changed or uncertain partial candidates are preserved and refused.

The CLI equivalent is `autocode checkpoint --workspace WORKTREE --run-dir RUN
--compare CHECKPOINT`, followed by the mutually exclusive `--restore CHECKPOINT
--expected-token TOKEN --request-id ID`. The terminal chat's `/diff` and `/undo`
use this supported interface, and `/undo` asks the person to confirm against the
comparison it shows.

Each available row also names `step`, `autocode checkpoint --step CHECKPOINT`, which shows what that
step itself changed. It is display only, like `--working`: it prints `{checkpoint_id, since,
changed_files, patch, truncated}`. It reads both sides from saved code: the step before it (`since` is
that step's id) or, for the first step, the commit it was saved on (`since` is `"start"`, limited to the
run's own scope), and never the files on disk. It carries no token and restores nothing. A finished
run's newest step still matches the files, so `compare` shows nothing there, but `step` shows its change.

Once the run has an available step or available kept code, `code_checkpoints.all_changes` (otherwise
null) names the run's whole change in the same shape, `autocode checkpoint --all`. It is display only:
it prints `{since, until, changed_files, patch, truncated, complete, note}`, the run's newest kept code
(`until` is its id) against the commit the run started from (`since` is `"start"`), limited to the
run's own scope, and never the files on disk. A file one step added and a later one removed is not
listed; a file the run's kept work removed stays listed as removed. It carries no token and restores
nothing. The agent integration returns this diff through `agent-step changes` and
MCP `autocode_changes`.

The newest kept code is everything the run keeps, whichever stage kept it (#3945, #3933): a Builder
retry after a timeout, tests the Tester retained, a combined review, the acceptance-test writer or an
edit accepted at a pause. Such work saves no new step, so at each durable save with no stage, runner
check or batch active and an approved plan, AutoCode compares the run's source with the end of its saved
code and, when they differ, saves the source as kept code, like a step: a Git commit, a hash-pinned
receipt in the run's `code-checkpoints` directory and a ref under `refs/autocode/code-checkpoints/`.
`checkpoint --all` ends there, or at the newest saved step when that is newer. For a completed run
(`TASK_COMPLETE` or `COMPLETE`) it ends at the run's delivery, the kept code when it completed; edits
made after that are not part of it, and a follow-up records its own delivery when it completes.

`complete` is true when the run's files now equal the saved code the diff ends at. When they do not
(a stage is still writing, a person edited after the run completed, or kept code could not be saved),
`note` says so: `"Ends at saved code UNTIL; changes made after it are not included."`, followed by
`" The newest kept code could not be saved: REASON"` when the newest capture failed. `note` is null
when `complete` is true.

`code_checkpoints.kept` (null before any is recorded) names that kept code: `{id, source_revision,
commit, at, available, reason}`. Its `id` is a kept capture's (`kept-…`) or, when the run's source is a
saved step itself, that step's id. `available` false means the newest kept code could not be saved,
and `reason` says why. A client reads the diff again when it changes.

While a Builder step runs, `code_checkpoints.working` (otherwise null) names one more action in the
same shape, `autocode checkpoint --working`. It is display only: it prints `{since, changed_files,
patch, truncated, compared_at}`, the files as they are now against the newest saved step (`since` is
its id) or, before any step is saved, against the checked-out commit (`since` is `"start"`), limited to
the run's own scope. It carries no token and restores nothing. The Builder may still be writing, so a
file changing during the read makes the action refuse; ask again.

Each row of `code_checkpoints` that still has verified source objects also
names the actions a client may take, in the same shape as a connection
(`actions` with `id`, `label` and `next_command`: an argument array following
`autocode`). A client executes only offered actions. The `compare` action is
always named on an available row. The `restore` action is named only where
restoration is currently allowed (`blocked_reason` is null); it carries
`--expected-token -`, which reads `AUTOCODE_CHECKPOINT_EXPECTED_TOKEN` and is
supplied only by a fresh `compare` of that same checkpoint (a stale token is
refused), and the `REQUEST_ID` placeholder, which the client replaces with its
own stable id for this confirmation — replaying the same id reconciles its
candidate instead of creating another. Without the run's paths the array uses
the `WORKSPACE` and `RUN_DIR` placeholders; the status view supplies the real
ones.

`status()["changes_by_criterion"]` attributes those saved steps to the approved
plan's acceptance criteria. Each criterion lists the plan milestones that cover
it, the checkpoint ids of their saved Builder steps and the union of the files
those steps changed; a parallel batch's step counts only each member's own files
toward that member's milestone. `overlapping` is true when a step outside the criterion's
milestones also changed one of those files, so the file's diff may hold other
work. `unattributed` lists steps whose milestone is not in the plan. It is
attribution, not proof: it says where to look, not that the changes satisfy the
criterion. It is `null` until a plan is approved.

`status()["dev_server"]` is the run's development server
([Development server](cli.md#development-server)): `configured` says whether the
run saved a `serve` command, `status` is `off`, `starting`, `running`, `stopped`,
`exited`, `failed` or `lost`, and `url` is set only while it is `running`.
`code_checkpoint` names the code checkpoint the server was started on and
`restarts` counts the code changes that restarted it, and `waiting` is true while
a server that exited or failed waits for the run's next code change to start
again; a client can compare
`code_checkpoint` with the latest `code_checkpoints` row to tell whether the
preview shows the newest code. The
status command inspects it on every call; a direct `run_view.view()` without that
inspection leaves it `null`. Starting and stopping the server is
`autocode serve`, not a TaskRun method, and it never changes the run.

### Conversation task provenance

Conversation attachments, including saved legacy dashboard conversations, carry a canonical
`autocode.conversation-task` envelope. The full validated handoff remains in the
task presented to workers: human and assistant messages, titles, structured drafts,
routes and receipts are retained. Only its human messages are requirement sources;
assistant suggestions and unapproved drafts do not become mandatory requirements.
Later human feedback and answers retain their existing source rules. A human can
adopt a suggested literal by requesting it in a message, feedback or answer.

Source projection requires the complete canonical envelope and valid handoff digest.
Extra instructions, altered envelopes and ordinary CLI tasks retain whole-task
source semantics. Existing saved flattened tasks are not rewritten or reinterpreted.
This format changes neither model routes nor the legacy/continuous handoff controls,
and conveys no approval to implement.
## Current verification ownership

`status()` includes additive `verification_obligation` metadata when a scheduled
clean replay is pending. It names the current obligation separately from the
saved `runner_check`, including its phase, exact preparation admission and current
native command custody. `runner_check_matches_current` tells whether the saved
check describes that same command. Status binds the current attempt, admission,
phase/owner and command hierarchy before inspecting liveness, including genuinely
live workers; it does not require a stopped result merely to display them.
An admitted or post-execution phase with no current custody borrows no earlier
command's liveness. A legacy unbound marker or unavailable
ownership remains held; status does not reconcile it, grant a retry or establish
test success. Use the displayed supported recovery action and retain interrupted
receipts separately from fresh verification.

For an admitted execution worker, `verification_obligation.returned_check` exposes
its returned command's bounded diagnostic fields: result hash, nullable exit code,
timeout/interruption flags, whether an error was recorded, supervision-error count,
and the phase/cause/error presence of its hash-bound cleanup receipt. Its `status`
is `available`, `not_returned`, or `unavailable`; other preparation operations use
null. Unbound answers expose no diagnostic fields. Command output, report text,
error text and control tokens are never included. This observation does not
reconcile the run, permit a retry or establish passing evidence.

## Pull request from a finished run

A run that worked in a worktree and branch of its own commits its checked source to that branch when
it completes. Putting the branch up for review needs no plan and no model, so it is one step,
`autocode pr --run-dir RUN --open` (`tools/autocode_pull_request.py`, owner request 2026-11-28): it
pushes the branch to the project's remote and opens a draft pull request whose body is the run's
evidence report, or, when this run already opened one, pushes the branch's newer commits to it. It reads
the run only through `--status --inspect-evidence`, and refuses, opening nothing, unless the run is
done, it worked on its own branch, the branch holds exactly the worktree's source, and that source is
what the run's validation checked: a `current` evidence report, or, after a later turn that built
nothing (a question, or the request below), a `recorded` one with `verification.freshness` current at
the revision the report names. Nothing is merged.

The status view names the step as `pull_request` for a done run on its own branch in a project whose
remote GitHub can name: `branch`, `repository`, the `url` of the pull request this run opened (null
before one), a button `label` (Open pull request, then Update pull request) and `next_command`, the
exact argument array above. A client takes it only when the person presses the button. Otherwise
`pull_request` is null.

A person can also ask in the chat. A follow-up such as "create a PR" goes to Requirements like any
message; Requirements names the job `publish` when it asks only to put the finished work up for
review. The turn then ends as a discussion Requirements answered: no Planner, Builder or review runs.
Once the turn is saved, the runner runs the same `autocode pr` step, records what it did under
`pull_request_request`, and the turn's chat result says which pull request it opened, or why none
was. A request to change the work first is planned and built as usual.

## Connections for clients

Metadata admission and uncertain cleanup are distinct internal outcomes. A check
that cannot acquire admission within its existing allowance has not started;
contention establishes nothing about another owner's health or cleanup. Core
keeps that refused runtime attempt as `PAUSED_METADATA_ADMISSION`, with saved
work and usage, no Resume offer, report repair, provider retry or new allowance.
Uncertain custody and unauthenticated worker evidence take precedence. Views
only project the recorded outcome: polling or later lock release does not retry
it, and there is no background continuation mechanism for this saved refusal.
An ordinary non-native setup refusal before run ownership keeps its existing
no-save cleanup boundary. Fresh connection requests still use normal admission;
after the contention ends they regain the usual named Check and Login offers.

Connection setup is a core interface alongside task runs. A client may read
`autocode connections list --json` before starting a task. The version-1 object
contains `connections`, each with `id`, `label`, `connection_status`, `detail`, and `actions`.
The connection new runs use without `--provider` (`AUTOCODE_PROVIDER`, then `default_provider`
in `~/.config/autocode/config.toml`, else `opencode`) also has `default: true`; it is display
only, so a client can say what a new chat runs on.
That plain marker cannot see the connected-backend choice a run makes when nothing is configured
(OpenCode missing, Claude Code signed in: the run takes Claude Code), because the listing runs no
backend command. The plain view therefore carries `new_runs: null` and the named action
`new_runs_next_command` (`["connections", "list", "--new-runs", "--json"]`). That listing runs each
backend's own login listing as the runner does, returns `new_runs` (`id`, `label`, `reason`) and moves
`default: true` to that row, so a client that takes it names the engine the run will report.
An action has `id`, `label`, and `next_command`: an argument array following
`autocode`, not shell text. Clients execute only offered actions. Listing reads
user-level provider configuration and executable availability; it never launches
models, reads credential stores, or runs backend commands. The plain view carries
`routes: null` and `routes_next_command`
(`["connections", "list", "--routes", "--json"]`).

That named action adds the route each role would use, chosen from the connected
tool's own model listing (#2057): `tool`, `routes` (each with `role`, `job`, `model`,
`tool`, `account`, `billing`, `reasoning_effort`, `origin`), the same text as
`routes_lines`, and `routes_stop` when no connected account can field a qualified
route for a role. It reads a listing and never launches a model. A client shows
`routes_lines` beside the connection; it does not choose a route itself.

`connections check --provider NAME --json` checks the backend without inference.
Its result is one connection object. `credentials_present` means the backend
reported credentials, not that every model, billing route or live task passed.
Other statuses are `not_checked`, `unavailable`, `sign_in_required`, and
`check_failed`. Status-command output and credential values are never returned.
For Claude Code, a login that a run would refuse with `PAUSED_BILLING_ROUTE` (an API key,
an `apiKeyHelper` key, or a Bedrock, Vertex or gateway route) is `sign_in_required`, and its
`detail` names that route.

`connections login --provider NAME` delegates interactive login to the backend
in a terminal, inheriting its input and output. The core resolves the offered
backend command again; the client supplies no credentials or executable. Login
does not alter a task or start inference. After login the person checks again.
A remote CLI wrapper must forward a terminal for interactive login (for example,
a container transport needs a TTY). Connections are checked in the CLI's own
execution environment, which may differ from the editor host.

Changing a client's selected backend applies to new chats. Existing task actions
use their saved provider, models and budgets. Backend-specific role overrides
must not be copied onto a different backend.

The always-present `autocode` connection advertises a `setup` action with
`next_command=["connections", "setup"]`. Execute it interactively in a terminal,
with no credential arguments or webview input. Its additional setup states are
`setup_required` and `configured`; clients must not describe
`configured` as authenticated live access. The core setup action neither chooses
a client's default backend nor launches a model. Discovery reads its nonsecret
metadata; an explicit check validates its private local credential setup. When
several API providers are configured (issue #2055), the same row instead offers
an `add` action with `next_command=["connections", "add"]`, executed the same
interactive way; it adds or rotates one provider's key without touching the
others.

## Stage choices for clients

A client may let a person choose the model and reasoning level of each stage, as one dropdown per
stage ([Choosing each stage's model](models.md#choosing-each-stages-model)).
`autocode stages list --json [--backend NAME]` returns the version-1 view: `backend`, `label`, `file`
(where the choices are kept), `options_stop` (why no model could be listed, or null) and `stages`, in
the order a task runs them. Each stage has `id`, `label`, `does` (what the stage does), `advice` (the
kind of model and level that suits it), `flag` and `effort_flag`, `default` (`model`, `effort`, and
`offered`: whether the backend offers that model), `chosen` (the saved `model` and `effort`, or null),
`options`, `set` and `reset`. Each option has `model`, `levels` and `levels_listed` (whether the
levels come from the tool's own listing), `effort_choices` (the levels a person may pick, or
`["default"]` for a model that lists none), `family`, `context`, `account`, `billing` and
`unavailable`: the reason the stage may not run that model beside the others, or null.

A client shows `label`, `does` and `advice`, lists the options, and greys out an option whose
`unavailable` is set, showing its reason. To save a choice it takes `set.next_command`, an argument
array following `autocode`, replacing `MODEL` with one of `options[].model` and `EFFORT` with one of
that option's `effort_choices`, and refuses anything else. `reset.next_command` (null until a choice
is saved) forgets the stage's choice. Both print the updated view, and a refused choice exits 2 with
the reason on stderr and saves nothing. The view launches no model and reads no credential. A new
task reads the choices when it starts; a running task keeps its own.

The view also has `models`, which models AutoCode may use on the backend at all ([Which models
AutoCode may use](models.md#which-models-autocode-may-use)): `allowed` (the person's list, in their
order, or null for every model the accounts serve), `options` (every model the accounts serve, each
with `model`, `family`, `account`, `billing`, `suggested`: the free shortlist or a model a stage runs
now, `ticked`: the saved list, or the suggestion while there is none, and `reason`: why it is or is
not suggested), `set` and `clear` (null while there is no list). A client shows the options as a
searchable tick list with `ticked` ticked; to save, it takes `set.next_command`, replacing the word
`MODELS` with `--allow MODEL` for each model the person ticked, in their order, and refuses any model
not in `options`; `clear.next_command` lets AutoCode use every model again. Both print the updated
view; a refused list exits 2 with the reason on stderr and saves nothing. Stage options, probes and
new tasks then use only the allowed models. A started run's list has `models: null`.

Stage models also offers to measure a stage's models (#3630; [Ranking your own models by
measurement](models.md#ranking-your-own-models-by-measurement)). In the list with no chat picks, each
stage that has a probe (Requirements, the Planner, the Plan Reviewer, the Builder, the Tester and the
Completion Reviewer) has `probe`;
every other stage, a chat's own list and a started run's list have `probe: null`. `probe` has `stage`,
`candidates`, `estimate`, `run` and `stop`. Each candidate has `model`, `effort` (the level it is
measured at: the stage's default level, moved to the nearest level the model offers, or null for its
own), `family`, `billing`, `ticked` (the free shortlist suggests it), `reason` (why it is or is not
suggested) and `measured` (`qualified`, `reason` and `date` from an earlier probe, or null). Only models
the stage may run beside the others are candidates. `estimate.next_command` and `run.next_command` are
argument arrays following `autocode`; a client replaces the word `MEASURE` with `--measure MODEL LEVEL`
for each candidate the person ticked, in the listed order, with that candidate's `model` and `effort`
(`default` for null), and refuses any other model. The estimate prints `{"estimate": {...}, "ran":
false}` and runs nothing; its `max_usd` (null when a ticked model has no price on record) is what the
client shows. `run.next_command` also has `CAP`, which the client replaces with that `max_usd` for the
same ticked models, read again just before it runs; pressing the run button is the person's one
approval of that spend, and nothing else starts a probe. The run pins the routes this list shows for
the stages the probe needs (the Planner's probe its Plan Reviewer, the Plan Reviewer's its Planner, the
Builder's its Planner and Tester, and Requirements for all three); the Tester's and the Completion
Reviewer's probes pin nothing, since every other stage there is a script that calls no model. `run` is
null, with `stop` saying why, when one of those has no model, or for the Tester's and the Completion
Reviewer's probes on Codex, which cannot run their scripted stages. A run prints the probe's outcome and can take a long time; the
list read afterwards shows each candidate's new `measured`.

A chat that has not started can show the stages it will run and change them for itself alone
([Changing a new chat's models](models.md#changing-a-new-chats-models)). On `list`, `autocode` also
reads explicit project stage routes (`.autocode/config.toml` and `pyproject.toml [tool.autocode]`) and
optional new-run model, reasoning-effort, `--engine`, or `--provider` flags passed after `--`,
without changing saved choices in `stages.toml`. The `list` view gives each stage `configured`
(`model`, `effort`, and `source`: `"project"` or `"settings"`, or null), `chat` (this chat's
`model` and `effort`, or null), `chat_set` and `chat_reset` (null without a pick), and a top-level
`chat` with `start_args` and `next_command`. When `single-model` fixes every stage, `chat` adds
`changeable: false` and `reason` (why per-stage overrides are disabled) and each stage's `chat_set`
is null. Otherwise, `chat_set.next_command` is the list again with this stage's
`--chat-stage ROLE MODEL EFFORT`, filled as `set` is, and the chat's other picks;
`chat_reset.next_command` is the list without this stage's pick; `chat.next_command`,
`chat_set.next_command`, and `chat_reset.next_command` preserve any trailing `--` new-run options.
Either prints the view for the chat, with `options` marked `unavailable` against the chat's own
effective routes, and a refused pick exits 2 with the reason on stderr; nothing is saved. A client
keeps the latest view per unstarted chat, reads its `chat.next_command` again just before the chat
starts, and appends that view's `chat.start_args` unchanged to the start, after the mode's
`start_args`. A pick is a typed flag: the start checks it again and its level is exact.

A started run keeps its own routes, and the status view's `stage_models` says how a person changes
them ([Changing a started run's models](models.md#changing-a-started-runs-models)): `changeable`
(true only between stages: the run is not `RUNNING` and no stage attempt or runner check is open),
`reason` (why not, in words a client shows, or null) and `next_command`, the read-only
`stages list --run-dir RUN --json` argument array. Null before the run has routes. That list is the
same version-1 view with the run's current route as each stage's `chosen` and `default`, `options`
marked `unavailable` against the run's other routes, `reset` and `file` null, and `run_dir`,
`changeable` and `reason` added. Its `set.next_command` is `--run-dir RUN --workspace WS
--stage-model ROLE MODEL EFFORT`, filled the same way; it prints a sentence rather than the view, so
a client reads the list again afterwards. A refused change exits 2 with the reason on stderr and
saves nothing.

A retained settled attempt still refuses model changes until reconciliation.
Its reason says the previous attempt still needs recovery instead of claiming a stage is working;
the end of an attempt record does not release any model-change guard.

At a pause the person requested while the approved plan is being built, the status view's
`implementation_discrepancy` lets them say where the code departs from that plan without revising it
(#3045). `offer` is null unless a report may be sent now; otherwise it has `label`, `effect` and
`next_command`, the argument array `--workspace WS --run-dir RUN --review-token TOKEN
--report-discrepancy MESSAGE` with `MESSAGE` replaced by the person's text and `TOKEN` the approved
plan's. `reports` lists every saved report (`id`, `text`, `at`, `contract_token`, `task_id`,
`milestone_id`, `source_revision`, and `current`, true while it is bound to the current plan
revision). The whole field is null when there is neither. A report keeps the plan approved and the
run paused; the Tester of that task and the Completion Reviewer read it as an allegation to check
against the approved plan when the person resumes, and it never approves, accepts, closes a finding
or changes a limit. A change to the plan itself stays `--feedback`.

## Worktrees for clients

A chat changes files either in a worktree and branch of its own or in the person's folder, and a
person should see which, and choose it for a new chat (owner request 2026-11-11). The status view's
`worktree` says where a run works: `kind` is `worktree` (its own worktree and branch), `moving`
(Requirements reads the person's folder; from the Planner on it works in its own worktree, on
`moves_to_branch` when the person chose an existing branch, else a new one), `project` (a project
AutoCode made for it) or `folder` (the person's folder itself, shared with their own edits and other
chats); `path` is where files change, `branch` the branch there (null when detached), `folder` the
person's folder, `existing_branch` whether it is a branch the person chose, and `label` and `sentence`
the words a client shows. Null before the run has a workspace.

`autocode worktrees list --workspace FOLDER --json` returns, before a new chat starts, the version-1
list: `folder`, `branch` (the folder's current branch), `default` (a place id), `places` and `active`
(the chats working in the folder or its task worktrees: not finished, archived or moved, each with
`title`, `run_dir`, `path`, `kind`, `branch`, `moves_to_branch` and `status`). Each place has `id`,
`label` and `does`. `new_branch` and `folder` have `start_args` and `warning`; `branch` has
`branches`, the local branches most recently committed first, each with `name`, `start_args` and
`unavailable` (why it is not offered, with `start_args` null): a branch checked out in a worktree,
the folder's own included, or one another chat will plan on. A folder that is not the top of a Git
checkout with a commit lists only `folder`, which works there as every chat there does; outside Git, its
`does` says which of the two a chat there gets: the folder itself, made a repository with none of the
person's files committed, or a private project, with the reason (it holds no code, holds Git checkouts,
is the home folder, or is too large). So does a
checkout where nothing is committed yet, whose branch holds only the empty first commit AutoCode
made: a worktree there would start without anything the folder holds. When that
folder is outside Git but holds Git checkouts among its children or grandchildren, a chat there works
in a new, empty private project, so `folder` has a `warning` naming those checkouts and saying to
start the chat in the one to change (#2066). A client
shows the places, preselects `default`, passes the chosen place's (or branch's) `start_args`
unchanged in place of its own placement flag, and, when that place has a `warning`, shows it and
starts only once the person confirms. It reads the list again just before the start.

The additive `controller` object is pre-start admission, not saved-run state:
`ready` (boolean), `detail` (display text), `requirements_ready` (boolean) and
`requirements_detail` (display text), and `actions` (empty when ready).
When the executing controller is inside an AutoCode task checkout, `ready` is false
for every placement. If that folder is an existing Git checkout with `HEAD`, the list
also offers the explicit `discuss` place with
`start_args: ["--in-place", "--workflow", "discuss"]`. It runs only Requirements,
with its assigned planning route in the verified read-only kernel boundary; it creates
no task worktree, launch baseline or build authority and changes no Git or source file.
A request that needs file changes stops at `PAUSED_LOCAL_REQUIREMENTS_BUILD` before
Planner, and the person must select an isolated CLI to build. `requirements_ready`
is not full-task readiness or containment approval, and a client never infers this
choice from the message. Its `select_cli` action has `label` and
`next_command: ["worktrees", "list", "--workspace", FOLDER, "--json"]`.
This is a local executable-selection capability, not an install or a run command:
the client lets the person pick an existing AutoCode executable and invokes it with
that exact read-only array, an empty CLI prefix, the folder as cwd and a bounded timeout.
It saves the executable and clears the old prefix only after the candidate reports
the same folder and `controller.ready: true`.
Cancel or a failed, unsafe, missing or malformed admission read changes no settings
and starts no run. After selection the person retries the message, so all start
choices are freshly read from the selected CLI. Missing `controller` on older cores
retains legacy placement behavior, but cannot verify a selected candidate.

## Run modes for clients

A client that starts runs may offer a choice of how much planning a new run does
before the person approves it. `autocode modes list --json` returns the
version-1 list: `schema_version`, `default` (a mode id) and `modes`, each with
`id`, `label`, `description` and `start_args`, an argument array of start flags
following the brief. A client shows the label and description and passes the
chosen mode's `start_args` unchanged when it starts a run; it never builds its
own list or adds flags to a mode. The flags apply only to the new run: a saved
run keeps the flow it started with. Listing launches nothing and reads no run.
Optional `spend_confirmation` is `"planning"` for every listed mode: start the Requirements
conversation without a spend dialog, then honor the core's review confirmation
before preparing the plan. Requirements conversation still uses the selected
model allowance. A mode with `"start"` (none today) can plan immediately, so a
client confirms at launch. Missing or unknown metadata retains confirmation at
launch for older cores.

| Mode | Start flags | What it changes |
| --- | --- | --- |
| `auto` (default, labeled "Auto") | `--joint-planning --spec-first --auto-lane` | The same Requirements conversation; AutoCode picks the lane from the Planner's first complete draft: a small plan of a clear build or bug fix that touches no `sensitive-paths` takes the fast lane, any other plan the slow lane ([auto lane](adaptive-planning.md#auto-lane)). |
| `full` (labeled "Slow lane") | `--joint-planning --spec-first --no-auto-lane` | Requirements talks with the person and confirms what it understood before the plan is prepared ([Spec-first runs](spec-first.md)). |
| `fast` ("Fast lane") | `--joint-planning --spec-first --fast-lane` | The same Requirements conversation; the Planner's first draft goes to the person without a Plan Reviewer call, and one combined review replaces the Tester and the Completion Reviewer. The person picks it; AutoCode does not size the plan to decide ([fast lane](adaptive-planning.md#fast-lane)). |
| `plan` | `--joint-planning --spec-first --plan-only` | The same Requirements conversation, Planner and Plan Reviewer, then the run ends at the accepted plan: the Builder, the Tester and the Completion Reviewer never run and nothing is changed ([Plan-only runs](#plan-only-runs)). |
| `review` ("Review only") | `--joint-planning --spec-first --review-only` | The review job on the same path as every task: Requirements, a reviewed plan the person approves, then the Builder writes the review as `review/findings.json` and the Tester and the Completion Reviewer check it. Nothing else in the project changes ([Review-only runs](#review-only-runs)). |

Every chat starts with the Requirements conversation (owner decision,
2026-10-22). The `quick` mode
(`--joint-planning --no-spec-first --adaptive-planning`), which let a clear
request skip Requirements, was removed; the `--adaptive-planning` flag itself
remains. A client still reads the list rather than assuming one mode, and a
choice it saved that the list no longer names, such as `quick`, starts the
default instead of failing.

Every mode keeps the plan approval and the Plan Reviewer, and a mode that builds
keeps the Tester and the Completion Reviewer: a mode changes how much planning
happens before approval, or whether the approved plan is built, never what counts
as done. A CLI without `modes` (exit 2 with a usage error) offers no choice; a
client then starts the full flow.

### Plan-only runs

A run started with `--plan-only` plans and reviews, then stops. The reviewed plan is
shown with the usual approval, `needs.kind` `approve_plan` bound to the displayed
token, which also carries `plan_only: true`, `label` ("Accept plan") and `effect`.
A client shows that label in place of its own approval wording and takes the same
named `--approve-goal` action. Taking it accepts the plan: the run ends
`TASK_COMPLETE` with `done` true, `progress.headline` "Plan accepted" and the plan
as `approved_contract`, and `stage_decisions` lists the Builder, the Tester and the
Completion Reviewer as skipped. Launching the run again builds nothing. Feedback
before acceptance revises the plan as in any run, and a follow-up on the accepted
plan is planned and reviewed again under the same choice. `autocode plan --export`
writes the accepted plan as a file to review or share. The flag needs joint
planning, cannot be combined with `--skip-to-build`, and is chosen when the run
starts; a saved run keeps its choice.

### Review-only runs

A run started with `--review-only` (owner decision, 2026-11-27) reviews a change and changes nothing but
its findings. It is the review job (`workflow` `review`, named by the run rather than read from the
request) on the path every task takes (#3010): Requirements, the Planner, the Plan Reviewer, the
person's approval of the displayed plan, the Builder, the Tester and the Completion Reviewer. No
retired stage runs. Every stage reads one rule: the only deliverable is `review/findings.json` in a
fixed shape (`verdict` `approve`, `requirements_unverified` or `request_changes`, `change_under_review`, and `findings` with `id`,
`severity` `blocking` or `advisory`, `file`, `lines`, `summary` and `evidence`), how to find the change
under review (a pull request the request names, a branch, a commit range, a patch file or the
uncommitted change), and that every blocking finding is confirmed by the Tester from its evidence.

For an origin pull request, the runner reads the recorded base and head commits. At intake and on
follow-up it fetches missing objects by exact ID from origin without moving refs, checking out files
or overwriting `FETCH_HEAD`. If an object remains unavailable, the corresponding project snapshot
records the gap. Never infer the missing proposal from the checked-out branch.

The review stages share `review_scope`, an index of the recorded description, linked issue headings
and omitted spans. Each stage reads the original sources alongside that index. The plan and independent
checks cover issue reproductions, individual regression cases, tool versions and actual inputs,
affected consumers and documented limitations. Requirements reads the review scope and relevant
project files first. When its first reply reaches the exploration limit, the report repair receives
the same list of files read that citation validation uses. A file listing alone cannot support a citation.
With both revisions recorded, `review_context_diff` gives the Planner and subsequent stages a Git
command with wider context for finding existing tests next to new ones.
The plan identifies relevant existing cases by name. The review checks each on both revisions
and measures the conditions each consumer check depends on. A command can exit successfully while skipping
an ignored scratch directory. The reviewer checks the processed files before crediting the result.
The review compares recursive checks with explicit tracked files. Cached test dependencies needed
inside a private temporary directory are staged in scratch and independently verified.
The review records individual commitments in `parts` and deferred work in `remaining_work`.

For a single identified PR, Requirements records a `review_inventory` before the Planner drafts
criteria. It classifies the description and individual inline subjects, so two tool claims in a
paragraph can be checked separately. It also names additional examples from the diff, the values
to trace for every example, the consumers and conditions that need independent checks, and
agreed follow-ups from linked issues and discussion.

`review_scope.evidence_cases` carries these minimum cases and fields through plan revisions.
They cover the numbered description blocks, linked issues, truncated spans and four ways to
exercise affected consumers. Check a nondefault configuration, another execution context,
the path with the feature disabled and the effects of the operation itself. A case that cannot
apply needs a reason grounded in the source. The Planner adds the individual examples,
output segments, intermediate values and measurements that the change requires. The Plan
Reviewer checks the list for omissions against the original sources and diff.

Record the attributes of each issue reproduction on both revisions alongside its output. Compare
side effects with and without the operation. For numbered claims, tools and examples, `part` points
to a distinct entry in `parts` in source order and `judgment` matches that entry. An unsettled claim
uses the same explicit gap for both. A deferred subject points to its entry in `remaining_work`.
These references start at 1. Approved reviews keep their frozen cases and fields.

For multiline checks, pass a literal script directly to the interpreter or use a quoted here-document.
AutoCode preserves literal standard input for replay and checks literal arguments against the receipt.
It never reads a mutable script to reconstruct a command. With the event log available, `report-check`
can flag a capture that needs repeating before the Tester gives up its tools.

Each criterion lists its groups in `review_evidence`. For example, a group with
`"cases": ["empty", "compressed"]` and `"fields": ["size", "offset"]` requires four values.
The approval view shows these groups. The Builder records the actual values under
`observations` in `review/findings.json`. A partial example follows.

```json
{
  "observations": {
    "empty": {"size": 0, "offset": 0},
    "compressed": {"size": 42, "offset": {"unverified": 1}}
  },
  "unverified": ["The decoder did not expose the compressed offset."]
}
```

References count from one. An explained gap withholds approval, and a confirmed blocker
still takes precedence. A truncated span's `gap` must reference an explanation. A missing
case or value goes back to the Builder with the other omissions in one bounded repair.
`report-check` checks the draft plan and the Builder's file against the same requirements
before submission. Completion requires the exact file admitted for this plan and turn.
These checks establish coverage. The Tester still independently verifies the measurements.
An older approved plan without groups keeps its original checks.

A dropped Tester stream can use the existing single retry after completed tools only when the
runner verifies the original read-only sandbox and verification copy again. The launch binding,
unchanged source and index, stopped processes, and dropped-stream checks still apply. The runner
retains charges and the failed attempt. No partial answer earns credit.

When a fixed Builder route and its explicitly selected final attempt use the same model, a new
failure can use that last attempt on the saved route. Repeating the same failed experiment cannot.
This keeps the existing attempt limit, independent verification and account restrictions.

The rule also covers a proposal (2026-12-04): an issue, a design document or a plan that says what to
build is judged by what it commits to against the repository as it is now; comments on it are context, so
a comment naming a concern does not settle it and an earlier review's verdict decides nothing. A blocking
finding on a proposal is one that must be settled before anyone builds it (a premise the repository or
its cited evidence contradicts, a goal its own steps cannot reach, a step that breaks an invariant, a
gate that cannot show what it claims), so a proposal is not approved for want of a merge to block. For a
change or a proposal, each claim a command can settle (a count, a size, a dependency, a benchmark figure,
a budget) is measured in a scratch copy rather than hedged, a proposal's own targets included, by
measuring the parts its steps keep or reuse, the findings are ordered most consequential first, and the
plan's criteria ask for what the review concludes, never a list of the proposal's headings to mention. A
proposal's report also holds `parts`: one row for every part it commits to (each section, step, removal,
target and gate) with its `judgment` (`holds`, `needs change` or `blocks`), the findings that settle it
and why, judged against the interfaces, clients and recorded decisions the repository relies on as well
as its own claims; a part no row judges was not reviewed. Before, a review of an architecture issue
(#4549) marked all nine findings advisory and approved it without measuring the size target it doubted, a
rerun read the earlier review posted on the issue as settling its concerns, and the next went deep on
seven points while skipping whole sections of the proposal.

Before the first Builder attempt the runner saves the workspace as a Git object, uncommitted changes
included. A Builder attempt that changes any file outside `review/` has that file put back from it and
goes again at once, its findings kept, and its next prompt names the files; after two such attempts
under one plan the next is rejected through the ordinary invalid-output path, where the Investigator
takes it. Completion is refused while the turn has changed a file outside `review/`. The finished
chat's result is the verdict, the counts and each blocking finding by file and line. Short `origin`
issue and pull-request references in the brief (`#N`, `issue N`, `PR N`, `OWNER/REPO#N`) are resolved to
their canonical GitHub URLs so `linked_issues` loads their text while keeping the request framed as a
review. The flag needs joint planning, cannot be combined with another `--workflow`, `--plan-only`,
`--skip-to-build`, `--fast-lane` or `--review-routing combined`, and
is chosen when the run starts; a saved run keeps its choice, so acting on the findings is a new chat.
A review-only run started with `--build-in-worktree` (a new chat's default place) works in the folder
it was started in instead of moving to a worktree, since a worktree starts from the committed HEAD,
without the uncommitted change it is often asked to review, and the run writes nothing there but its
findings; with `--worktree-branch NAME` it reviews that branch in its worktree. The status view's
`worktree` says where it works.

### Automatic routes for new runs

New runs automatically select qualified models from the chosen tool's connected
accounts, preferring subscriptions and preserving independent checking. No per-role
model flags are needed, including with `TaskRun.start(workspace, brief)`.
Explicit model, effort and tool overrides win; saved runs keep their choices.
`--no-auto-select` retains fixed defaults; conversation creation accepts both selection
switches too. `--auto-select` requires selection to
succeed instead of falling back when discovery or an independent checker is unavailable.
See [automatic model selection](models.md#choosing-models-automatically) for discovery,
reasoning levels, bounded preflight, recovery and the read-only selection preview.

### Repeated permission handoffs

`PAUSED_PERMISSION_LOOP` stops a fourth permission handoff after three authenticated
material decisions at the same task, contract, source and validation result. Changed
wording, report paths, elapsed time, budget settings and previous answers do not renew
that allowance. This is a conservative bound on unchanged work, not a semantic claim
that every question has identical wording or intent. Actual source, contract or
validation progress admits new decisions; corrective `--feedback` can establish a new
scope. No prior permission or completion gate is silently bypassed.

The public `needs` includes `permission_decisions`, `permission_decision_limit`, the
saved blocker reason, and a named feedback action. Plain resume remains held without
another provider call. All earlier requests, answers and usage remain retained.

### Authentication during an exact job retry

A retained workflow job that failed provider authentication offers the same token-bound
model answer as other model-related job failures: inspect `view.needs.route`, call
`TaskRun.assign_model(role, model, job_retry_token=token)`, and then use the newly
issued `view.needs.job_retry_token` with `TaskRun.retry_job`. The model answer launches
nothing and preserves effort, other roles, limits and recorded usage. Alternatively,
repair the existing provider login and retry that exact job unchanged.

If billing or authentication preflight blocks an authorized job retry before the job
launches, the public view retains that exact job's retry and model-choice actions.
It does not offer an ordinary Resume that would discard the job's retry boundary.
An old token, consumed authorization, different next stage or active attempt cannot
revive a previous failed job. No automatic provider substitution or credential copy
is performed.

### Model choice after a stopped job timeout

A fully stopped workflow job that exceeded its stage limit can name another model through the
same exact job-token answer. `needs.route.cause` is `timeout`; choosing a model changes only that
job's model, rotates its retry token and launches nothing. It preserves other roles (including a
bug Investigator's Plan Reviewer), effort, limits, usage and the archived attempt. A same-model
exact retry is still accepted, but can time out again; no model or time-limit change is automatic.

When the stopped model declares a lighter reasoning variant than the one the job launched at
(the tool's listing, or a level a preflight probe passed), the question offers that variant first
(#1902): `needs.route.lower_effort` is `{model, from, to, answer}`, `needs.route.candidates` is
`[answer]`, and `next_command` is that answer, `--answer route-ROLE=MODEL@LEVEL --job-retry-token -`.
This covers the deadline and the Investigator's exploration-budget stop alike. The answer form
`MODEL@LEVEL` names the effort with the model; a level the model does not declare is refused and
changes nothing, and with no listing the launch's own check decides. The named level is saved as
the person's, bound into the rotated retry token, and the retry launches at it. A model without a
lower declared variant gets the question as before.

A saved bug-Investigator timeout without a route question can expose one only when the archived
rejected, timed-out attempt matches its source capture, launch route, configuration and archive.
An active/uncertain attempt or a mismatch cannot gain that model action. The answer then rechecks
source and configuration before it is saved, and the explicit retry checks the newly bound token.

### Explicit review intake and result freshness (#2113, #2167)

A new chat explicitly started with `--workflow review` goes directly to its
Reviewer; it does not gather build requirements or request implementation-plan
approval. Unpinned chat intake and build approvals are unchanged. Only the
review's Validator route is due for model preflight; a saved unused Builder route
is not probed. Probe receipts still bind to the exact tool, model and effort.

For completed reviews, `view.evidence.workflow_result` preserves the recorded
outcome, summary, report path and digest. New reviews also record `source_revision`
after the core writes its report. Status exposes a separate `view.review_result`
inspection with `freshness` (`current`,
`stale_or_unverified`, or `unknown`) and `reasons` after comparing that binding
and report digest with the current workspace. Old reviews without a source
binding remain unknown; status does not upgrade them or rerun a model. A review
outcome is not build-delivery acceptance. The authenticated
`evidence.workflow_result` stays unchanged by read-time inspection. The terminal renders these public
review facts in its header, Review result panel and `/details`.

### Original-test command recovery

At an idle validation pause, the core can name `--resume-paused --revise-protected-tests @approved-suite` when an approved empty package-marker deletion stranded the original root unittest collector for nested repositories. The `needs.reason` displays both exact commands and the retained original-test guarantee; clients take only that named action after confirmation. This revises only the suite command, capturing the same sealed original files from their archive, never the current modified tests. The old binding and explicit user event remain. The proposal starts from a unique approved, unfiltered pytest collector covering every original path. If restoring the sealed empty root marker would collide with an empty nested test package, the explicit offer moves the joint `tests` root first and adds `--import-mode=importlib`; it displays this exact change for confirmation and retains both markers. Executable nested package setup cannot trigger this correction. Active, uncertain, unapproved, filtered or ambiguous cases offer no correction. Fresh original-test replay and independent validation remain required.

#### Conversational coordinated plan approval

At a complete coordinated plan gate, `coordinate status` adds an approval `basis`
that identifies the same task, source scope and complete plans independently of
coordinator bookkeeping revisions. `conversation.gate` carries the current
approval token and, only after interpretation of the latest unchanged packet, a
`decision` with `message_id` and `intent: confirm`. Its named message action includes
`--plan-token`; clients send every typed reply through that action. Exact retries
retain the same receipt and original plan snapshot.

The source run uses its saved Plan Reviewer route for this bounded conversation.
Questions and declines preserve the packet; changes retain the original text and
return affected work through normal review. A joint-only correction is carried to
the new joint plan. Interpretation consumes ordinary time and monetary accounting,
but is not another full draft-review round. Clients reread the current gate and
execute only its separately named exact approval action. Any changed task scope,
member plan, joint plan, publication terms or newer message withdraws confirmation.
