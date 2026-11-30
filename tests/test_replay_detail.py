"""A review handoff keeps the runner's replay bookkeeping in the context artifact, not inline."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

import autocode_context as context
import autocode_replay_detail as replay_detail

from . import test_handoff_dedup as fixtures

LOADED = [{"kind": "python_module", "name": f"module_{index}", "path": f"/usr/lib/m{index}.py"} for index in range(400)]


def bookkept(stage="review_completion"):
    """A review packet whose replayed checks carry the runner's bookkeeping, as a live run records it."""
    packet = fixtures.packet(stage)
    replay = packet["validation"]["check_replay"]
    replay["receipt_path"] = "/runs/r/check-replay/validator-01/replay.json"
    for index, row in enumerate(replay["checks"]):
        row["source_binding"] = {"command": row["command"], "observations": LOADED}
        row["supervision"] = {"boot_id": "boot", "owner": {"pid": 100 + index}, "nonce": "n" * 32}
        row["supervision_sha256"] = "s" * 64
        row["supervision_errors"] = []
        row["scheduling"] = {
            "action": "execute",
            "reason": "mandatory_approved_execution",
            "receipt": f"/runs/r/check-replay/obligations/{index}/receipt.json",
            "receipt_sha256": "r" * 64,
            "started_at": "2026-11-30T20:15:15+00:00",
        }
        row["results"] = {"passed": ["tests.test_a"], "failed": ["tests.test_b"], "skipped": []}
    replay["protected_tests"] = {
        "verdict": "PASS",
        "meaning": "Original test files unchanged; ordinary independent checks remain required.",
        "changed_tests": ["tests/test_b.py"],
        "binding_hash": "b" * 64,
        "candidate": {"files": [{"path": f"tests/test_{i}.py", "sha256": "c" * 64} for i in range(200)]},
        "original": {"files": [{"path": f"tests/test_{i}.py", "sha256": "o" * 64} for i in range(200)]},
    }
    return packet


def restore(packet, saved):
    """The replay as recorded: each moved record put back where its pointer stands, each command_ref resolved."""
    whole = copy.deepcopy(packet["validation"]["check_replay"])
    whole.pop(replay_detail.MARKER)
    for row in whole["checks"]:
        if "command_ref" in row:
            row["command"] = fixtures.resolve(packet, row.pop("command_ref"))
    for key, record in saved.items():
        target = whole["protected_tests"] if key == "protected_tests" else whole["checks"][int(key.split("/")[1])]
        self_pointer = target.pop("details_artifact")
        assert self_pointer == {"field": replay_detail.FIELD, "key": key}
        target.update(record)
    return whole


class ReplayDetailTests(unittest.TestCase):
    def test_review_handoff_moves_replay_bookkeeping_whole_into_the_artifact(self):
        for stage in replay_detail.STAGES:
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as tmp:
                original = bookkept(stage)
                before = copy.deepcopy(original)
                small, moved = context.compact(original, Path(tmp) / "state.json")
                self.assertEqual(before, original)
                self.assertIn(replay_detail.FIELD, moved)
                artifact = small["context_artifact"]
                saved = json.loads(Path(artifact["path"]).read_text())[replay_detail.FIELD]
                replay = small["validation"]["check_replay"]
                # Nothing is lost: the inline replay plus the artifact is the replay the runner recorded.
                self.assertEqual(before["validation"]["check_replay"], restore(small, saved))
                for row in replay["checks"]:
                    for key in replay_detail.CHECK_KEYS:
                        self.assertNotIn(key, row)
                    # What a reviewer judges from stays inline.
                    for key in ("exit_code", "reported_exit_code", "results", "output", "output_sha256"):
                        if key in before["validation"]["check_replay"]["checks"][0]:
                            self.assertIn(key, replay["checks"][0])
                    self.assertEqual({"action": "execute", "reason": "mandatory_approved_execution"}, row["scheduling"])
                    self.assertEqual([], row["supervision_errors"])
                self.assertEqual(
                    {
                        "verdict": "PASS",
                        "meaning": before["validation"]["check_replay"]["protected_tests"]["meaning"],
                        "changed_tests": ["tests/test_b.py"],
                        "binding_hash": "b" * 64,
                        "details_artifact": {"field": replay_detail.FIELD, "key": "protected_tests"},
                    },
                    replay["protected_tests"],
                )
                self.assertEqual(before["validation"]["check_replay"]["verdict"], replay["verdict"])
                self.assertEqual(before["validation"]["check_replay"]["receipt_path"], replay["receipt_path"])
                self.assertIn("context_artifact", replay[replay_detail.MARKER])
                self.assertLess(len(json.dumps(small)), len(json.dumps(before)) // 2)
                # Compacting the compacted packet, or the original again, gives the same packet.
                self.assertEqual(small, context.compact(original, Path(tmp) / "state.json")[0])
                self.assertEqual(small, context.compact(small, Path(tmp) / "state.json")[0])

    def test_tester_other_stages_and_packets_without_bookkeeping_stay_inline(self):
        tester = bookkept("tester")
        builder = bookkept("builder")
        plain = fixtures.packet("review_completion")
        already = bookkept()
        already["context_artifact"] = {"path": "/saved/context.json", "sha256": "a" * 64}
        malformed = bookkept()
        malformed["validation"]["check_replay"]["checks"] = ["row", None, {"exit_code": 0, "scheduling": "later"}]
        malformed["validation"]["check_replay"]["protected_tests"] = "PASS"
        for name, original in (
            ("tester", tester),
            ("builder", builder),
            ("plain", plain),
            ("already", already),
            ("malformed", malformed),
        ):
            with self.subTest(name):
                moved = {}
                result = copy.deepcopy(original)
                replay_detail.move(result, moved)
                self.assertEqual({}, moved)
                self.assertEqual(original, result)


if __name__ == "__main__":
    unittest.main()
