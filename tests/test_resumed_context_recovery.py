"""A long Requirements conversation never pauses for the person on its own session's size (#4279).

Live run (csvcheck, 2026-11-29): every Requirements round resumed one Claude Code session and its
prompt carried the whole handoff again, so the session grew about 30k tokens a round. In round 13
Claude Code auto-compacted it at 384,080 tokens; AutoCode refused the compacted answer (right) and
then asked the person to abandon the stage or pick a larger model (a machinery question).

The peaks below are that run's twelve completed rounds, each the largest single request Claude Code
reported (read by ``claude_stream`` from the saved ``requirements-gather-NN.claude.jsonl``), with
the ``autocompact_state`` threshold Claude Code reported for that session (384,000).
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocode as runner
import autocode_event_metrics as event_metrics
import autocode_recovery_accounting as accounting
import autocode_recovery_dispatch as dispatch
import autocode_resumed_context_recovery as recovery
import autocode_session_rotation as rotation
import autocode_stage_recovery as stage_recovery
import autocode_support as support
from providers import claude_stream

FIXTURES = Path(__file__).resolve().parents[1] / "tools" / "fixtures"
SESSION = "61892e8c-bbbc-438a-86d8-942eb59452e2"
LIMIT = 384_000
PEAKS = (27552, 52355, 76093, 102161, 128797, 156817, 186239, 218444, 250791, 283875, 318357, 353638)
COMPACTED = {
    "type": "turn.failed",
    "error": {
        "code": "context_compacted",
        "message": "Claude Code compacted the conversation (trigger auto, pre_tokens 384080, post_tokens 26311)",
    },
    "context_window": {"limit_tokens": LIMIT, "basis": "autocompact_threshold", "peak_request_tokens": 46750},
}


def round_record(peak, *, first=False, limit=LIMIT):
    window = {"peak_request_tokens": peak}
    if limit:
        window.update(limit_tokens=limit, basis="autocompact_threshold")
    row = {
        "role": "requirements",
        "stage": "requirements_gather",
        # The person's own bound (default 1,000,000) is never reached by the cumulative input here.
        "metrics": {"provider_tokens": {"input_tokens": peak}, "context_window": window},
    }
    row["thread_id" if first else "expected_session"] = SESSION
    return row


def conversation(rounds, **kwargs):
    rows = [round_record(peak, first=index == 0, **kwargs) for index, peak in enumerate(PEAKS[:rounds])]
    return {
        "settings": {"rotation_after_input_tokens": 1_000_000},
        "sessions": {"requirements": SESSION},
        "stages": rows,
        "iteration": 1,
    }


class LongConversationRotationTests(unittest.TestCase):
    def test_the_session_is_retired_the_round_before_it_would_compact(self):
        # After round 11 the next resume is projected at 318,357 + 34,482 < 384,000: keep the session.
        self.assertIsNone(rotation.why(conversation(11), "requirements"))
        # After round 12 it is 353,638 + 35,281 = 388,919, past the threshold: round 13 starts fresh.
        state = conversation(12)
        self.assertEqual(
            {
                "reason": rotation.CONTEXT_REASON,
                "peak_request_tokens": 353638,
                "growth_tokens": 35281,
                "projected_tokens": 388919,
                "limit_tokens": LIMIT,
                "limit_basis": "autocompact_threshold",
            },
            rotation.why(state, "requirements"),
        )
        with tempfile.TemporaryDirectory() as temp:
            runner.rotate_if_needed(state, "requirements", Path(temp))
            saved = json.loads((Path(temp) / "state.json").read_text())
        self.assertNotIn("requirements", state["sessions"])
        self.assertEqual(SESSION, state["session_rotations"][0]["old_session"])
        self.assertEqual(388919, saved["session_rotations"][0]["projected_tokens"])

    def test_every_session_rotation_reader_agrees(self):
        # A report repair resuming the same thread reads the same answer as the launch rotation.
        self.assertFalse(rotation.session_reached(conversation(11), SESSION))
        self.assertTrue(rotation.session_reached(conversation(12), SESSION))
        self.assertTrue(rotation.reached(conversation(12), "requirements"))

    def test_any_role_and_any_window_follow_the_same_measurement(self):
        # Not a Requirements rule: a Builder on a 200k window that grew 60k in one resume is full past 140k.
        state = {
            "settings": {"rotation_after_input_tokens": 1_000_000},
            "sessions": {"builder": "b"},
            "stages": [
                {
                    "role": "builder",
                    "stage": "builder",
                    ("thread_id" if i == 0 else "expected_session"): "b",
                    "metrics": {"context_window": {"limit_tokens": 200_000, "peak_request_tokens": peak}},
                }
                for i, peak in enumerate((40_000, 100_000, 150_000))
            ],
        }
        self.assertEqual(210_000, rotation.why(state, "builder")["projected_tokens"])
        state["stages"][-1]["metrics"]["context_window"]["peak_request_tokens"] = 110_000
        self.assertIsNone(rotation.why(state, "builder"))  # 110k + 60k = 170k < 200k
        # One call so far: its own size is the growth a resume can add.
        single = {**state, "stages": state["stages"][:1]}
        single["stages"][0]["metrics"]["context_window"]["peak_request_tokens"] = 100_000
        self.assertEqual(200_000, rotation.why(single, "builder")["projected_tokens"])

    def test_no_reported_limit_leaves_the_persons_bound_alone(self):
        self.assertIsNone(rotation.why(conversation(12, limit=None), "requirements"))
        self.assertFalse(rotation.session_reached(conversation(12, limit=None), SESSION))
        # A limit an earlier session of the same role reported still applies to this one.
        state = conversation(12, limit=None)
        state["stages"].insert(0, {"role": "requirements", "metrics": {"context_window": {"limit_tokens": LIMIT}}})
        self.assertIsNotNone(rotation.why(state, "requirements"))

    def test_claude_codes_own_report_reaches_the_rotation(self):
        # The translator reads Claude Code's autocompact_state row and its per-request usage; the
        # metrics the runner saves carry them to the rotation bound unchanged.
        rows = [json.loads(line) for line in (FIXTURES / "claude-2.1.299-run.jsonl").read_text().splitlines() if line]
        translator = claude_stream.Translator(clock=lambda: 0.0)
        out = [event for row in rows for event in translator.feed(row)]
        end, _ = translator.finish(0)
        window = end[-1]["context_window"]
        self.assertEqual(
            {"limit_tokens": 144000, "basis": "autocompact_threshold"},
            {k: window[k] for k in window if k != "peak_request_tokens"},
        )
        self.assertGreater(window["peak_request_tokens"], 0)
        metrics = event_metrics.summarize(out + end, None, None)
        self.assertEqual(window, metrics["context_window"])
        off = claude_stream.Translator(clock=lambda: 0.0)
        off.feed({"type": "autocompact_state", "value": {"enabled": False, "effective_window": 200000, "threshold": 1}})
        self.assertEqual({"limit_tokens": 200000, "basis": "effective_window"}, off._context_window())

    def test_a_compaction_other_providers_detect_is_their_observed_limit(self):
        rows = [{"type": "turn.failed", "compaction": {"signal": "request_shrank", "from": 180_000, "to": 20_000}}]
        self.assertEqual(
            {"limit_tokens": 180_000, "basis": "observed_compaction", "peak_request_tokens": 150_000},
            event_metrics.context_window(rows, {"peak_input_tokens": 150_000}),
        )
        self.assertIsNone(event_metrics.context_window([], None))


class ResumedContextRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runtime = SimpleNamespace(
            now=lambda: "2026-11-29T10:00:00Z",
            native_calls=None,
            automatically_recover_truncated_review=mock.Mock(return_value=False),
            timeout_recovery_guard=mock.Mock(),
            count_automatic_recovery=accounting.count,
            abandon_stage=stage_recovery.abandon_stage,
            write_json=stage_recovery.records.write_json,
        )

    def state(self, *, resumed=True):
        events = self.root / "requirements-gather-13.jsonl"
        events.write_text(
            "\n".join(json.dumps(row) for row in ({"type": "thread.started", "thread_id": SESSION}, COMPACTED)) + "\n"
        )
        before = self.root / "requirements-gather-13.before.json"
        before.write_text(json.dumps({"revision": "r", "files": {}}))
        active = {
            "stage": "requirements_gather",
            "role": "requirements",
            "planning": True,
            "iteration": 1,
            "output": str(self.root / "requirements-gather-13.json"),
            "events": str(events),
            "before_ref": str(before),
            "duration_seconds": 72,
            "launch_route": {"engine": "claude", "model": "claude-sonnet-5-5"},
        }
        if resumed:
            active["expected_session"] = SESSION
        return {
            "status": "RUNNING",
            "phase": "PLANNING",
            "next_stage": "requirements_gather",
            "task": "Build python3 -m csvcheck PATH",
            "workspace": str(self.root),
            "settings": {"engine": "claude", "roles": {"requirements": {"model": "claude-sonnet-5-5"}}},
            "sessions": {"requirements": SESSION} if resumed else {},
            "stages": [],
            "active_stage": active,
        }

    def stands(self, state):
        error = support.Paused("PAUSED_CONTEXT_WINDOW", "Requirements: the provider compacted the conversation")
        return recovery.recover(self.runtime, state, self.root, self.root, error)

    def recover(self, state):
        output, log = io.StringIO(), io.StringIO()
        error = support.Paused("PAUSED_CONTEXT_WINDOW", "Requirements: the provider compacted the conversation")
        with (
            mock.patch.object(stage_recovery.source_scope, "snapshot", return_value={"revision": "r", "files": {}}),
            redirect_stdout(output),
            redirect_stderr(log),
        ):
            fired = dispatch.recover(self.runtime, state, self.root, self.root, error)
        return fired, output.getvalue() + log.getvalue()

    def test_a_compacted_resume_runs_again_fresh_and_never_asks(self):
        state = self.state()
        fired, said = self.recover(state)
        self.assertEqual("resumed_context", fired)
        saved = json.loads((self.root / "state.json").read_text())
        self.assertEqual(
            ("RUNNING", "PLANNING", "requirements_gather"), (saved["status"], saved["phase"], saved["next_stage"])
        )
        self.assertNotIn("active_stage", saved)
        self.assertEqual({}, saved["sessions"])  # the next Requirements call starts a fresh session
        rotated = saved["session_rotations"][-1]
        self.assertEqual(
            (SESSION, recovery.REASON, LIMIT), (rotated["old_session"], rotated["reason"], rotated["limit_tokens"])
        )
        # The compacted answer was never accepted: the attempt is archived as abandoned, by the runner.
        self.assertTrue(saved["stages"][-1]["abandoned"])
        self.assertEqual("runner", saved["user_events"][-1]["actor"])
        self.assertEqual(1, accounting.spent(saved))
        self.assertIn("running it again in a fresh session without asking", said)
        self.assertNotIn("--abandon-stage", said)
        self.assertNotIn("larger context window", said)

    def test_a_fresh_session_that_does_not_fit_still_asks(self):
        # Not AutoCode's history: the task or the window really is too small, so the pause stands.
        state = self.state(resumed=False)
        self.assertFalse(self.stands(state))
        self.assertIn("active_stage", state)
        self.assertNotIn("session_rotations", state)

    def test_one_fresh_start_per_session_and_none_for_retained_native_calls(self):
        state = self.state()
        state["session_rotations"] = [{"old_session": SESSION, "attempt_id": "earlier", "reason": recovery.REASON}]
        self.assertFalse(self.stands(state))
        native = self.state()
        self.runtime.native_calls = object()
        self.assertFalse(
            recovery.recover(self.runtime, native, self.root, self.root, support.Paused("PAUSED_CONTEXT_WINDOW", "x"))
        )
        self.runtime.native_calls = None
        other = self.state()
        self.assertFalse(
            recovery.recover(self.runtime, other, self.root, self.root, support.Paused("PAUSED_BUDGET", "quota"))
        )


if __name__ == "__main__":
    unittest.main()
