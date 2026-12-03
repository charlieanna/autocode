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

Measured on run 46886462989 (head `524114a`), except S6 (see below). "Real" means the step happened
over the real SSH connection on the real user manager; "simulated" names the step the fixture
produced instead.

| Case | What happened | Launches (dispatch count) | Provider dispatches | Outcome |
| --- | --- | --- | --- | --- |
| S1 build disconnect | Started over SSH; the terminal chat over `ssh -tt` was killed while the Builder was held mid-step; a fresh session read the same launch, epoch, run, worktree and attempt; released; followed to the end. All real. | start 1, approval 1 | 1 Builder, 1 Tester | `TASK_COMPLETE`, `verified_complete` |
| S2 approval disconnect | The chat over SSH was killed at plan approval; two fresh reads showed the same need, token and checkpoint and no Builder; approved through the offered action. All real. | start 1, approval 1 | 1 Builder | `TASK_COMPLETE`, one plan approval, the token shown |
| S3 lost replies | A start and an approval each lost before admission (real: the PTY session is hung up before the command runs), leaving no launch; then an approval admitted with its reply lost (simulated: the client discards the reply after the remote command ends). `worker launches` showed it with `dispatch_count` 1; repeating the same request returned that launch. | start 1, approval 1 | 1 Builder | `TASK_COMPLETE`, one plan approval |
| S4 two sessions | Session B sent feedback; the plan was revised (r2 → r4). Session A's approval of the old plan was refused ("checkpoint … stale; refresh the view") and changed nothing; A refreshed. Both then approved the current plan at once. All real. | one accepted launch for both | 1 Builder | `TASK_COMPLETE`, one plan approval (r4); B's refresh shows the result |
| S5 worker loss | The service's main process was killed (SIGKILL, simulated loss) while the Tester was held. Three fresh reads: not working, not done, same attempts, routes, approvals, `cost.cap_usd` 7 and `planning_calls.cap` 19, same checkpoint token, no new launch, source files unchanged; the view offers `continue`. | unchanged | none replayed | interrupted, inspected; resuming is #4394 |
| S5 host reboot | The disposable QEMU guest reboot (`worker-reboot.yml`, `tests/worker_reboot_guest.py`). | | | see below |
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
- **A lost durable worker ends the chat (#4394).** Inspection is right, but the offered continue
  runs the Resolver on the orphaned attempt and stops in "AutoCode cannot continue this chat", and
  until then the view labels the dead run "Working". Owned runs reconcile the same state;
  `autocode_checkpoint_reconciliation.offer` refuses durable runs.
- Once in five runs, S3's admitted approval launch never bound (`dispatching`, service gone,
  no binding) and the same request could only return that dead receipt. Not reproduced since; the
  case now prints the launch log and run state if it recurs.

## Not covered

- Real network loss between two machines: the SSH server is loopback. Connection loss is the
  client process dying, which the server sees as a closed connection.
- The agent integration (`autocode agent-step`, MCP) does not offer durable execution; a coding
  agent on the host starts owned runs (#4378 covers resuming across agent conversations).
