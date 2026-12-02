"""The backend that ran a stage, as the person chose it, in the evidence and the activity log (#4366)."""

from __future__ import annotations

import unittest

import autocode_activity_log as activity_log
import autocode_evidence_document as evidence_document
import autocode_run_view as run_view
import autocode_stage_backend as stage_backend
import autocode_stage_choices as stage_choices

# A Claude Code stage: launched through the provider-adapter route family, which is named "opencode".
CLAUDE = {
    "engine": "opencode",
    "launch_route": {"engine": "opencode", "provider": "claude", "model": "claude-opus-5-5"},
}


class StageBackendTests(unittest.TestCase):
    def test_the_backend_is_the_tool_that_ran_the_stage_not_the_route_family(self):
        self.assertEqual("claude", stage_backend.name(CLAUDE))
        self.assertEqual("Claude Code", stage_backend.label(CLAUDE))
        cases = (
            ({"engine": "codex", "launch_route": {"engine": "codex", "provider": None}}, "Codex"),
            ({"engine": "opencode", "launch_route": {"engine": "opencode"}}, "OpenCode"),
            ({"engine": "opencode", "provider": "kilocode"}, "Kilo"),
            ({"engine": "opencode", "execution_identity": {"provider": "gemini"}}, "Gemini CLI"),
            ({"engine": "opencode", "launch_route": {"provider": "agy"}}, "Antigravity CLI"),
            ({"engine": "runner"}, "runner"),
            ({}, ""),
        )
        for record, label in cases:
            with self.subTest(record=record):
                self.assertEqual(label, stage_backend.label(record))
        self.assertIs(stage_backend.LABELS, stage_choices.BACKEND_LABELS)  # one table of backend names

    def test_the_evidence_report_names_the_backend(self):
        row = {"stage": "builder", "engine": "opencode", "backend": "Claude Code", "model": "claude-opus-5-5"}
        (attempt,) = evidence_document.accounting_facts({"attempts": [row]})["attempts"]
        self.assertEqual(("opencode", "Claude Code"), (attempt["engine"], attempt["backend"]))

    def test_the_rendered_report_names_the_backend_and_an_older_report_keeps_its_engine_column(self):
        def rendered(attempt):
            view = run_view.view({"status": "TASK_COMPLETE"})
            view["usage"]["accounting"]["attempts"] = [attempt]
            value = evidence_document.build(
                view,
                run_identity="run",
                completed_at=None,
                provenance={"kind": "unknown", "basis": "unavailable", "declaration": "No declaration"},
                binding="binding",
            )
            return evidence_document.render(value)

        row = {"stage": "builder", "engine": "opencode", "model": "claude-opus-5-5"}
        now = rendered({**row, "backend": "Claude Code"})
        self.assertIn("| Job | Backend | Model |", now)
        self.assertIn("| Claude Code | claude-opus-5-5 |", now)
        before = rendered(row)  # saved before attempts named their backend: its bytes stay as they were
        self.assertIn("| Job | Engine | Model |", before)
        self.assertIn("| opencode | claude-opus-5-5 |", before)

    def test_the_activity_log_names_the_backend(self):
        started = activity_log._stage_started({**CLAUDE, "stage": "builder", "command": ["claude", "-p"]})
        self.assertEqual(("opencode", "Claude Code"), (started["engine"], started["backend"]))


if __name__ == "__main__":
    unittest.main()
