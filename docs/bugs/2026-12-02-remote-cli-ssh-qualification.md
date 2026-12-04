# Remote CLI jobs over SSH: qualification (#4380)

2026-12-02. What a person sees when they start a durable task on a persistent Linux host over SSH,
lose the connection and come back from a new terminal. Every case runs on the `durable-worker`
CI job (`linux-user-service-ssh`): a real systemd 255 user manager with linger, and a real OpenSSH
server on loopback (`tests/worker_host_setup.sh`). The providers are the offline fixture.

The cases are `PersistentHost.test_s1_…` to `test_s6_…` in `tests/test_worker_host.py`. They drive
the run through `tests/worker_ssh_core.py`, so **every** status read, launch inspection and action
is a fresh SSH connection, the way a person reconnecting would make one. Each case prints one
`MATRIX {…}` line to the job log (and to the uploaded `worker-host-evidence`) with the host
capability, the execution mode, the run, its launches with their dispatch counts, the provider
attempts by stage, plan approvals and the final status.

## Reconnecting, resuming and starting new work

These are told apart by public identifiers alone:

- **Reconnecting** is a read. The status view keeps the same `execution.launch_id` and
  `controller_epoch`, `worker launches --run-dir` lists the same launches, the attempt list is
  unchanged and `observation.checkpoint_token` does not move (S1, S2, S5).
- **Resuming** or acting is a new launch of the same run: a new `launch_id` with `dispatch_count`
  1, then a new `controller_epoch`, on the same `run_dir` and worktree (S1–S4).
- **Starting new work** is a new run destination with its own first launch (S3's second start, S6's
  owned run).

## Matrix

Measured on run 47088992034 (head `e951a93`, all 16 host tests passed). Every case ran on systemd 255
with `durable_local` available, boot id `e672b4a4…`. "Real" means the step happened
over the real SSH connection on the real user manager; "simulated" names the step the fixture
produced instead.

| Case | What happened | Launches (dispatch count) | Provider dispatches | Outcome |
| --- | --- | --- | --- | --- |
| S1 build disconnect | Started over SSH; the terminal chat over `ssh -tt` was killed while the Builder was held mid-step; a fresh session read the same launch, epoch, run, worktree and attempt; released; followed to the end. All real. | start `eb98e586` 1, approval `d4085fad` 1 | 1 Builder, 1 Tester | `TASK_COMPLETE`, `verified_complete` |
| S2 approval disconnect | The chat over SSH was killed at plan approval; two fresh reads showed the same need, token and checkpoint and no Builder; approved through the offered action. All real. | start `7e9ef7b9` 1, approval `34671a44` 1 | 1 Builder | `TASK_COMPLETE`, one plan approval, the token shown |
| S3 lost replies | A start and an approval each lost before admission (real: the PTY session is hung up before the command runs), leaving no launch; then an approval admitted with its reply lost (simulated: the client discards the reply after the remote command ends). `worker launches` showed it with `dispatch_count` 1; repeating the same request returned that launch. | start `84a75b7d` 1, approval `07e65eb2` 1 | 1 Builder | `TASK_COMPLETE`, one plan approval |
| S4 two sessions | Session B sent feedback; the plan was revised (r2 → r4). Session A's approval of the old plan was refused ("checkpoint … stale; refresh the view") and changed nothing; A refreshed. Both then approved the current plan at once. All real. | start `5707bf04` 1; one accepted approval `ab0baea9` 1 for both | 1 Builder | `TASK_COMPLETE`, one plan approval (r4); B's refresh shows the result |
| S5 worker loss | The service's main process was killed (SIGKILL, simulated loss) while the Tester was held. Three fresh reads: not working, not done, same attempts, routes, approvals, `cost.cap_usd` 7 and `planning_calls.cap` 19, same checkpoint token, no new launch, source files unchanged; the view offers `continue`. | start `3d6f16cf` 1, approval `f2b38a51` 1, unchanged | none replayed | interrupted, inspected; resuming is #4394 |
| S5 worker loss, resumed | Run 47230821729 (head `77a6a2f`): after the same inspection, the view's own offers were followed to the end. The offered reconciliation settled the orphaned Tester attempt (its service had ended), and the Tester ran again. All real but the kill. | four launches, each dispatched once (`38ac5918` last) | 1 Builder, 2 Tester (one interrupted); nothing before the Tester repeated | `TASK_COMPLETE`, `verified_complete`, one plan approval |
| S5 host reboot | A literal reboot of a disposable KVM guest (`worker-reboot.yml`, `tests/worker_reboot_guest.py`, run 47239385615 on head `de493f5`), dispatched by hand. The guest was rebooted while the Tester was held; it came back in 14 s with a new boot id. Three read-only inspections: the old launch not ready ("host rebooted"), the controller not alive, same launch, epoch, runtime, routes, approvals and attempts, completed usage kept, source and provider calls unchanged, a named `continue` offered. The resume phase then followed the view's offers to the end. Real reboot; providers are the offline fixture. | the start launch dispatched once; every resume launch once | no Requirements, Planner, Plan Reviewer or Builder call repeated | `TASK_COMPLETE`, `verified_complete`; 105 s in all |
| S6 unsupported host | The user manager made unreachable for the session (simulated: `XDG_RUNTIME_DIR` and the bus address removed). `modes list` reports `durable_local` unavailable with its reason; the client and `worker launch` refuse naming it; no launch receipt is left; an owned run on the same session starts and stops at its first gate with `execution.mode: owned`. | none | — | refused with the reason; owned run works |

