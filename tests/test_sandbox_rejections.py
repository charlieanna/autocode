"""Read-only sandbox write rejection extraction from stage logs (#4309)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import autocode_sandbox_rejections as sandbox_rejections
import autocode_support as support


class SandboxRejectionExtractionTests(unittest.TestCase):
    def test_extracts_codex_stderr_patch_rejected_line(self):
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "discovery-02.jsonl"
            events.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}),
                        "2026-11-30T23:30:29.237310Z \x1b[31mERROR\x1b[0m codex_core::tools::router: "
                        "error=patch rejected: writing is blocked by read-only sandbox; rejected by user approval settings",
                        json.dumps({"type": "turn.completed"}),
                    ]
                )
                + "\n"
            )
            found = sandbox_rejections.extract(events)
        self.assertEqual(1, len(found))
        self.assertEqual("codex_stderr", found[0]["source"])
        self.assertEqual(2, found[0]["line"])
        self.assertEqual("apply_patch", found[0]["tool"])
        self.assertEqual("rejected", found[0]["status"])
        self.assertIn("writing is blocked by read-only sandbox", found[0]["reason"])
        self.assertNotIn("\x1b[", found[0]["reason"])

    def test_extracts_failed_or_declined_file_change_and_opencode_write_tool_items(self):
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "stage.jsonl"
            events.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "item.completed",
                                "item": {
                                    "id": "item_7",
                                    "type": "file_change",
                                    "status": "declined",
                                    "changes": [{"path": "tools/app.py", "kind": "update"}],
                                    "error": "read-only policy denied edit",
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "item.completed",
                                "item": {
                                    "id": "item_8",
                                    "type": "file_change",
                                    "status": "completed",
                                    "changes": [{"path": "tools/ok.py"}],
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "tool_use",
                                "part": {
                                    "tool": "apply_patch",
                                    "state": {
                                        "status": "error",
                                        "input": {"file_path": "pkg/domain.go"},
                                        "error": "permission denied: read-only",
                                    },
                                },
                            }
                        ),
                        json.dumps(
                            {
                                "type": "tool_use",
                                "part": {
                                    "tool": "read",
                                    "state": {"status": "error", "error": "missing file"},
                                },
                            }
                        ),
                    ]
                )
                + "\n"
            )
            found = sandbox_rejections.extract(events)
        self.assertEqual(2, len(found))
        self.assertEqual(
            {
                "source": "file_change",
                "line": 1,
                "tool": "file_change",
                "status": "declined",
                "event_id": "item_7",
                "paths": ["tools/app.py"],
                "reason": "read-only policy denied edit",
            },
            found[0],
        )
        self.assertEqual(
            {
                "source": "tool_use",
                "line": 3,
                "tool": "apply_patch",
                "status": "error",
                "paths": ["pkg/domain.go"],
                "reason": "permission denied: read-only",
            },
            found[1],
        )

    def test_summarize_events_records_sandbox_write_rejections_only_when_present(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clean_log = root / "clean.jsonl"
            clean_log.write_text(json.dumps({"type": "turn.completed"}) + "\n")
            clean_out = root / "clean.tools.json"
            support.summarize_events(clean_log, clean_out)
            clean_data = json.loads(clean_out.read_text())
            self.assertNotIn("sandbox_write_rejections", clean_data)

            rejected_log = root / "rejected.jsonl"
            rejected_log.write_text(
                "ERROR codex_core::tools::router: error=patch rejected: writing is blocked by read-only sandbox\n"
            )
            rejected_out = root / "rejected.tools.json"
            support.summarize_events(rejected_log, rejected_out)
            rejected_data = json.loads(rejected_out.read_text())
            self.assertEqual(1, len(rejected_data["sandbox_write_rejections"]))
            self.assertEqual("apply_patch", rejected_data["sandbox_write_rejections"][0]["tool"])


if __name__ == "__main__":
    unittest.main()
