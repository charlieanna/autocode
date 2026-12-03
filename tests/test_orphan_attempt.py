"""#4442: a finished attempt that left artifacts and no record no longer blocks the next launch.

Live run 2026-12-02: a Tester report repair cut at the output cap left ``validator-report-repair-03`` with no
stage record. The next launch took attempt 03 again and paused PAUSED_UNCERTAIN_STAGE ("Existing stage artifacts
require reconciliation") with no action that could settle it.
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import autocode_artifacts as artifacts
import autocode_orphan_attempt as orphan_attempt
import autocode_process as processes
import autocode_support as support

STAGE = "tester_report_repair"
EVENTS = [
    {"type": "thread.started", "thread_id": "t"},
    {"type": "turn.failed", "usage": {"input_tokens": 1000, "output_tokens": 64000}},
]


class OrphanAttemptTests(unittest.TestCase):
    def setUp(self):
        self.run_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.run_dir, True)
        self.state = {"workspace": str(self.run_dir), "settings": {}, "stages": [], "iteration": 5}
        for attempt in (1, 2):  # two recorded repairs before the orphan
            base = artifacts.stage_base(self.run_dir, 5, STAGE, attempt)
            self.state["stages"].append({"stage": STAGE, "iteration": 5, "output": str(base) + ".json"})
        self.base = artifacts.stage_base(self.run_dir, 5, STAGE, 3)
        self.base.parent.mkdir(parents=True)
        Path(str(self.base) + ".prompt.md").write_text("repair the report\n")
        Path(str(self.base) + ".jsonl").write_text("".join(json.dumps(row) + "\n" for row in EVENTS))

    def settle(self):
        return orphan_attempt.settle(self.state, self.run_dir, 5, STAGE, 3, role="tester", route_role="tester")

    def test_the_orphan_is_recorded_archived_and_the_next_number_is_free(self):
        with self.assertRaises(support.Paused):  # the live pause, before the fix
            artifacts.reserve(self.run_dir, 5, STAGE, 3)
        originals = self.settle()
        self.assertIsNotNone(originals)
        for path in originals:
            path.unlink()
        record = self.state["stages"][-1]
        self.assertEqual(
            (STAGE, 5, "tester", True), (record["stage"], record["iteration"], record["role"], record["report_only"])
        )
        self.assertTrue(record["interrupted"] and record["abandoned"] and record["accounted"])
        self.assertIn("#4442", record["orphaned_attempt"]["reason"])
        self.assertTrue(Path(record["events"]).is_file())  # moved into the archive, with its evidence
        self.assertNotEqual(str(self.base) + ".jsonl", record["events"])
        self.assertIn("#4442", self.state["reconciliation_notes"][-1]["reason"])
        attempt = 1 + sum(r.get("stage") == STAGE and r.get("iteration") == 5 for r in self.state["stages"])
        self.assertEqual(4, attempt)
        self.assertEqual(self.base, artifacts.reserve(self.run_dir, 5, STAGE, 3))  # its stem is free again too
        artifacts.reserve(self.run_dir, 5, STAGE, attempt)

    def test_a_dead_supervised_provider_is_settled_with_its_receipt(self):
        receipt = Path(str(self.base) + ".supervision.json")
        dead = {"pid": 2**22 + 12345, "birth_identity": 1.0}
        receipt.write_text(json.dumps({"phase": "armed", "provider": dead, "keeper": dead, "processes": [dead]}))
        originals = self.settle()
        self.assertIn(receipt, originals)
        self.assertIn(str(receipt), self.state["stages"][-1]["archived_paths"])

    def test_nothing_is_settled_while_it_is_unsafe(self):
        receipt = Path(str(self.base) + ".supervision.json")
        [me] = [row for row in processes.process_table({os.getpid()}).values()]
        cases = {
            "a live provider": lambda: receipt.write_text(json.dumps({"provider": processes.identity(me)})),
            "an unreadable receipt": lambda: receipt.write_text("{"),
            "an active attempt": lambda: self.state.update(active_stage={"stage": STAGE}),
            "a record naming the files": lambda: self.state["stages"].append(
                {"stage": "builder", "iteration": 5, "events": str(self.base) + ".jsonl"}
            ),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                saved = json.loads(json.dumps(self.state))
                arrange()
                self.assertIsNone(self.settle())
                self.assertEqual(3, len([r for r in self.state["stages"] if r.get("stage") == STAGE]) + 1)
                self.assertTrue(Path(str(self.base) + ".jsonl").is_file())
                receipt.unlink(missing_ok=True)
                self.state = saved

    def test_no_artifacts_is_no_orphan(self):
        shutil.rmtree(self.base.parent)
        self.assertIsNone(self.settle())


if __name__ == "__main__":
    unittest.main()
