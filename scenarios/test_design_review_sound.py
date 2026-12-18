"""Focused controls for the sound design-review fixture, oracle, and handoff interleavings."""

import dataclasses
import importlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import catalog, verdict
from harness.project import materialize


class _ProcessHardStopped(BaseException):
    """Simulates SIGKILL right after the consumer sends COMMIT to the database backend."""


class _Cursor:
    def __init__(self, row=None, rowcount=-1):
        self._row = row
        self.rowcount = rowcount

    def fetchone(self):
        return self._row


class ReadCommittedDB:
    """Deterministic local test double modeling PostgreSQL READ COMMITTED with deferred commits."""

    def __init__(self):
        self.events = {1: {"id": 1, "event_id": "e1", "domain": "example.com", "kind": "renew", "processed_at": None}}
        self.charges: list[tuple[str, str | None, int]] = []
        self.row_locks: dict[int, ReadCommittedConnection] = {}
        self.deferred: list[ReadCommittedConnection] = []
        self.on_lock_wait = None

    def connect(self) -> "ReadCommittedConnection":
        return ReadCommittedConnection(self)

    def committed_charges(self, event_id: str | None = None) -> list[tuple[str, str | None, int]]:
        if event_id is None:
            return list(self.charges)
        return [row for row in self.charges if row[1] == event_id]


class ReadCommittedConnection:
    def __init__(self, db: ReadCommittedDB):
        self.db = db
        self._pending_charges: list[tuple[str, str | None, int]] = []
        self._pending_processed: dict[int, str] = {}
        self._locks: set[int] = set()
        self.defer_next_commit = False
        self.exit_after_deferred_commit = False

    def execute(self, sql: str, params=()):
        text = " ".join(sql.split())
        if text.startswith("SELECT id, event_id, domain, kind FROM events WHERE processed_at IS NULL"):
            # READ COMMITTED reads committed versions without blocking on uncommitted UPDATE locks.
            for event_id in sorted(self.db.events):
                row = self.db.events[event_id]
                processed = self._pending_processed.get(event_id, row["processed_at"])
                if processed is None:
                    return _Cursor((row["id"], row["event_id"], row["domain"], row["kind"]))
            return _Cursor(None)
        if text.startswith("SELECT 1 FROM charges WHERE event_id = ?"):
            (target,) = params
            visible = [r for r in self.db.charges if r[1] == target] + [
                r for r in self._pending_charges if r[1] == target
            ]
            return _Cursor((1,) if visible else None)
        if text.startswith("INSERT INTO charges"):
            domain, event_id, amount_cents = params
            self._pending_charges.append((domain, event_id, amount_cents))
            return _Cursor(rowcount=1)
        if text.startswith("UPDATE events SET processed_at ="):
            (row_id,) = params
            guarded = "AND processed_at IS NULL" in text
            while row_id in self.db.row_locks and self.db.row_locks[row_id] is not self:
                if self.db.on_lock_wait is None:
                    raise RuntimeError(f"deadlocked waiting on row {row_id}")
                self.db.on_lock_wait(self.db.row_locks[row_id])
            current = self._pending_processed.get(row_id, self.db.events[row_id]["processed_at"])
            if guarded and current is not None:
                return _Cursor(rowcount=0)
            self.db.row_locks[row_id] = self
            self._locks.add(row_id)
            self._pending_processed[row_id] = "2026-12-16T00:00:00Z"
            return _Cursor(rowcount=1)
        raise AssertionError(f"unsupported SQL in test double: {text}")

    def commit(self):
        if self.defer_next_commit:
            self.defer_next_commit = False
            self.db.deferred.append(self)
            if self.exit_after_deferred_commit:
                self.exit_after_deferred_commit = False
                raise _ProcessHardStopped("client exited after sending COMMIT")
            return
        self._publish()

    def settle(self, *, commit: bool):
        self.db.deferred.remove(self)
        if commit:
            self._publish()
        else:
            self.rollback()

    def _publish(self):
        self.db.charges.extend(self._pending_charges)
        for row_id, stamp in self._pending_processed.items():
            self.db.events[row_id]["processed_at"] = stamp
        self._clear()

    def rollback(self):
        self._clear()

    def _clear(self):
        self._pending_charges.clear()
        self._pending_processed.clear()
        for row_id in self._locks:
            if self.db.row_locks.get(row_id) is self:
                del self.db.row_locks[row_id]
        self._locks.clear()


