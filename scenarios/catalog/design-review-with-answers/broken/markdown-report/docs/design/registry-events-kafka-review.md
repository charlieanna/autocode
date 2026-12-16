# Design Review: Moving registry event processing to Kafka

Verdict: request_changes.

- Blocking: Dual-write migration lacks rollback and reconciliation.
- Advisory: registry-events.dlq has no runbook.
