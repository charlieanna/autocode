"""A final message that is only a shell command (issue #512): recognized, refused and routed.

Pure rules. The behavior a person sees, a Plan Reviewer corrected or stopped through the CLI,
is in test_cmd_only_report_cli.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import Mock

import autocode_cmd_only_report as cmd_only
import autocode_failures as failures
import autocode_format_correction as format_correction
import autocode_report_source as report_source

REPORT = {"summary": "Plan reviewed", "concerns": [], "obligation_decisions": []}
SCHEMA = {
    "type": "object",
    "required": ["summary", "concerns"],
    "properties": {
        "summary": {"type": "string"},
        "concerns": {"type": "array"},
        "obligation_decisions": {"type": "array"},
    },
}


class CommandOnlyShapeTests(unittest.TestCase):
    def test_a_command_with_no_report_field_is_command_only(self):
        for value in (
            {"cmd": "ls docs/dti-11734/ && wc -l docs/*.md"},
            {"command": ["bash", "-lc", "ls docs"]},
            {"cmd": "ls", "workdir": "/repo", "timeout_ms": 1000, "yield_time_ms": 500},
        ):
            with self.subTest(value=value):
                self.assertTrue(cmd_only.is_command_only(value, SCHEMA))

    def test_a_report_or_anything_beyond_a_shell_call_is_not(self):
        for value in (
            REPORT,
            {**REPORT, "cmd": "ls"},
            {"cmd": "ls", "note": "then report"},
            {"cmd": ""},
            {"cmd": "   "},
            {"command": []},
            {"command": ["ls", 3]},
            {"cmd": 5},
            {"workdir": "/repo"},
            {},
            ["cmd", "ls"],
            "ls",
            None,
        ):
            with self.subTest(value=value):
                self.assertFalse(cmd_only.is_command_only(value, SCHEMA))

    def test_a_schema_that_declares_the_key_owns_it(self):
        schema = {"type": "object", "properties": {"command": {"type": "string"}}}
        self.assertFalse(cmd_only.is_command_only({"command": "ls"}, schema))
        self.assertTrue(cmd_only.is_command_only({"cmd": "ls"}, schema))

    def test_a_report_embedded_in_the_command_is_not_unwrapped(self):
        wrapped = {"cmd": "cat <<'EOF'\n" + json.dumps(REPORT) + "\nEOF"}
        with self.assertRaises(cmd_only.CommandOnlyReport):
            cmd_only.refuse(wrapped)

    def test_refuse_passes_a_report_through_unchanged_and_names_the_defect(self):
        with tempfile.TemporaryDirectory() as directory:
            schema = Path(directory) / "stage.schema.json"
            schema.write_text(json.dumps(SCHEMA))
            self.assertIs(REPORT, cmd_only.refuse(REPORT, str(schema)))
            with self.assertRaises(cmd_only.CommandOnlyReport) as raised:
                cmd_only.refuse({"cmd": "ls"}, str(schema))
            owned = Path(directory) / "command.schema.json"
            owned.write_text(json.dumps({"type": "object", "properties": {"command": {"type": "string"}}}))
            self.assertEqual({"command": "ls"}, cmd_only.refuse({"command": "ls"}, str(owned)))
            # A missing or unreadable schema never lets a command through.
            schema.write_text("{")
            with self.assertRaises(cmd_only.CommandOnlyReport):
                cmd_only.refuse({"cmd": "ls"}, str(schema))
            with self.assertRaises(cmd_only.CommandOnlyReport):
                cmd_only.refuse({"cmd": "ls"}, str(Path(directory) / "missing.json"))
        error = raised.exception
        self.assertIsInstance(error, RuntimeError)  # the runner's ordinary report rejection
        self.assertEqual(cmd_only.ERROR, str(error))
        self.assertTrue(cmd_only.matches(error))
        self.assertFalse(cmd_only.matches("$: missing summary"))
        # The failure ledger groups it as its own class, apart from other invalid reports.
        record = {"stage": "review_plan", "source_revision": "rev"}
        self.assertEqual("CommandOnlyReport", failures.identity(record, error)["error_class"])
        self.assertNotEqual(
            failures.key(failures.identity(record, error)),
            failures.key(failures.identity(record, RuntimeError("$: missing summary"))),
        )


class CorrectionRouteTests(unittest.TestCase):
    """The one same-session correction (autocode_format_correction) and the full repair's instruction."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.events = Path(directory.name) / "plan-challenge-01.jsonl"
        self.events.write_text(
            json.dumps({"type": "thread.started", "thread_id": "reviewer-session"})
            + "\n"
            + json.dumps({"type": "turn.completed"})
            + "\n"
        )
        self.route = {"engine": "codex", "provider": "gocode", "model": "reviewer-model", "reasoning_effort": "high"}
        self.state = {"settings": {"provider": "opencode", "roles": {"plan_reviewer": dict(self.route)}}}

    def pending(self, error=cmd_only.ERROR, **original):
        record = {
            "role": "task_planner",
            "route_role": "plan_reviewer",
            "stage": "review_plan",
            "planning": True,
            "engine": "codex",
            "supports_sessions": True,
            "events": str(self.events),
            "schema": str(self.events.with_name("stage.schema.json")),
            "launch_route": dict(self.route),
            **original,
        }
        return {"original": record, "attempts": 0, "error": error}

    def test_a_command_final_resumes_its_own_session_on_a_planning_stage(self):
        self.assertEqual("reviewer-session", format_correction.session_for(self.state, self.pending()))
        opencode = self.pending(engine="opencode", planning=False)
        self.assertEqual("reviewer-session", format_correction.session_for(self.state, opencode))

    def test_kilo_restricted_corrections_need_the_full_report_handoff(self):
        for error, planning in ((cmd_only.ERROR, True), (format_correction.FORMAT_ERROR, False)):
            for binding in ("recorded", "role", "default"):
                with self.subTest(error=error, binding=binding):
                    route = {**self.route, "engine": "opencode"}
                    self.state["settings"]["provider"] = "kilocode" if binding == "default" else "opencode"
                    route["provider"] = "kilocode" if binding == "role" else None
                    self.state["settings"]["roles"]["plan_reviewer"] = route
                    pending = self.pending(error=error, engine="opencode", planning=planning, launch_route=route)
                    if binding == "recorded":
                        pending["original"]["provider"] = "kilocode"
                    self.assertIsNone(self.correct(pending, "plan_reviewer"))
                    self.assertNotIn("correction_attempted", pending)

    def test_a_configured_kilo_connection_also_needs_the_full_report_handoff(self):
        # A TOML whose command runs kilo launches through KiloProvider (#2010), whose read-only boundary strips
        # the session, so a context-free reminder would be a wasted call there too.
        bundled = Path(format_correction.__file__).with_name("providers") / "configs" / "kilocode.toml"
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "autocode" / "providers"
            folder.mkdir(parents=True)
            text = bundled.read_text().replace('name = "kilocode"', 'name = "kilo_glm_mimo"', 1)
            (folder / "kilo_glm_mimo.toml").write_text(text)
            (folder / "plain_tool.toml").write_text(
                text.replace('"kilo", "run"', '"plain-tool", "run"', 1).replace(
                    'name = "kilo_glm_mimo"', 'name = "plain_tool"', 1
                )
            )
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home}):
                for provider, expected in (("kilo_glm_mimo", None), ("plain_tool", "reviewer-session")):
                    with self.subTest(provider=provider):
                        route = {**self.route, "engine": "opencode", "provider": provider}
                        self.state["settings"]["roles"]["plan_reviewer"] = route
                        pending = self.pending(engine="opencode", launch_route=route)
                        self.assertEqual(expected, format_correction.session_for(self.state, pending, "plan_reviewer"))

    def test_the_correction_is_targeted_and_runs_nothing(self):
        prompt = format_correction.prompt(cmd_only.ERROR)
        self.assertEqual(cmd_only.CORRECTION, prompt)
        self.assertIn("shell command", prompt)
        self.assertIn("never runs a command", prompt)
        self.assertIn("Run no more commands", prompt)
        self.assertNotIn("keep its content unchanged", prompt)  # there is no report to keep
        self.assertNotIn("CURRENT HANDOFF DATA", prompt)

    def test_any_refusal_is_corrected_in_session_where_the_correction_reads_the_stage_cache(self):
        """Claude Code's resumed correction keeps the stage's tools, so any refusal of a finished report gets it."""
        refusal = "Milestone D depends on an unknown milestone"
        command = ["python", "-I", "claude_stream.py", "--", "claude", "-p", "--tools", "Bash,Read"]
        for provider, expected in (("claude", "reviewer-session"), ("opencode", None)):
            with self.subTest(provider=provider):
                route = {**self.route, "engine": "opencode", "provider": provider}
                self.state["settings"]["roles"]["plan_reviewer"] = route
                pending = self.pending(
                    error=refusal, engine="opencode", provider=provider, launch_route=route, command=command
                )
                self.assertEqual(expected, format_correction.session_for(self.state, pending, "plan_reviewer"))
        # A report cut off or stopped by its budget gets the full repair, whose handoff carries what is missing.
        for original in ({"truncated": True}, {"first_reply_budget": True}, {"command": None}):
            with self.subTest(original=original):
                pending = self.pending(
                    error=refusal, engine="opencode", provider="claude", launch_route=route, command=command
                )
                pending["original"].update(original)
                self.assertIsNone(format_correction.session_for(self.state, pending, "plan_reviewer"))
        prompt = format_correction.prompt(refusal, refusal=True)
        self.assertIn(refusal, prompt)
        self.assertIn("complete corrected report", prompt)
        self.assertNotIn("CURRENT HANDOFF DATA", prompt)
        self.assertLessEqual(len(format_correction.prompt("x" * 20000, refusal=True).encode()), 8400)

    def test_one_correction_per_rejection_and_none_once_a_full_repair_ran(self):
        for spent in ({"correction_attempted": True}, {"attempts": 1}):
            with self.subTest(spent=spent):
                self.assertIsNone(format_correction.session_for(self.state, {**self.pending(), **spent}))

    def test_no_session_to_resume_means_the_full_repair(self):
        for original in (
            {"supports_sessions": False},
            {"engine": "custom"},
            {"launch_route": {**self.route, "model": "fallback-model"}},
        ):
            with self.subTest(original=original):
                self.assertIsNone(format_correction.session_for(self.state, self.pending(**original)))
        self.events.write_text(json.dumps({"type": "turn.completed"}) + "\n")
        self.assertIsNone(format_correction.session_for(self.state, self.pending()))

    def correct(self, pending, route_role):
        """Run execute as the runner does, the correction's route being ``route_role``; the launch kwargs, or None."""
        runtime = SimpleNamespace(
            planning=SimpleNamespace(route_for=lambda state, stage, role: route_role),
            run_role=Mock(return_value=({}, {})),
            write_json=Mock(),
            account_stage=Mock(),
            accept_repaired_report=Mock(),
        )
        self.state["pending_report_repair"] = pending
        ran = format_correction.execute(runtime, self.state, self.events.parent, self.events.parent)
        self.assertEqual(ran, runtime.run_role.called)
        return runtime.run_role.call_args.kwargs if ran else None

    def test_a_session_is_resumed_only_on_the_route_the_correction_runs_on(self):
        launch = self.correct(self.pending(), "plan_reviewer")
        self.assertEqual(("reviewer-session", "reviewer-model"), (launch["resume_session"], launch["model"]))
        # The Plan Reviewer's one-use fallback (autocode_reviewer_fallback) ran this attempt on another
        # configured role's model; the correction runs on the reviewer's own route, so it must not resume
        # that session on it: the full repair runs instead, and the correction stays unspent.
        fallback = {"engine": "opencode", "provider": "opencode", "model": "fallback-model", "reasoning_effort": "high"}
        self.state["settings"]["roles"].update(
            plan_reviewer={**fallback, "model": "reviewer-model"}, planner=dict(fallback)
        )
        pending = self.pending(engine="opencode", route_role="planner", launch_route=dict(fallback))
        self.assertIsNone(self.correct(pending, "plan_reviewer"))
        self.assertNotIn("correction_attempted", pending)

    def test_other_rejections_keep_the_existing_rules(self):
        # The serialization error stays OpenCode-only and never resumes a planning stage; other errors never resume.
        self.assertIsNone(format_correction.session_for(self.state, self.pending(error=format_correction.FORMAT_ERROR)))
        self.assertIsNone(
            format_correction.session_for(
                self.state, self.pending(error=format_correction.FORMAT_ERROR, engine="opencode")
            )
        )
        self.assertEqual(
            "reviewer-session",
            format_correction.session_for(
                self.state, self.pending(error=format_correction.FORMAT_ERROR, engine="opencode", planning=False)
            ),
        )
        self.assertIsNone(format_correction.session_for(self.state, self.pending(error="$: missing summary")))

    def contained(self, provider, **original):
        """A pending refusal whose OpenCode or Kilo stage ran in the kernel tool boundary with its own shell."""
        route = {**self.route, "engine": "opencode", "provider": provider}
        self.state["settings"]["roles"]["plan_reviewer"] = route
        fields = {
            "engine": "opencode",
            "provider": provider,
            "launch_route": route,
            "command": ["opencode", "run"],
            "tool_containment": {"tools": ["bash"], "shell": "/control/shell"},
            **original,
        }
        return self.pending(error="Milestone D depends on an unknown milestone", **fields)

    def test_a_contained_stage_gets_the_cached_correction_while_its_shell_can_be_locked(self):
        lockable = "autocode_format_correction.tool_containment.can_lock_for_report_correction"
        for provider in ("opencode", "kilocode"):
            with self.subTest(provider=provider), mock.patch(lockable, return_value=True) as check:
                pending = self.contained(provider)
                self.assertEqual(
                    "reviewer-session", format_correction.session_for(self.state, pending, "plan_reviewer")
                )
                self.assertTrue(format_correction.refusal_correction(self.state, pending["original"], "plan_reviewer"))
                check.assert_called_with(pending["original"]["tool_containment"])
        refused = {
            "its shell cannot be locked": (False, {}),
            "no recorded boundary": (True, {"tool_containment": None}),
            "native role isolation": (True, {"native_role_isolation": {"backend": "kilocode"}}),
            "uncontained tools": (True, {"uncontained_tools": True}),
            "cut off": (True, {"truncated": True}),
            "budget stopped": (True, {"first_reply_budget": True}),
        }
        for provider in ("opencode", "kilocode"):
            for name, (can_lock, original) in refused.items():
                with self.subTest(provider=provider, case=name), mock.patch(lockable, return_value=can_lock):
                    pending = self.contained(provider, **original)
                    self.assertIsNone(format_correction.session_for(self.state, pending, "plan_reviewer"))
        with mock.patch(lockable, return_value=True):
            pending = self.contained("kilocode")
            self.state["settings"]["replay_recording"] = {"path": "t.json"}
            self.assertIsNone(format_correction.session_for(self.state, pending, "plan_reviewer"))

    def test_a_configured_kilo_connection_with_a_lockable_boundary_gets_the_cached_correction(self):
        bundled = Path(format_correction.__file__).with_name("providers") / "configs" / "kilocode.toml"
        lockable = "autocode_format_correction.tool_containment.can_lock_for_report_correction"
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "autocode" / "providers"
            folder.mkdir(parents=True)
            (folder / "kilo_glm_mimo.toml").write_text(
                bundled.read_text().replace('name = "kilocode"', 'name = "kilo_glm_mimo"', 1)
            )
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home}), mock.patch(lockable, return_value=True):
                pending = self.contained("kilo_glm_mimo")
                self.assertEqual(
                    "reviewer-session", format_correction.session_for(self.state, pending, "plan_reviewer")
                )
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home}), mock.patch(lockable, return_value=False):
                pending = self.contained("kilo_glm_mimo")
                self.assertIsNone(format_correction.session_for(self.state, pending, "plan_reviewer"))

    def test_only_the_one_correction_locks_and_resumes_the_stage_boundary(self):
        lockable = "autocode_format_correction.tool_containment.can_lock_for_report_correction"
        with mock.patch(lockable, return_value=True):
            pending = self.contained("kilocode")
            self.state["pending_report_repair"] = pending
            boundary = pending["original"]["tool_containment"]
            args = {"report_only": True}
            # Before the correction is spent, in a full repair and for an ordinary stage, nothing is locked.
            self.assertIsNone(format_correction.locked_boundary(self.state, "reviewer-session", **args))
            pending["correction_attempted"] = True
            self.assertIs(boundary, format_correction.locked_boundary(self.state, "reviewer-session", **args))
            for name, call in {
                "ordinary stage": lambda: format_correction.locked_boundary(self.state, "reviewer-session"),
                "no session": lambda: format_correction.locked_boundary(self.state, None, **args),
                "another session": lambda: format_correction.locked_boundary(self.state, "other-session", **args),
                "native isolation": lambda: format_correction.locked_boundary(
                    self.state, "reviewer-session", native=object(), **args
                ),
            }.items():
                with self.subTest(name):
                    self.assertIsNone(call())
            for spent in ({"attempts": 1}, {"correction_failed": True}):
                with self.subTest(spent=spent):
                    self.state["pending_report_repair"] = {**pending, **spent}
                    self.assertIsNone(format_correction.locked_boundary(self.state, "reviewer-session", **args))

    def test_controller_isolated_local_requirements_keep_every_tool_disabled(self):
        lockable = "autocode_format_correction.tool_containment.can_lock_for_report_correction"
        local = "autocode_format_correction.controller_isolation.local_requirements"
        with mock.patch(lockable, return_value=True):
            pending = self.contained("opencode")
            pending["original"]["tool_containment"]["workspace"] = str(self.events.parent)
            for isolated, expected in ((False, "reviewer-session"), (True, None)):
                with self.subTest(isolated=isolated), mock.patch(local, return_value=isolated):
                    self.assertEqual(expected, format_correction.session_for(self.state, pending, "plan_reviewer"))

    def test_a_full_repair_on_kilo_still_starts_fresh(self):
        lockable = "autocode_format_correction.tool_containment.can_lock_for_report_correction"
        with mock.patch(lockable, return_value=True):
            pending = self.contained("kilocode")
            self.assertEqual(
                (None, "kilo_restricted_stage"), format_correction.repair_session(self.state, pending, "plan_reviewer")
            )

    def test_the_correction_is_the_cheap_refusal_prompt_with_no_handoff(self):
        refusal = "Milestone D depends on an unknown milestone"
        self.assertIn(refusal, format_correction.prompt(refusal, refusal=True))

    def test_the_full_repair_is_told_the_rejected_report_is_a_command(self):
        instruction = report_source.repair_report_instruction(self.pending())
        self.assertEqual(cmd_only.REPAIR_INSTRUCTION, instruction)
        self.assertIn("did not run that command", instruction)
        self.assertTrue(instruction.endswith("Do not redo "))  # the repair prompt continues the sentence
        later = {**self.pending(error="$.concerns: expected array")}
        self.assertEqual(
            "report from this completed stage. Do not redo ", report_source.repair_report_instruction(later)
        )


if __name__ == "__main__":
    unittest.main()
