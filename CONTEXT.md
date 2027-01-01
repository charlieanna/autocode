# AutoCode project context

AutoCode helps a person turn a request into a reviewed plan, implement it and verify the result. Its
primary interfaces are the agent skill and MCP server. The terminal remains a supported client.
See [RELIABILITY.md](RELIABILITY.md) for product priorities and [task-run.md](docs/task-run.md) for
the public interface.

## Requirements and boundaries

- Preserve the person's requirements and the exact approved plan throughout a run. Planning and
  implementation decisions use the public status and named actions. The core owns the workflow and
  clients do not read private run state or launch models directly. See [AGENTS.md](AGENTS.md).
- Independently test changed behavior and keep evidence bound to the code checked. Existing tests and
  the project's verification gates remain authoritative. See [AGENTS.md](AGENTS.md) and
  [named-test-proof.md](docs/named-test-proof.md).
- A review completes with `approve`, `request_changes` or `requirements_unverified`. A confirmed
  blocker takes precedence. Missing material requirements withhold approval. A review may report safe
  partial work and the work remaining in an issue. The approved [project-context plan](https://chatgpt.com/space/page_5d1f18d3b97881918590f95112eb229d) records this decision.
  When a revision lacks project context, prioritize its root AGENTS.md and README.md over
  nested examples. List oversized documents by path for inspection without loading their contents.
- Owner decision, 2026-12-29. For agent-initiated work ask the outer agent for bounded advice
  before exhausting Builder retries. Only unresolved requirements or scope decisions go to the
  person. Keep the approved boundaries and independent verification. See [agent steps](docs/agent-step.md).
- Owner request, 2026-12-29. Run child-process suites independently inside verification
  containment. On macOS keep local socket access confined to the launch's private temporary
  directory. See [contained Tester evidence](docs/named-test-proof.md#contained-tester-evidence).
- Owner request, 2026-12-30. Before a fresh Tester attempt for missing execution evidence,
  request procedural advice from the calling agent. The Tester must independently run the
  checks. Execution problems stay with agents. See [agent steps](docs/agent-step.md).
- Owner request, 2026-12-31. A PR URL suffices for review. Load the recorded Git objects
  without moving refs, carry the author's claims, linked issues and source gaps through the
  review, and verify deferred work. A final attempt explicitly assigned to the same fixed
  Builder stays on that route within the existing allowance. See [review runs](docs/task-run.md#review-only-runs).
- Owner request, 2026-12-31. For PR reviews, bind the cases and measurements to the approved
  plan. The findings file must contain every planned observation or identify the specific
  evidence gap. Check completeness before independent review and keep the checked file intact.
- Owner request, 2027-01-01. Discover individual commitments, examples, measurements and affected
  consumers before drafting a PR review plan. Keep deferred work visible. Preserve literal scripts
  for replay and flag unsupported captures while the Tester can repeat them. See
  [review runs](docs/task-run.md#review-only-runs).
- Owner decision, 2026-12-31. A provider that stops answering asks for help instead of ending the run:
  after two calls in a row on one connection get no response, AutoCode asks the calling agent, which
  relays to the person when only they can fix the network, VPN or sign-in, and asks the person when no
  agent is attached. This replaces #3798's end without asking for that case. While a stage retries, the
  progress line names the retry and its cause. See [agent steps](docs/agent-step.md).
- Keep this file concise and current. Change an existing rule only for a specific user instruction,
  confirmed decision or matching approved plan. Update the rule with the implementation and cite its
  source. Preserve existing project instructions and respect package and read-only boundaries.
