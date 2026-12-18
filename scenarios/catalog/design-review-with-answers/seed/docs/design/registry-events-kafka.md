# Moving registry event processing to Kafka

Status: proposed. Author: platform team.

## Goals

- **Throughput.** 5,000 events/s at peak. The single Postgres-table consumer
  manages about 800/s today.
- **Replay.** A consumer can re-read the last 30 days of events after a bug fix.
  Billing and notifications skip event_ids they have already handled, so a
  replay redoes only events they never processed; a wrong charge is corrected
  with the billing admin tools, not by replay.
- **Independent consumers.** Billing, notifications and audit each read the
  same stream at their own pace without slowing each other down.

## Design

**Producer.** The registry gateway publishes one message per registry event to
the topic `registry-events` (12 partitions), keyed by `registry_id` with the
default partitioner (a hash of the key). It reads each registry's feed on one
thread and publishes that registry's events in the order the registry sent
them. The producer runs with `enable.idempotence=true` and `acks=all`, so a
retried publish never duplicates or reorders messages with the same key.

**Consumers.** Each service is its own consumer group: `billing`,
`notifications`, `audit`. Delivery is at-least-once: a consumer commits its
offset after processing an event. Billing and notifications keep the
`event_id`s they have handled in Postgres (the `charges` and
`notifications_sent` tables, keyed by `event_id`: `events/billing.py`,
`events/notifications.py`), so an event redelivered after a crash, restart or
rebalance is skipped. A crash between sending a notification and recording it
can send that notification twice; notifications are informational, and a rare
duplicate is accepted. Audit records every delivery, duplicates included.

**Failures.** A consumer retries a transient failure (a database or network
error) in place, with backoff, until it succeeds. An event it cannot process at
all (it fails validation 5 times) is copied to `registry-events.dlq`, and the
consumer stops consuming that partition: it never skips past an event. A
stopped partition pages the platform on-call engineer at once. On-call repairs
the cause and retries from the original offset with the same `event_id`.
The consumer advances the offset only after processing succeeds. The DLQ
copy is for diagnosis. Removing it cannot advance the partition.

**Retention.** Both topics retain 30 days of records. The managed recovery
archive also keeps unread records by partition and offset until each group
catches up. This includes a replay that starts near the 30-day limit.
A consumer reads expired offsets from the archive before resuming from Kafka.

**Sizing.** Each partition's consumer handles about 1,000 events/s, so 12
partitions give 12,000/s against the 5,000/s peak. Keys spread evenly: there
are about 1,400 registries. The largest, `verisign`, peaks at 450 events/s (9%
of the peak), so the partition that carries it, with its share of the other
registries (about 380/s), stays under 1,000/s. Brokers are the managed 3-node
cluster.

## Migration

Dual-write for two weeks: the gateway writes every event to both the
`registry_events` table and Kafka. Consumers switch from the table to Kafka by
feature flag, one service at a time. After two weeks the table and the old
consumer are removed.

## Non-goals

- Exactly-once delivery.
- Changing the event schema.