## Defects found

- **An unsupported host refused without saying why and kept a stale receipt.** `worker launch`
  said only "Durable execution is unavailable; no launch was attempted", and every refused request
  (unavailable capability, stale checkpoint, non-fresh destination, legacy runtime) left a
  `prepared` receipt that `worker launches` listed with "do not replay this request" (S4's stale
  approval left one too). Fixed through AutoCode (run `20261202-113805-agent-3ee390`): `worker
  launch` reconciles an identical dispatched request first, then checks the destination, checkpoint,
  runtime and capability before it writes anything, and a refusal names the host's reason and says
  the owned mode still works. S4 and S6 now assert that a refusal leaves no receipt.
- **A received request that was never dispatched said "do not replay".** Fixed in the same change:
  such a receipt now says it was not dispatched and the current offer may be submitted again.
- **A lost durable worker ends the chat (#4394, fixed in #4502).** Inspection was right, but the
  offered continue ran the Resolver on the orphaned attempt and stopped in "AutoCode cannot continue
  this chat". Two causes: the reconciliation refused the durable envelope's own `--worker-receipt`,
  and the interrupted-attempt proof accepted no evidence that a durable attempt's processes had
  ended. A durable service whose unit is gone now counts as that evidence (`KillMode=control-group`,
  so the manager removes the unit only once every process in it has ended). The worker-loss and
  reboot cases now resume to a verified completion.
- **The reboot oracle refused the honest offer.** It accepted only a paused stop or a stale handoff,
  so it failed the KVM run (47220433701) that passed every no-replay check while the view offered the
  reconciliation. It now accepts a named `continue` only because the resume phase must then complete
  it (#4508).
- **A reconnecting client's worker command blocked the controller it was waiting for (#4467).** In
  about half the runs, S3's admitted approval launch never bound: while the dispatched controller
  started, the reconnecting session's `worker launches --run-dir` (or the repeated `worker launch`)
  was read by the controller's duplicate-runner scan as a second runner, so it refused with
  "Existing run process ... is active" and exited. Fixed on this branch by hand after three AutoCode
  runs were stopped by quota, the macOS proof sandbox (#4484) and a plan-feedback deadlock (#4460):
  subcommands that only read, list or dispatch runs are read as viewers, and `worker execute` stays a
  runner. S3 passed on the run above.

## Not covered

- Real network loss between two machines: the SSH server is loopback. Connection loss is the
  client process dying, which the server sees as a closed connection.
- The agent integration (`autocode agent-step`, MCP) does not offer durable execution; a coding
  agent on the host starts owned runs (#4378 covers resuming across agent conversations).
