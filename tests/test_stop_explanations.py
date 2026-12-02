"""Every pause state has a plain-English explanation (#715)."""

from __future__ import annotations

import re
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path

from tests.source_inventory import python_sources

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import autocode_controller_owner as controller_owner
import autocode_run_view as run_view
import autocode_stop_explanations as stop_explanations


def named_pause_states(root: Path = TOOLS) -> set[str]:
    named = set()
    for path in python_sources(root):
        with tokenize.open(path) as source:
            text = "\n".join(
                token.string
                for token in tokenize.generate_tokens(source.readline)
                if token.type in (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1))
            )
        named.update(re.findall(r"PAUSED_[A-Z_]+", text))
        named.update(
            re.findall(
                r"WAITING_FOR_USER|AWAITING_GOAL_APPROVAL|BLOCKED_HUMAN|RESOLVER_PENDING|WAITING_FOR_DEPENDENCY", text
            )
        )
    # Truncated prefixes (PAUSED_MILESTONE_ etc.) are not states.
    return {status for status in named if not status.endswith("_")}


class StopExplanationTests(unittest.TestCase):
    def test_an_automatic_saved_stop_does_not_ask_the_person_to_answer_it(self):
        text = stop_explanations.explain("WAITING_FOR_USER", needs={"kind": "continue", "action": "--resume-paused"})
        self.assertIn("internal question", text["what_happened"])
        self.assertIn("automatically", text["what_it_means"])
        self.assertIn("--resume-paused", text["what_the_command_does"])
        self.assertNotIn("--answer", text["explanation"])
        self.assertNotIn("person's decision", text["explanation"])
        for need in (None, {}, {"kind": "answer"}, {"kind": "continue", "action": "--approve-goal"}):
            with self.subTest(need=need):
                question = stop_explanations.explain("WAITING_FOR_USER", needs=need)
                self.assertIn("needs a person", question["what_it_means"])
                self.assertIn("--answer", question["what_the_command_does"])
        plan = stop_explanations.explain(
            "AWAITING_GOAL_APPROVAL", needs={"kind": "continue", "action": "--resume-paused"}
        )
        self.assertIn("approve", plan["what_it_means"])

    def test_completed_views_explain_the_saved_outcome_without_recovery_or_freshness_claims(self):
        for status in ("TASK_COMPLETE", "COMPLETE"):
            for current in (None, False, True):
                for note in ("", "retained completion note"):
                    with self.subTest(status=status, completion_current=current, note=note):
                        view = run_view.view({"status": status, "stop_reason": note}, completion_current=current)
                        text = view["explanation"]
                        self.assertEqual(status, view["status"])
                        self.assertIsNone(view["needs"])
                        self.assertIsNone(view["next_command"])
                        self.assertIn(status, text["what_happened"])
                        if note:
                            self.assertIn(note, text["what_happened"])
                        self.assertIn("saved", text["what_it_means"].lower())
                        self.assertIn("current", text["what_it_means"].lower())
                        self.assertIn("--status", text["what_the_command_does"])
                        self.assertIn("follow-up", text["what_the_command_does"])
                        for misleading in ("stopped", "environment", "resume", "wrong deliverable"):
                            self.assertNotIn(misleading, text["explanation"].lower())

    def test_a_run_autocode_ended_itself_is_explained_as_finished_with_no_command(self):
        # #2485: the same PAUSED_INTERVENTION status, but AutoCode's own recorded outcome, never a person's
        # intervention waiting to be resumed.
        reason = (
            "AutoCode could not finish this task: the sol check kept failing: x. This run launches no further stages."
        )
        text = stop_explanations.explain("PAUSED_INTERVENTION", stop_reason=reason)
        self.assertEqual("The run ended. " + reason, text["what_happened"])
        self.assertIn("could not finish this task on its own", text["what_it_means"])
        self.assertIn("Nothing continues this run", text["what_the_command_does"])
        for misleading in ("person intervened", "--resume-paused", "person's decision"):
            self.assertNotIn(misleading, text["explanation"])
        person = stop_explanations.explain(
            "PAUSED_INTERVENTION", stop_reason="Durable stop applied at a saved boundary"
        )
        self.assertIn("A person intervened", person["what_it_means"])

    def test_stale_diagnosis_view_explains_retained_proof_and_conditional_resume(self):
        reason = "Accepted diagnosis note changed"
        view = run_view.view({"status": "PAUSED_STALE_DIAGNOSIS", "stop_reason": reason})
        text = view["explanation"]
        self.assertEqual("resume", view["needs"]["kind"])
        self.assertIn("--resume-paused", view["next_command"])
        self.assertIn(reason, text["what_happened"])
        self.assertIn("original proof cases remain required", text["what_it_means"])
        self.assertIn("otherwise the run stays paused", text["what_the_command_does"])
        self.assertIn("still needs approval", text["what_the_command_does"])
        self.assertNotIn("--approve-goal", view["next_command"])

    def test_preparation_timeout_names_the_prelaunch_copy_and_preserves_budgets(self):
        text = stop_explanations.explain("PAUSED_VERIFICATION_PREPARATION", stop_reason="source pack timed out")
        self.assertIn("before the model started", text["what_it_means"])
        self.assertIn("existing run budgets", text["what_the_command_does"])
        self.assertIn("--resume-paused", text["what_the_command_does"])

    def test_a_host_that_refuses_provider_sessions_is_explained_as_the_host_not_a_stuck_process(self):
        """A root shell's PAUSED_PROCESS_CLEANUP was explained as a child process that did not clean up, with
        --abandon-stage as the way forward; the fix is the one autocode doctor names."""
        reason = (
            "Provider session boundary unavailable; no provider launched: Provider session ownership refuses "
            "CAP_SYS_PTRACE or CAP_SYS_ADMIN"
        )
        needs = {"kind": "resume", "abandon_stage": "001/requirements-gather-01"}
        text = stop_explanations.explain("PAUSED_PROCESS_CLEANUP", stop_reason=reason, needs=needs)
        self.assertIn("No provider was launched", text["what_it_means"])
        self.assertIn("root in most containers", text["what_it_means"])
        self.assertIn("setpriv --bounding-set=-sys_admin,-sys_ptrace autocode", text["what_the_command_does"])
        # A run saved before #2296 still holds the never-launched attempt as uncertain, so name both steps.
        self.assertIn("then --resume-paused; this run recorded", text["what_the_command_does"])
        self.assertIn("first --abandon-stage 001/requirements-gather-01", text["what_the_command_does"])
        # Since #2296 the refused launch leaves no attempt behind: a plain --resume-paused carries on.
        text = stop_explanations.explain("PAUSED_PROCESS_CLEANUP", stop_reason=reason, needs={"kind": "resume"})
        self.assertIn("then --resume-paused.", text["what_the_command_does"])
        self.assertNotIn("--abandon-stage", text["what_the_command_does"])
        unsupported = "Provider session boundary unavailable; no provider launched: Provider session ownership requires Linux native x86_64 or aarch64"
        text = stop_explanations.explain("PAUSED_PROCESS_CLEANUP", stop_reason=unsupported)
        self.assertIn("supported host", text["what_the_command_does"])
        # A real cleanup pause keeps the table's text.
        text = stop_explanations.explain("PAUSED_PROCESS_CLEANUP", stop_reason="child 4242 still running")
        self.assertEqual(stop_explanations.TABLE["PAUSED_PROCESS_CLEANUP"][0], text["what_it_means"])

    def test_a_private_store_containment_stop_is_not_explained_as_a_missing_sandbox(self):
        # #1250: these reasons come from autocode_tool_containment (tests/test_tool_containment.py
        # checks the real ones); every other PAUSED_TOOL_CONTAINMENT reason keeps the table's text.
        table = stop_explanations.TABLE["PAUSED_TOOL_CONTAINMENT"]
        appeared = (
            "Native tool boundary changed before launch: Private run-state read denial changed; no provider "
            "launched: the private .autocode store /w/.autocode/issues was made after this launch's boundary was "
            "prepared, so that boundary does not deny reading it. A plain --resume-paused prepares the boundary "
            "again with it denied"
        )
        symlinked = (
            "Native tool boundary was not established: Planning tool containment cannot deny reading the private "
            ".autocode store /w/.autocode/issues, which is a symlink; replace it with a real directory, or remove "
            "it, then --resume-paused"
        )
        for reason, means, does in (
            (appeared, "appeared after this planning launch's tool boundary was prepared", "--resume-paused prepares"),
            (symlinked, "is a symlink or not a directory", "Replace the path the stop reason names"),
        ):
            with self.subTest(reason=reason):
                text = stop_explanations.explain("PAUSED_TOOL_CONTAINMENT", stop_reason=reason)
                self.assertIn(means, text["what_it_means"])
                self.assertTrue(text["what_the_command_does"].startswith(does), text)
                self.assertNotIn(table[0], text["explanation"])
                self.assertNotIn(table[1], text["explanation"])
        for reason in (
            "",
            "Native tool boundary was not established: strict tool containment requires macOS sandbox-exec or "
            "Linux bubblewrap; this machine is linux. Restore the qualified native setup; native role isolation "
            "requires its kernel tool boundary",
            "Native tool boundary changed before launch: Private run-state read denial changed; no provider launched",
        ):
            with self.subTest(reason=reason):
                text = stop_explanations.explain("PAUSED_TOOL_CONTAINMENT", stop_reason=reason)
                self.assertEqual(table, (text["what_it_means"], text["what_the_command_does"]))
        # Another status is never given the store's explanation.
        self.assertEqual(
            stop_explanations.TABLE["PAUSED_TOOL"][0],
            stop_explanations.explain("PAUSED_TOOL", stop_reason=appeared)["what_it_means"],
        )

    def test_a_source_discovery_stop_names_the_shared_roots_not_repository_access(self):
        # #3073: a root another chat added stopped this one before any stage; the generic text sent the person
        # to fix repository access or ownership, which were fine.
        table = stop_explanations.TABLE["PAUSED_SOURCE_UNAVAILABLE"]
        discovery = (
            "Source discovery is incomplete: root_unavailable at /home/p/workspace. Configured source roots are "
            "shared by every chat on this computer. To stop this root blocking tasks, run in a terminal, not in a "
            "chat (where it would be read as a new request): `autocode registry roots remove /home/p/workspace`"
        )
        text = stop_explanations.explain("PAUSED_SOURCE_UNAVAILABLE", stop_reason=discovery)
        self.assertIn("every chat on this computer shares", text["what_it_means"])
        self.assertIn("not the cause", text["what_it_means"])
        self.assertTrue(text["what_the_command_does"].startswith("Run the command the stop reason names"))
        self.assertIn("not in the chat", text["what_the_command_does"])
        self.assertNotIn("repository access or ownership, then", text["explanation"])
        # A Git snapshot failure in the workspace keeps the table's access advice.
        git = "Cannot snapshot source in /w: git ls-files failed: dubious ownership"
        text = stop_explanations.explain("PAUSED_SOURCE_UNAVAILABLE", stop_reason=git)
        self.assertEqual(table, (text["what_it_means"], text["what_the_command_does"]))

    def test_every_pause_state_in_the_table_has_three_parts(self):
        self.assertGreater(len(stop_explanations.TABLE), 50)
        for status, entry in stop_explanations.TABLE.items():
            with self.subTest(status=status):
                means, does = entry
                self.assertTrue(means.strip(), status)
                self.assertTrue(does.strip(), status)
                self.assertGreater(len(means), 20, status)
                self.assertGreater(len(does), 20, status)

    def test_every_pause_state_named_in_tools_has_an_explanation(self):
        # The issue's bar: a state without an explanation fails this test.
        named = named_pause_states()
        missing = sorted(named - set(stop_explanations.TABLE))
        self.assertEqual([], missing, f"pause states without an explanation: {missing}")

    def test_local_requirements_build_stop_names_an_external_controller(self):
        text = stop_explanations.explain("PAUSED_LOCAL_REQUIREMENTS_BUILD")
        self.assertIn("PAUSED_LOCAL_REQUIREMENTS_BUILD", text["what_happened"])
        self.assertIn("controller's own checkout", text["what_it_means"])
        self.assertIn("installed outside this checkout", text["what_the_command_does"])
        self.assertNotIn("--resume-paused", text["explanation"])

    def test_pause_state_scan_ignores_identifiers_and_comments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime.py").write_text(
                '_PAUSED_COLLECTION = {"PAUSED_ACTUAL"}\n'
                'PAUSED_VARIABLE = "ordinary text"\n'
                'status = f"PAUSED_FSTRING {42}"\n'
                "# PAUSED_COMMENT is not a runtime state\n"
            )
            self.assertEqual({"PAUSED_ACTUAL", "PAUSED_FSTRING"}, named_pause_states(root))

    def test_nested_runtime_pause_is_required_but_fixture_pauses_are_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "units").mkdir()
            (root / "units" / "planner.py").write_text(
                '"PAUSED_SENTINEL" "WAITING_FOR_USER" "PAUSED_TIME_LIMIT" "PAUSED_PREFIX_"'
            )
            (root / "tests").mkdir()
            (root / "tests" / "test_fixture.py").write_text('"PAUSED_FIXTURE_ONLY"')
            named = named_pause_states(root)
            self.assertEqual({"PAUSED_SENTINEL", "WAITING_FOR_USER", "PAUSED_TIME_LIMIT"}, named)
            self.assertEqual({"PAUSED_SENTINEL"}, named - set(stop_explanations.TABLE))

    def test_test_only_pause_states_are_excluded_from_runtime_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime.py").write_text('status = "PAUSED_BUDGET"\n')
            (root / "tests").mkdir()
            (root / "tests" / "test_runtime.py").write_text('status = "PAUSED_TEST"\nstatus = "PAUSED_TEST_DISPATCH"\n')
            self.assertEqual({"PAUSED_BUDGET"}, named_pause_states(root))

    def test_unknown_runtime_pause_still_fails_the_table_comparison(self):
        unknown = "PAUSED_UNKNOWN_RUNTIME_SCAN_FIXTURE"
        self.assertNotIn(unknown, stop_explanations.TABLE)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime.py").write_text(f'status = "{unknown}"\n')
            missing = sorted(named_pause_states(root) - set(stop_explanations.TABLE))
            self.assertEqual([unknown], missing)

    def test_explain_is_three_short_paragraphs_for_a_person(self):
        text = stop_explanations.explain("PAUSED_BUDGET", stop_reason="iteration ceiling")
        self.assertIn("PAUSED_BUDGET", text["what_happened"])
        self.assertIn("iteration ceiling", text["what_happened"])
        self.assertIn("budget", text["what_it_means"].lower())
        self.assertIn("--resume-paused", text["what_the_command_does"])
        self.assertIn(text["what_it_means"], text["explanation"])

    def test_the_view_carries_the_explanation_never_renamed(self):
        state = {
            "status": "WAITING_FOR_USER",
            "stop_reason": "a question is open",
            "settings": {"roles": {}},
            "acceptance_criteria": [],
        }
        view = run_view.view(state)
        self.assertIn("explanation", view)
        self.assertIn(
            "person", view["explanation"]["what_happened"].lower() + view["explanation"]["what_it_means"].lower()
        )
        self.assertTrue(view["explanation"]["what_the_command_does"])

    def test_an_answered_operational_request_explains_the_cause_the_pause_still_holds_for(self):
        """After --resolver-response the stop reason only records the receipt; the view still says why (#2371)."""
        cause = "Completed requirements_gather output was rejected ($: missing assistant_reply); attempt archived"
        state = {
            "status": "PAUSED_REPEATED_FAILURE",
            "stop_reason": (
                "AutoResolver received the human response; no execution, approval or additional allowance was"
                " authorized."
            ),
            "settings": {"roles": {}},
            "acceptance_criteria": [],
            "resolver": {
                "human_escalations": {
                    "req": {
                        "status": "consumed",
                        "identity": {
                            "proposal": {
                                "scope": "operational_exhaustion",
                                "origin": {"pause_status": "PAUSED_REPEATED_FAILURE"},
                                "request": {"discovered": cause},
                            }
                        },
                    }
                },
                "human_response_frontier": {"request_id": "req", "pause_status": "PAUSED_REPEATED_FAILURE"},
            },
        }
        text = run_view.view(state)["explanation"]
        self.assertIn("The run is still held for: " + cause + ".", text["what_happened"])
        self.assertIn("received the human response", text["what_happened"])
        self.assertNotIn("authorized..", text["what_happened"])
        plain = stop_explanations.explain("PAUSED_REPEATED_FAILURE", stop_reason="the same failure repeated.")
        self.assertNotIn("repeated..", plain["what_happened"])
        self.assertNotIn("still held for", plain["what_happened"])

    def test_a_supervised_running_view_explains_ongoing_work_without_resume(self):
        supervision = {
            "schema": 1,
            "nonce": "a" * 32,
            "receipt": "/run/requirements-supervision.json",
            "owner": {"pid": 101, "birth_identity": 123.25},
            "keeper": {"pid": 102, "birth_identity": 124.25},
            "provider": {"pid": 103, "birth_identity": 125.25},
        }
        inspection = {
            **{role: {"checked": True, "alive": True} for role in ("owner", "keeper", "provider")},
            "receipt": {
                **supervision,
                "phase": "armed",
                "cause": None,
                "cleanup_error": None,
                "observed_at": "2026-10-15T01:00:00Z",
                "processes": [supervision["provider"]],
            },
        }
        state = {
            "status": "RUNNING",
            "phase": "PLANNING",
            "settings": {"roles": {}},
            "acceptance_criteria": [],
            "active_stage": {"stage": "draft_plan", "supervision": supervision},
        }
        view = run_view.view(state, liveness=inspection, controller={"kind": "running"})
        self.assertEqual("RUNNING", view["status"])
        self.assertEqual("PLANNING", view["phase"])
        self.assertEqual({"kind": "continue"}, view["needs"])
        self.assertEqual("supervised", view["liveness"]["kind"])
        self.assertFalse(view["done"])
        text = view["explanation"]
        self.assertIn("RUNNING", text["what_happened"])
        self.assertNotIn("stopped", text["explanation"].lower())
        self.assertNotIn("resume", text["explanation"].lower())
        self.assertIn("in progress", text["what_it_means"])
        self.assertIn("--status", text["what_the_command_does"])

    def test_a_ready_checkpoint_nothing_runs_is_not_explained_as_work_in_progress(self):
        """#2393: after an answer, approval or follow-up the controller exits on purpose with a ready
        receipt; the checkpoint still says RUNNING, and the explanation told the person to wait for
        a controller that was not running."""
        state = {"status": "RUNNING", "phase": "PLANNING", "settings": {"roles": {}}, "acceptance_criteria": []}
        ready = {"kind": "ready", "reason": "Saved user action or unit handoff is ready to advance"}
        text = run_view.view(state, controller=ready)["explanation"]
        self.assertIn("no controller running", text["what_happened"])
        self.assertIn("Nothing runs it", text["what_it_means"])
        self.assertNotIn("in progress", text["what_it_means"])
        self.assertIn("continues the run from its saved checkpoint", text["what_the_command_does"])
        self.assertEqual(text, stop_explanations.explain("RUNNING", ready=True))
        alive = run_view.view(state, controller={"kind": "running", "reason": "alive"})["explanation"]
        self.assertIn("in progress", alive["what_it_means"])
        self.assertEqual("The run is RUNNING.", alive["what_happened"])

    def test_paused_and_unknown_views_keep_their_stop_and_resume_guidance(self):
        for status in ("PAUSED_BUDGET", "PAUSED_NOT_A_REAL_STATE"):
            with self.subTest(status=status):
                view = run_view.view({"status": status, "stop_reason": "retained stop reason"})
                self.assertEqual(status, view["status"])
                self.assertEqual("resume", view["needs"]["kind"])
                self.assertFalse(view["done"])
                text = view["explanation"]
                self.assertIn(status, text["what_happened"])
                self.assertIn("stopped", text["what_happened"])
                self.assertIn("retained stop reason", text["what_happened"])
                self.assertIn("resume", text["what_the_command_does"])

    def test_ended_or_unknown_controller_is_resumed_by_an_explicit_step_never_by_a_status_read(self):
        # An ended controller's resume is AutoCode's own step (#4358), taken as `continue`; an unknown one is not.
        for kind, status, reason, need in (
            ("ended", "PAUSED_CONTROLLER_EXIT", "Controller ended", "continue"),
            ("unknown", "PAUSED_PROCESS_CHECK", "ownership inspection unavailable", "resume"),
        ):
            with self.subTest(controller=kind):
                saved = {"status": "RUNNING", "phase": "PLANNING"}
                controller = {"kind": kind, "reason": reason}
                view = run_view.view(controller_owner.project(saved, controller), controller=controller)
                self.assertEqual("RUNNING", saved["status"])
                self.assertEqual("PLANNING", saved["phase"])
                self.assertEqual(status, view["status"])
                self.assertEqual(need, view["needs"]["kind"])
                self.assertEqual(kind, view["controller"]["kind"])
                self.assertEqual("unknown", view["liveness"]["kind"])
                self.assertFalse(view["done"])
                self.assertIn("stopped", view["explanation"]["what_happened"])
                self.assertIn(reason, view["explanation"]["what_happened"])
                self.assertIn("--resume-paused", view["explanation"]["what_the_command_does"])

    def test_an_unknown_status_still_explains(self):
        text = stop_explanations.explain("PAUSED_NOT_A_REAL_STATE")
        self.assertIn("PAUSED_NOT_A_REAL_STATE", text["what_happened"])
        self.assertTrue(text["what_it_means"])
        self.assertTrue(text["what_the_command_does"])

    def test_missing_planning_route_explains_the_saved_route_refusal(self):
        text = stop_explanations.explain("PAUSED_PLANNING_ROUTE")
        self.assertIn("no saved route", text["what_it_means"])
        self.assertIn("re-checks the saved routes", text["what_the_command_does"])
        self.assertIn("--joint-planning --planning-v2", text["what_the_command_does"])

    def test_resolver_pending_with_timeout_recovery_origin_never_offers_a_grant(self):
        # No view names --grant-recovery (#3798), so even a stale action naming it is not described as one.
        for action in ("--resume-paused --grant-recovery N", "--resume-paused"):
            text = stop_explanations.explain(
                "RESOLVER_PENDING", needs={"pause_origin": "PAUSED_TIMEOUT_RECOVERY", "action": action}
            )
            self.assertIn("Automatic recovery reached its allowance", text["what_it_means"])
            self.assertEqual("Resolve the pause reason, then --resume-paused.", text["what_the_command_does"])


if __name__ == "__main__":
    unittest.main()