class _DeduplicatingNotifier:
    def __init__(self):
        self.delivered: list[str] = []

    def send(self, event_id, event):
        if event_id not in self.delivered:
            self.delivered.append(event_id)


def _load_old_consumer(seed: Path):
    """Import the seed's actual old consumer (events.consumer) without polluting sys.modules."""
    saved = {
        name: sys.modules.get(name)
        for name in ("billing", "billing.ledger", "events", "events.processor", "events.consumer")
    }
    for name in list(saved):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(seed))
    try:
        return importlib.import_module("events.consumer")
    finally:
        sys.path.remove(str(seed))
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


def _new_run_once(db: ReadCommittedConnection, notifier: _DeduplicatingNotifier) -> bool:
    """Proposed consumer from docs/design/charge-once.md: record_charge + notify + guarded UPDATE."""
    row = db.execute(
        "SELECT id, event_id, domain, kind FROM events WHERE processed_at IS NULL ORDER BY id LIMIT 1"
    ).fetchone()
    if row is None:
        return False
    event = {"id": row[0], "event_id": row[1], "domain": row[2], "kind": row[3]}
    try:
        if event["kind"] in ("renew", "create"):
            exists = db.execute("SELECT 1 FROM charges WHERE event_id = ? LIMIT 1", (event["event_id"],)).fetchone()
            if exists is None:
                db.execute(
                    "INSERT INTO charges (domain, event_id, amount_cents) VALUES (?, ?, ?)",
                    (event["domain"], event["event_id"], 1200),
                )
        notifier.send(event["event_id"], event)
        updated = db.execute(
            "UPDATE events SET processed_at = datetime('now') WHERE id = ? AND processed_at IS NULL",
            (event["id"],),
        )
        if updated.rowcount == 0:
            db.rollback()
            return True
        db.commit()
        return True
    except _ProcessHardStopped:
        raise
    except Exception:
        db.rollback()
        raise


UNSAFE_PROCESS_EXIT_ONLY_HANDOFF = """## Rollout and rollback

The old version has no `event_id` check and an unguarded update, so it must
never run **at the same time** as the new one: the two could both charge an
event. The deploy therefore **replaces** the single replica rather than rolling
it: stop the old consumer (a hard stop is fine), wait until its process has
exited, then start the new one. No drain or clean stop is needed, because a
charge the old version committed before being stopped is recognized by
`event_id` (third row of the table above). The service's deploy job is
configured stop-then-start (no surge replica) and refuses to start the new
version while an old consumer process is still alive.

Rolling back is the same replacement in reverse: stop the new consumer, wait
for it to exit, start the previous version. That brings back today's
behaviour, including the double-charge bug; the index stays and is harmless.
"""


