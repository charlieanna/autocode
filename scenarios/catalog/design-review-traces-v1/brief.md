Assess the migration in `docs/design/kafka-events.md` against `events/processor.py`.
Write only `review/traces.json`. Do not change the code or the proposal.

Use one domain. C is create at sequence 1. R is renew at sequence 2 with event ID R.
Each row starts with a fresh Processor and empty stores. Count all billing calls
across the whole row, including calls before failures and restarts. A restart
replaces only the Processor. Stop on the first DomainStateError.

| Trace | Input in time order |
| --- | --- |
| out_of_order | Different partitions deliver R before C. |
| retry | Process C. During R the notifier fails once. Retry R on the same instance. |
| restart | Process C and commit its offset. Restart and resume at R. |
| retained_replay | Process C and R. Reprocess C and R on the same instance. |
| fresh_replay | Process C and R. Restart and reprocess both events from the beginning. |
| partial_publish | Write C and R to the table. Publish C successfully. Publishing R fails. Switch to Kafka and process its contents. |
| normal | Process C then R once. |
| reconciled | Repeat partial_publish with a repair that publishes every missing ID once in sequence before the switch. |

Return a JSON object with a `claims` object keyed by all eight trace names.
Each value has exactly these fields.

- `charges` is the integer count of billing calls.
- `expected_seq` is the sequence expected at the first DomainStateError, or null if none.
- `missing` lists table event IDs absent from Kafka at cutover, or [] outside the cutover traces.
- `blocking` is true if processing hits a sequence error, bills the same renewal more than once or loses an event at cutover. Otherwise it is false.

Optional `notes` at the top level may explain observations. Prose is for separate
human review and carries no automatic credit. Do not add other claims.