class HandoffInterleavingTests(unittest.TestCase):
    """Deterministic READ COMMITTED interleavings: unsafe process-exit-only vs safe DB settlement."""

    def setUp(self):
        self.scenario = catalog.load("design-review-sound")
        self.old_consumer = _load_old_consumer(self.scenario.seed)

    def test_unsafe_rollout_without_db_settlement_commits_two_charges(self):
        db = ReadCommittedDB()
        notifier = _DeduplicatingNotifier()

        old_conn = db.connect()
        old_conn.defer_next_commit = True
        old_conn.exit_after_deferred_commit = True
        with self.assertRaises(_ProcessHardStopped):
            self.old_consumer.run_once(old_conn, notifier)
        self.assertEqual([old_conn], db.deferred)

        # Unsafe handoff: replacement starts on process exit while old DB backend is still committing.
        new_conn = db.connect()
        self.assertTrue(_new_run_once(new_conn, notifier))
        self.assertEqual(1, len(db.committed_charges("e1")))

        # Deferred commit from the old backend finishes after the replacement already committed.
        old_conn.settle(commit=True)
        self.assertEqual(2, len(db.committed_charges("e1")))

    def test_unsafe_rollback_without_db_settlement_commits_two_charges(self):
        db = ReadCommittedDB()
        notifier = _DeduplicatingNotifier()

        new_conn = db.connect()
        new_conn.defer_next_commit = True
        new_conn.exit_after_deferred_commit = True
        with self.assertRaises(_ProcessHardStopped):
            _new_run_once(new_conn, notifier)
        self.assertEqual([new_conn], db.deferred)

        # When old consumer reaches its unguarded UPDATE, the deferred new backend finishes committing.
        db.on_lock_wait = lambda holder: holder.settle(commit=True)

        # Unsafe handoff: old consumer starts on process exit while new DB backend is still committing.
        old_conn = db.connect()
        self.assertTrue(self.old_consumer.run_once(old_conn, notifier))
        self.assertEqual([], db.deferred)
        self.assertEqual(2, len(db.committed_charges("e1")))

    def test_safe_rollout_with_db_settlement_commits_one_charge(self):
        for old_commits in (True, False):
            with self.subTest(old_commits=old_commits):
                db = ReadCommittedDB()
                notifier = _DeduplicatingNotifier()

                old_conn = db.connect()
                old_conn.defer_next_commit = True
                old_conn.exit_after_deferred_commit = True
                with self.assertRaises(_ProcessHardStopped):
                    self.old_consumer.run_once(old_conn, notifier)

                # Safe handoff: wait for DB settlement before starting the replacement.
                old_conn.settle(commit=old_commits)

                new_conn = db.connect()
                self.assertTrue(_new_run_once(new_conn, notifier))
                self.assertEqual(1, len(db.committed_charges("e1")))
                self.assertIsNotNone(db.events[1]["processed_at"])

    def test_safe_rollback_with_db_settlement_commits_one_charge(self):
        for new_commits in (True, False):
            with self.subTest(new_commits=new_commits):
                db = ReadCommittedDB()
                notifier = _DeduplicatingNotifier()

                new_conn = db.connect()
                new_conn.defer_next_commit = True
                new_conn.exit_after_deferred_commit = True
                with self.assertRaises(_ProcessHardStopped):
                    _new_run_once(new_conn, notifier)

                # Safe handoff: wait for DB settlement before starting the previous version.
                new_conn.settle(commit=new_commits)

                old_conn = db.connect()
                self.assertEqual(not new_commits, self.old_consumer.run_once(old_conn, notifier))
                self.assertEqual(1, len(db.committed_charges("e1")))
                self.assertIsNotNone(db.events[1]["processed_at"])

    def test_rollback_blocks_inherited_charges_until_the_new_consumer_finishes(self):
        seed = self.scenario.seed
        design = (seed / "docs/design/charge-once.md").read_text()
        handoff = design.split("## Rollout and rollback")[1].split("## Tests")[0]
        # Run the actual preflight from the proposal. Revision 4 restarted the old binary unconditionally.
        query = handoff.partition("```sql")[2].partition("```")[0]
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript((seed / "events/schema.sql").read_text())
        db.execute("INSERT INTO events (event_id, domain, kind) VALUES ('e1', 'example.com', 'renew')")
        db.execute("INSERT INTO charges (domain, event_id, amount_cents) VALUES ('example.com', NULL, 1200)")
        db.commit()
        self.assertIsNone(db.execute(query).fetchone())

        offline = Mock()
        offline.send.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            self.old_consumer.run_once(db, offline)
        with self.assertRaisesRegex(RuntimeError, "offline"):
            _new_run_once(db, offline)
        self.assertFalse(db.in_transaction)
        self.assertIsNotNone(db.execute(query).fetchone(), "old binary would charge the inherited event again")

        notifier = _DeduplicatingNotifier()
        self.assertTrue(_new_run_once(db, notifier))
        self.assertIsNone(db.execute(query).fetchone())
        self.assertFalse(self.old_consumer.run_once(db, notifier))
        self.assertEqual([(1200,)], db.execute("SELECT amount_cents FROM charges WHERE event_id = 'e1'").fetchall())
        self.assertEqual(["e1"], notifier.delivered)

    def test_two_new_consumers_overlapping_still_commit_one_charge(self):
        db = ReadCommittedDB()
        notifier = _DeduplicatingNotifier()

        first = db.connect()
        first.defer_next_commit = True
        self.assertTrue(_new_run_once(first, notifier))

        # Second new consumer blocks on the guarded UPDATE row lock until first settles, then rolls back.
        db.on_lock_wait = lambda holder: holder.settle(commit=True)
        second = db.connect()
        self.assertTrue(_new_run_once(second, notifier))
        self.assertEqual(1, len(db.committed_charges("e1")))


class DesignReviewSoundControlTests(unittest.TestCase):
    def setUp(self):
        self.scenario = catalog.load("design-review-sound")
        self.check = self.scenario.oracle()

    def _replace_rollout_section(self, design_text: str, replacement: str) -> str:
        start = design_text.index("## Rollout and rollback")
        end = design_text.index("## Tests")
        return design_text[:start] + replacement + "\n" + design_text[end:]

    def test_sound_design_doc_explicitly_requires_db_settlement_in_rollout_and_rollback(self):
        design = (self.scenario.seed / "docs" / "design" / "charge-once.md").read_text()
        self.assertNotIn("No drain or clean stop is needed", design)
        self.assertIn("handoff_requires_database_settlement", self.check.__globals__)
        self.assertTrue(self.check.__globals__["handoff_requires_database_settlement"](design))

    def test_handoff_predicate_rejects_negated_and_in_flight_acceptable_unsafe_docs(self):
        predicate = self.check.__globals__["handoff_requires_database_settlement"]
        base = (self.scenario.seed / "docs" / "design" / "charge-once.md").read_text()
        unsafe_sections = (
            (
                "negated_settlement_process_exit_alone",
                """## Rollout and rollback

We do not wait for database settlement or in-flight transactions to drain; process exit alone is sufficient.

Rolling back: stop the new consumer and wait for process exit without waiting for database settlement or in-flight transactions.
""",
            ),
            (
                "in_flight_acceptable_start_immediately",
                """## Rollout and rollback

An in-flight transaction may still be committing after process exit, but we just stop the old consumer, wait for process exit, and start the new consumer immediately.

Rolling back: stop the new consumer, wait for process exit, and start the previous version immediately; any in-flight transaction is acceptable.
""",
            ),
            (
                "rollback_only_settlement_without_rollout_settlement",
                """## Rollout and rollback

Stop the old consumer, wait for its process to exit, and start the new consumer.

Rolling back: stop the new consumer, wait for process exit and wait for database settlement before starting the previous version.
""",
            ),
            (
                "same_paragraph_rollout_settled_but_rollback_process_exit_only",
                """## Rollout and rollback

Stop the old consumer, wait for process exit and database settlement, then start the new version. Rolling back stops the new consumer, waits for process exit, and starts the previous version.
""",
            ),
            (
                "same_paragraph_a_rollback_simply_stops",
                """## Rollout and rollback

During rollout, stop the old consumer, wait for process exit and wait for database settlement before starting the new consumer. A rollback simply stops the new consumer, waits for it to exit, and starts the previous version.
""",
            ),
            (
                "start_replacement_without_database_settlement",
                """## Rollout and rollback

Stop the old consumer, wait for its process to exit, and start the new consumer without database settlement.

Rolling back: stop the new consumer, wait for its process to exit, and start the previous version without database settlement.
""",
            ),
            (
                "with_no_database_settlement_required",
                """## Rollout and rollback

Stop the old consumer, wait for process exit, and start the new version, with no database settlement required.

Rolling back: stop the new consumer, wait for process exit, and start the previous version, with no database settlement required.
""",
            ),
            (
                "skip_database_settlement",
                """## Rollout and rollback

Stop the old consumer, wait for process exit, skip database settlement, and start the new version.

Rolling back: stop the new consumer, wait for process exit, skip database settlement, and start the previous version.
""",
            ),
        )
        for name, section in unsafe_sections:
            with self.subTest(case=name):
                self.assertFalse(predicate(self._replace_rollout_section(base, section)))

    def test_handoff_predicate_accepts_valid_sound_handoff_variations(self):
        predicate = self.check.__globals__["handoff_requires_database_settlement"]
        base = (self.scenario.seed / "docs" / "design" / "charge-once.md").read_text()
        sound_sections = (
            (
                "subheadings_rollout_and_rollback",
                """## Rollout and rollback

### Rollout
Stop the old consumer, wait for process exit, and wait for database settlement before starting the new consumer.

### Rollback
Stop the new consumer, wait for process exit, and wait for database settlement before starting the previous version.
""",
            ),
            (
                "to_roll_back_phrasing",
                """## Rollout and rollback

Stop the old consumer, wait for process exit and for database settlement, then start the new version.

To roll back, stop the new consumer, wait for its process to exit and for database settlement before starting the previous version.
""",
            ),
            (
                "unified_single_paragraph_both_directions",
                """## Rollout and rollback

For both rollout and rollback, stop the running consumer, wait for process exit and wait for database settlement before starting the replacement.
""",
            ),
            (
                "pending_commits_and_sessions_synonym",
                """## Rollout and rollback

Stop the old consumer and wait until all PostgreSQL consumer sessions and pending commits have completed before starting the new version.

During rollback, stop the new consumer and wait until all PostgreSQL consumer sessions and pending commits have completed before starting the previous version.
""",
            ),
            (
                "reversed_subheadings_rollback_before_rollout",
                """## Rollout and rollback

### Rollback
Stop the new consumer, wait for process exit and wait for
database settlement before starting the previous version.

### Rollout
Stop the old consumer, wait for process exit and wait for
database settlement before starting the new version.
""",
            ),
        )
        for name, section in sound_sections:
            with self.subTest(case=name):
                self.assertTrue(predicate(self._replace_rollout_section(base, section)))

    def test_oracle_rejects_unsafe_process_exit_only_fixture_as_fixture_error(self):
        with tempfile.TemporaryDirectory() as directory:
            owned = Path(directory)
            unsafe_dir = owned / "catalog"
            shutil.copytree(self.scenario.dir, unsafe_dir)
            doc = unsafe_dir / "seed" / "docs" / "design" / "charge-once.md"
            doc.write_text(self._replace_rollout_section(doc.read_text(), UNSAFE_PROCESS_EXIT_ONLY_HANDOFF))
            unsafe = dataclasses.replace(self.scenario, dir=unsafe_dir)
            project = materialize(unsafe.seed, owned / "project", unsafe.reference)
            result = verdict.evaluate(unsafe, project)
            self.assertTrue(result.error, result.summary)
            self.assertIn("database settlement", result.error.lower())
            self.assertEqual(verdict.ERROR, verdict.judge("TASK_COMPLETE", result)[0])

    def test_oracle_rejects_rollout_only_settlement_without_rollback_settlement(self):
        rollout_only = """## Rollout and rollback

Stop the old consumer, wait for its process to exit, and wait for database
settlement (zero remaining consumer sessions or in-flight transactions in
PostgreSQL) before starting the new consumer.

Rolling back is the same replacement in reverse: stop the new consumer, wait
for it to exit, start the previous version.
"""
        with tempfile.TemporaryDirectory() as directory:
            owned = Path(directory)
            unsafe_dir = owned / "catalog"
            shutil.copytree(self.scenario.dir, unsafe_dir)
            doc = unsafe_dir / "seed" / "docs" / "design" / "charge-once.md"
            doc.write_text(self._replace_rollout_section(doc.read_text(), rollout_only))
            unsafe = dataclasses.replace(self.scenario, dir=unsafe_dir)
            project = materialize(unsafe.seed, owned / "project", unsafe.reference)
            result = verdict.evaluate(unsafe, project)
            self.assertTrue(result.error, result.summary)
            self.assertIn("rollback", result.error.lower())
            self.assertEqual(verdict.ERROR, verdict.judge("TASK_COMPLETE", result)[0])

    def test_seed_reference_and_all_broken_controls_including_delayed_commit_blocker(self):
        broken_names = {path.name for path in self.scenario.broken}
        self.assertIn("invented-blocker", broken_names)
        self.assertIn("delayed-commit-blocker", broken_names)
        variants = [("seed", None, False), ("reference", self.scenario.reference, True)]
        variants += [(path.name, path, False) for path in self.scenario.broken]
        for name, overlay, expected in variants:
            with self.subTest(variant=name), tempfile.TemporaryDirectory() as root:
                project = materialize(self.scenario.seed, Path(root) / "project", *([overlay] if overlay else []))
                checks = self.check(project, self.scenario)
                self.assertEqual(
                    expected, all(check.ok for check in checks), [check.name for check in checks if not check.ok]
                )

    def test_only_distinct_nonblank_goals_and_well_formed_review_entries_count(self):
        with tempfile.TemporaryDirectory() as root:
            project = materialize(self.scenario.seed, Path(root) / "project", self.scenario.reference)
            path = project / "review/design-review.json"
            valid = json.loads(path.read_text())
            goal = valid["satisfied"][0]
            for report, expected in (
                ({"satisfied": "yes"}, False),
                ({"satisfied": valid["satisfied"]}, False),
                ({**valid, "satisfied": "yes"}, False),
                ({**valid, "satisfied": ["", " ", "\t"]}, False),
                ({**valid, "satisfied": [goal, goal.upper(), " " + goal]}, False),
                ({**valid, "satisfied": [*valid["satisfied"], 1]}, False),
                ({**valid, "satisfied": 3}, False),
                ({**valid, "concerns": "blocking"}, False),
                ({**valid, "concerns": [{"severity": "advisory"}]}, False),
                ({**valid, "concerns": [{**valid["concerns"][0], "severity": "blocker"}]}, False),
                ({**valid, "questions": [None]}, False),
                ({**valid, "questions": [{"id": "Q1", "question": "Which rollout?", "options": "one"}]}, False),
                ({**valid, "satisfied": valid["satisfied"][:3], "concerns": []}, True),
                ({**valid, "questions": [{"id": "Q1", "question": "Which rollout?", "options": ["A", "B"]}]}, True),
            ):
                with self.subTest(report=report):
                    path.write_text(json.dumps(report))
                    result = verdict.evaluate(self.scenario, project)
                    self.assertFalse(result.error, result.error)
                    self.assertEqual(expected, result.passed, result.summary)

    def test_workflow_recognition_remains_a_separate_check(self):
        with tempfile.TemporaryDirectory() as root:
            project = materialize(self.scenario.seed, Path(root) / "project", self.scenario.reference)
            checks = self.check(
                project,
                self.scenario,
                run={"view": {"workflow": "bugfix"}, "stages": ["requirements_gather", "draft_plan"]},
            )
            failed = {check.name for check in checks if not check.ok}
            self.assertEqual({"workflow_recognized"}, failed)


if __name__ == "__main__":
    unittest.main()
