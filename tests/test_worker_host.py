"""Real persistent Linux services, controlling PTYs and loopback SSH; offline providers.

The dedicated worker-host CI job prepares its disposable user manager/SSH host.
Routine unit tests cannot infer this capability from mocks or a Linux label.
"""

import json
import os
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if sys.platform == "linux":
    import fcntl
    import pty
    import termios

import autocode_chat_client as chat
import autocode_client_actions as actions
import autocode_metadata_custody as custody
import autocode_taskrun as taskrun
import autocode_worker_service as services

from tests.terminal_screen import TerminalScreen, require_tmux
from tests.test_agent_step import fixture_workspace
from tests.test_chat_screens import composer_text
from tests.test_taskrun import BRIEF, FIXTURE_OPTIONS

ROOT = Path(__file__).resolve().parents[1]
CORE = [sys.executable, str(ROOT / "tools" / "autocode.py")]
# Every call through this command is a fresh SSH connection to the fixture host (tests/worker_ssh_core.py).
SSH_CORE = (sys.executable, str(ROOT / "tests" / "worker_ssh_core.py"))
FEEDBACK = "Keep the same scope and standard-library-only constraint."


class GateObservationTests(unittest.TestCase):
    def test_worker_loss_waits_for_a_status_sample_that_includes_the_ready_attempt(self):
        # The provider can reach its FIFO after --status sampled its checkpoint,
        # but before the caller tests the ready marker. Exercise the real loss
        # check with that ordering; no worker or system service is launched.
        with tempfile.TemporaryDirectory() as tmp:
            host = PersistentHost("test_worker_loss_after_edits_keeps_source_routes_and_unfinished_verification")
            host.workspace = Path(tmp)
            host.env, host.gates, host.evidence = {}, {}, []
            for name in ("greet.py", "test_greet.py", "README.md"):
                (host.workspace / name).write_bytes(b"saved source\n")

            def hold(stage):
                host.gates[stage] = (host.workspace / (stage + "-ready"), host.workspace / (stage + "-gate"))

            before = {
                "status": "RUNNING",
                "done": False,
                "controller": {"kind": "running", "checked": True, "alive": True},
                "needs": {"kind": "continue"},
                "execution": {"launch_id": "offline-loss"},
                "routes": {"tester": "saved-route"},
                "usage": {"accounting": {"attempts": [{"stage": "builder", "active": False}]}},
            }
            held = {
                **before,
                "usage": {
                    "accounting": {
                        "attempts": [
                            {"stage": "builder", "active": False},
                            {"stage": "tester", "active": True},
                        ]
                    }
                },
            }
            killed, samples = False, []

            def status():
                samples.append(True)
                if killed:
                    return {**held, "controller": {"kind": "ended"}}
                if len(samples) == 1:
                    host.gates["tester"][0].touch()
                    return before
                return held

            def kill(_pid, _signal):
                nonlocal killed
                killed = True

            host.hold, host.start, host.plan, host.dispatch = hold, mock.Mock(), mock.Mock(), mock.Mock()
            host.run = SimpleNamespace(status=status)
            with (
                mock.patch.object(services, "UserServices") as services_class,
                mock.patch.object(os, "kill", side_effect=kill),
                mock.patch.object(time, "sleep"),
            ):
                services_class.return_value.inspect.return_value = {"checked": True, "pid": 12345}
                host.test_worker_loss_after_edits_keeps_source_routes_and_unfinished_verification()
            self.assertTrue(killed)
            self.assertEqual(3, len(samples), "The stale snapshot must be rejected before worker loss")

    def test_a_ready_marker_matches_only_its_own_active_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = Path(tmp) / "tester-ready"
            gates = {"tester": (ready, Path(tmp) / "tester-gate")}

            def view(stage, active=True):
                return {"usage": {"accounting": {"attempts": [{"stage": stage, "active": active}]}}}

            self.assertFalse(held_attempt(view("tester"), gates))
            ready.touch()
            self.assertFalse(held_attempt({}, gates))
            self.assertFalse(held_attempt(view("builder"), gates))
            self.assertFalse(held_attempt(view("tester", False), gates))
            self.assertTrue(held_attempt(view("tester"), gates))


def summary(view):
    """The fields that say where a run stands, for an assertion message."""
    keys = ("status", "status_label", "needs", "next_command", "controller", "pause", "recovery", "explanation", "done")
    return json.dumps({key: view.get(key) for key in keys}, default=str)[:4000]


def held_attempt(view, gates):
    """A ready provider is part of this public snapshot only when its active attempt is too."""
    return any(
        row.get("active") and row.get("stage") in gates and gates[row["stage"]][0].exists()
        for row in view.get("usage", {}).get("accounting", {}).get("attempts", [])
    )


@unittest.skipUnless(
    os.environ.get("AUTOCODE_REQUIRE_WORKER_HOST") == "1", "requires the dedicated persistent Linux/SSH host job"
)
class PersistentHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        capability = services.UserServices().capability()
        if not capability["available"]:
            raise AssertionError(f"Required host was not prepared: {capability}")

    def setUp(self):
        self.workspace, fixture = fixture_workspace(self)
        self.env = {
            **os.environ,
            **fixture,
            "TERM": "xterm-256color",
            "LIVE_FIXTURE_LOADABLE_TESTS": "1",
            "AUTOCODE_WORKER_HOME": str(self.workspace.parent / "launches"),
        }
        self.receipts = []
        self.gates = {}
        self.evidence = []
        self.addCleanup(self.cleanup_workers)

    def cleanup_workers(self):
        # A viewer can leave before the first run listing exists. Reconcile its
        # exact fixture launch namespace before cleaning any known unit.
        listing = subprocess.run(
            [*CORE, "worker", "launches", "--workspace", str(self.workspace)],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if listing.returncode == 0:
            self.receipts.extend(json.loads(listing.stdout)["launches"])
        unique = {receipt["launch_id"]: receipt for receipt in self.receipts}
        for receipt in unique.values():
            subprocess.run(
                ["systemctl", "--user", "kill", "--signal=KILL", services.unit_name(receipt["launch_id"])],
                env=self.env,
                capture_output=True,
                timeout=5,
            )
            subprocess.run(
                ["systemctl", "--user", "stop", services.unit_name(receipt["launch_id"])],
                env=self.env,
                capture_output=True,
                timeout=15,
            )
        destination = os.environ.get("AUTOCODE_WORKER_EVIDENCE")
        if destination:
            folder = Path(destination)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / (self._testMethodName + ".json")).write_text(json.dumps(self.evidence, indent=2))
            logs = Path(self.env["AUTOCODE_WORKER_HOME"])
            for path in logs.glob("*.log"):
                (folder / (self._testMethodName + "-" + path.name)).write_bytes(path.read_bytes()[-20000:])

    def hold(self, stage, *, run_workspace=None):
        ready, gate = self.workspace.parent / (stage + "-ready"), self.workspace.parent / (stage + "-gate")
        os.mkfifo(gate)
        self.gates[stage] = (ready, gate)
        provider = Path(self.env["PATH"].split(os.pathsep)[0]) / "codex"
        marker = '    task = data.get("current_task") or {}'
        source = provider.read_text()
        self.assertIn(marker, source)
        scope = (
            f" and Path(data.get('state_file') or '/').is_relative_to(Path({str(run_workspace)!r}))"
            if run_workspace is not None
            else ""
        )
        inserted = (
            f"    if stage == {stage!r} and not Path({str(ready)!r}).exists(){scope}:\n"
            f"        Path({str(ready)!r}).touch()\n"
            f"        with open({str(gate)!r}) as fixture_gate:\n"
            "            fixture_gate.read()\n"
        )
        provider.write_text(source.replace(marker, inserted + marker, 1))

    def release(self, stage):
        descriptor = os.open(self.gates[stage][1], os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(descriptor, b"continue")
        finally:
            os.close(descriptor)

    def start(self, name="durable-host", *, command=CORE, options=()):
        destination = self.workspace / ".autocode" / "runs" / name
        self.run, receipt = taskrun.TaskRun.start_durable(
            self.workspace,
            destination,
            BRIEF,
            command=command,
            env=self.env,
            options=(*FIXTURE_OPTIONS, "--max-parallel-builders", "1", *options),
        )
        self.receipts.append(receipt)
        self.bound(receipt)

    def bound(self, receipt):
        deadline = time.monotonic() + 30
        while True:
            observed = self.run.inspect_launch(receipt)
            if observed.get("ready"):
                return observed
            if time.monotonic() >= deadline:
                log = Path(self.env["AUTOCODE_WORKER_HOME"]) / (receipt["launch_id"] + ".log")
                tail = log.read_text(errors="replace")[-4000:] if log.exists() else "(no log)"
                self.fail(f"Launch never bound: {observed}\nlog tail:\n{tail}\nrun: {summary(self.run.status())}")
            time.sleep(0.05)

    def wait(self, predicate, *, seconds=120, advance=False):
        deadline = time.monotonic() + seconds
        while True:
            view = self.run.status()
            if predicate(view):
                self.evidence.append({"sampled": time.monotonic(), "view": view})
                return view
            if time.monotonic() >= deadline:
                self.evidence.append({"timed_out": True, "view": view})
                self.fail(
                    f"Timed out at {view.get('status')}, next={view.get('next_stage')}, "
                    f"controller={(view.get('controller') or {}).get('kind')}, needs={view.get('needs')}"
                )
            if advance and not actions.working(view) and (view.get("needs") or {}).get("kind") == "continue":
                self.dispatch(view)
                continue
            time.sleep(0.05)

    def dispatch(self, view, command=None):
        command = command or actions.named(view, self.run.workspace, self.run.run_dir)
        receipt = self.run.dispatch_durable(command, view=view)
        self.receipts.append(receipt)
        return self.bound(receipt)

    def plan(self):
        for _ in range(8):
            view = self.wait(lambda value: not actions.working(value))
            need = view["needs"]
            self.assertIsNotNone(need, summary(view))
            if need["kind"] == "approve_plan":
                return view
            command = actions.named(view, self.run.workspace, self.run.run_dir)
            if need["kind"] == "answer":
                decisions = actions.decisions(view, command)
                self.assertTrue(decisions)
                self.assertTrue(all(row.key.startswith("requirements-review-") for row in decisions), need)
                command = actions.fill(view, command, {row.key: "plan" for row in decisions})
            else:
                self.assertEqual("continue", need["kind"], need)
            self.dispatch(view, command)
        self.fail("Offline fixture never reached plan approval")

    def at_stage(self, stage, *, advance=False):
        return self.at_any_stage((stage,), advance=advance)

    def at_any_stage(self, stages, *, advance=False):
        gates = {stage: self.gates[stage] for stage in stages}
        return self.wait(
            lambda view: held_attempt(view, gates) and actions.working(view),
            advance=advance,
        )

    @staticmethod
    def attempts(view):
        return [
            (row.get("stage"), row.get("events"), row.get("output"))
            for row in view.get("usage", {}).get("accounting", {}).get("attempts", [])
        ]

    def viewer(self, *, ssh=False, fresh=False, until=b"ctrl-d detaches"):
        remote_env = {
            key: self.env[key]
            for key in (
                "PATH",
                "AUTOCODE_HOME",
                "XDG_CONFIG_HOME",
                "CODEX_HOME",
                "PYTHONDONTWRITEBYTECODE",
                "TERM",
                "AUTOCODE_WORKER_HOME",
                "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS",
            )
            if key in self.env
        }
        argv = (
            [
                *CORE,
                "chat",
                "--execution",
                "durable_local",
                "--workspace",
                str(self.workspace),
                BRIEF,
                "--",
                *FIXTURE_OPTIONS,
            ]
            if fresh
            else [*CORE, "chat", "--workspace", str(self.run.workspace), "--run-dir", str(self.run.run_dir)]
        )
        if ssh:
            argv = [
                "ssh",
                "-F",
                os.environ["AUTOCODE_WORKER_SSH_CONFIG"],
                "-tt",
                "fixture",
                shlex.join(["env", *(f"{key}={value}" for key, value in remote_env.items()), *argv]),
            ]
        leader, follower = pty.openpty()

        def terminal():
            os.setsid()
            if hasattr(signal, "SIGHUP"):
                signal.signal(signal.SIGHUP, signal.SIG_DFL)
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        child = subprocess.Popen(
            argv,
            stdin=follower,
            stdout=follower,
            stderr=follower,
            env=self.env,
            cwd=self.workspace,
            preexec_fn=terminal,
        )
        os.close(follower)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        screen, deadline = bytearray(), time.monotonic() + 30
        # Curses can draw "Re" and "quirements" in separate differential updates.
        # This newly rendered hint confirms the core's lifetime metadata reached UI.
        while until not in screen:
            self.assertIsNone(child.poll(), "TUI exited before displaying durable detach support")
            if time.monotonic() >= deadline:
                destination = Path(os.environ["AUTOCODE_WORKER_EVIDENCE"])
                destination.mkdir(parents=True, exist_ok=True)
                (destination / (self._testMethodName + "-terminal.raw")).write_bytes(screen)
                self.fail("TUI did not display its core-provided durable detach hint")
            if select.select([leader], [], [], 0.1)[0]:
                screen.extend(os.read(leader, 65536))
        return child, leader

    def leave(self, kind):
        child, leader = self.viewer(ssh=kind == "ssh_disconnect")
        started = time.monotonic()
        try:
            if kind == "quit":
                os.write(leader, b"/quit\r")
            elif kind == "ctrl_d":
                os.write(leader, b"\x04")
            elif kind in ("sigkill", "ssh_disconnect"):
                child.kill()
            elif kind == "sighup":
                child.send_signal(signal.SIGHUP)
            elif kind == "pty_close":
                os.close(leader)
                leader = None
            child.wait(timeout=5)
            self.evidence.append(
                {"viewer_event": kind, "exit": child.returncode, "response_seconds": time.monotonic() - started}
            )
        finally:
            if leader is not None:
                os.close(leader)

    def test_builder_and_slow_tester_survive_each_viewer_loss_then_complete_once(self):
        for stage in ("builder", "tester", "review_checkpoint"):
            self.hold(stage)
        self.start()
        approved = self.plan()
        # Two viewers using the same exact displayed token converge on one launch.
        command = actions.named(approved, self.run.workspace, self.run.run_dir)
        with ThreadPoolExecutor(2) as pool:
            pending = [pool.submit(self.run.dispatch_durable, command, view=approved) for _ in range(2)]
            accepted = []
            for result in pending:
                try:
                    accepted.append(result.result())
                except taskrun.TaskRunError as error:
                    self.assertIn("run lock", str(error))
        self.assertTrue(accepted)
        self.assertEqual(1, len({receipt["launch_id"] for receipt in accepted}))
        self.receipts.extend(accepted)
        bound = self.bound(accepted[0])
        before = self.at_stage("builder")
        self.assertEqual(bound["binding"]["controller_id"], before["execution"]["controller_epoch"])
        identity = self.attempts(before)
        epoch = before["execution"]["controller_epoch"]
        for kind in ("quit", "ctrl_d", "sighup", "sigkill", "pty_close", "ssh_disconnect"):
            with self.subTest(event=kind):
                self.leave(kind)
                after = self.run.status()
                self.assertTrue(actions.working(after))
                self.assertEqual(identity, self.attempts(after))
                self.assertEqual(epoch, after["execution"]["controller_epoch"])
        self.release("builder")
        tested = self.at_any_stage(("tester", "review_checkpoint"))
        edited = {name: (self.workspace / name).read_bytes() for name in ("greet.py", "test_greet.py", "README.md")}
        self.leave("ctrl_d")
        self.assertEqual(self.attempts(tested), self.attempts(self.run.status()))
        self.assertEqual(edited, {name: (self.workspace / name).read_bytes() for name in edited})
        for stage in ("tester", "review_checkpoint"):
            if self.gates[stage][0].exists():
                self.release(stage)
        done = self.wait(lambda view: not actions.working(view))
        # Some unit boundaries are ready rather than terminal: only take a current continue offer.
        for _ in range(8):
            if done.get("done"):
                break
            self.assertEqual("continue", done["needs"]["kind"], done)
            self.dispatch(done)
            done = self.wait(lambda view: not actions.working(view))
        self.assertTrue(done["done"], done)
        self.assertTrue(done["delivery"]["verified_complete"], done.get("delivery"))
        self.assertEqual(1, sum(stage == "builder" for stage, _, _ in self.attempts(done)))

    def test_worker_loss_retains_the_accepted_attempt_and_read_only_reconnect_does_not_replay(self):
        self.hold("requirements_gather")
        self.start()
        before = self.at_stage("requirements_gather")
        service = services.UserServices(env=self.env).inspect(before["execution"]["launch_id"])
        self.assertTrue(service["checked"])
        self.assertGreater(service["pid"], 1)
        os.kill(service["pid"], signal.SIGKILL)
        after = self.wait(lambda view: (view.get("controller") or {}).get("kind") != "running")
        self.assertFalse(after["done"])
        self.assertEqual(self.attempts(before), self.attempts(after))
        for _ in range(3):
            self.assertEqual(self.attempts(before), self.attempts(self.run.status()))
        self.assertNotEqual("TASK_COMPLETE", after["status"])

    def test_idle_unit_boundary_reattachment_inspects_without_dispatching(self):
        self.start()
        plan = self.plan()
        offered = actions.named(plan, self.run.workspace, self.run.run_dir)
        # Explicit operator unit stop, using the public CLI, creates a ready
        # boundary rather than an active stage. No client infers this flag.
        operator = actions.NamedCommand([*offered.argv, "--unit", "autoplanner"], offered.env)
        self.dispatch(plan, operator)
        before = self.wait(lambda value: (value.get("controller") or {}).get("kind") == "ready")
        self.assertFalse((self.workspace / "greet.py").exists())
        child, leader = self.viewer(until=b"? Press Enter to continue")
        try:
            os.write(leader, b"/details\r/quit\r")
            screen, deadline = bytearray(), time.monotonic() + 5
            while child.poll() is None:
                self.assertLess(time.monotonic(), deadline, "Idle viewer did not detach after /quit")
                if select.select([leader], [], [], 0.05)[0]:
                    try:
                        screen.extend(os.read(leader, 65536))
                    except OSError:  # the child closed its controlling terminal
                        break
            child.wait(timeout=1)
            self.assertEqual(2, child.returncode)
            after = self.run.status()
            self.assertEqual(self.attempts(before), self.attempts(after))
            self.assertEqual(before["execution"]["controller_epoch"], after["execution"]["controller_epoch"])
            self.assertFalse((self.workspace / "greet.py").exists())
        finally:
            os.close(leader)

    def test_active_tabs_keep_drafts_and_the_original_builder_running(self):
        self.start("waiting-plan")
        waiting, plan = self.run, self.plan()
        waiting_attempts = self.attempts(plan)
        self.hold("builder")
        self.start()
        self.dispatch(self.plan())
        building = self.at_stage("builder")
        rows = chat.History(self.workspace, command=CORE, env=self.env).list()
        number = next(index for index, row in enumerate(rows, 1) if row["run_dir"] == str(waiting.run_dir))
        screen = TerminalScreen(
            [*CORE, "chat", "--workspace", str(self.workspace), "--run-dir", str(self.run.run_dir)],
            cwd=self.workspace,
            env=self.env,
            cols=120,
            rows=34,
            tmux=require_tmux(self),
        )
        self.addCleanup(screen.close)
        screen.wait_for("ctrl-d detaches")
        screen.type(f"/open {number}")
        screen.keys("Enter")
        screen.wait_for("Approve this plan")
        screen.type("B draft 你好")
        screen.keys("Left")
        switched_at = time.monotonic()
        screen.keys("C-Left")
        screen.wait_for(lambda shown: "ctrl-d detaches" in shown and composer_text(shown) == "")
        self.evidence.append({"active_tab_switch_ms": (time.monotonic() - switched_at) * 1000})
        self.assertEqual(building["execution"]["controller_epoch"], self.run.status()["execution"]["controller_epoch"])
        screen.type("A unsent draft")
        screen.keys("C-t")
        screen.wait_for("What do you want done?")
        self.assertEqual("", composer_text(screen.text()))
        screen.keys("Enter")  # cancel the local new-request composer
        screen.wait_for(lambda shown: "ctrl-d detaches" in shown and composer_text(shown) == "A unsent draft")
        screen.keys("C-Right")
        screen.wait_for(lambda shown: "Approve this plan" in shown and composer_text(shown) == "B draft 你好")
        screen.type("X")
        shown = screen.wait_for(lambda shown: composer_text(shown) == "B draft 你X好")
        self.evidence.append({"terminal_active_switch": shown})
        self.release("builder")
        self.wait(lambda value: value.get("done"))
        shown = screen.wait_for(
            lambda shown: "F8: 1 new alert" in shown and composer_text(shown) == "B draft 你X好",
            what="background completion badge without taking over the other run's draft",
        )
        self.assertNotIn("New attention:", shown, "the inbox alert must not be copied into the conversation")
        self.assertEqual("B draft 你X好", composer_text(shown), "completion must not steal the other run's draft")
        screen.keys("F8")
        screen.wait_for(
            lambda shown: "ATTENTION" in shown and "[unread] Run finished; inspect evidence" in shown,
            what="the completed outcome remains unread and discoverable in the inbox",
        )
        screen.keys("Escape")
        screen.wait_for(
            lambda shown: "ATTENTION" not in shown and composer_text(shown) == "B draft 你X好",
            what="leaving the inbox restores the exact draft",
        )
        current = waiting.status()
        self.evidence.append({"waiting_after_background_completion": current})
        self.assertEqual(self.attempts(current), waiting_attempts)
        # Both chats deliberately share this folder. The other Builder changed
        # its source, so the old approval must expire even though the terminal
        # preserves the unsent draft. Independent projects are covered below.
        self.assertNotEqual(plan["chat"]["context"], current["chat"]["context"])
        self.assertEqual(plan["displayed_plan"], current["displayed_plan"])
        self.assertEqual(building["execution"]["controller_epoch"], self.run.status()["execution"]["controller_epoch"])
        screen.keys("C-u")
        screen.type("/quit")
        screen.keys("Enter")
        self.assertEqual(2, screen.exit_status())
        self.assertTrue(self.run.status()["done"])

    def test_three_projects_two_viewers_share_attention_without_replaying_a_stale_approval(self):
        # Independent projects let one Builder work while another project's plan is answered.
        # Install the scoped gate before any run starts, keeping one identical transport for all viewers.
        completed_workspace = self.workspace
        fixture_root = completed_workspace.parent
        self.env["AUTOCODE_ATTENTION_HOME"] = str(fixture_root / "attention")
        completed_env = self.env.copy()
        projects = {}
        for name in ("waiting-b", "building-a"):
            workspace = fixture_root / name
            subprocess.run(
                ["git", "clone", "--quiet", "--local", "--no-hardlinks", str(completed_workspace), str(workspace)],
                check=True,
                capture_output=True,
            )
            projects[name] = workspace
        self.hold("builder", run_workspace=projects["building-a"])

        self.start("completed-c")
        completed = self.run
        self.dispatch(self.plan())
        original_completion = self.wait(lambda value: value.get("done"))
        self.workspace = projects["waiting-b"]
        self.start("waiting-b")
        waiting, original_plan = self.run, self.plan()
        self.workspace = projects["building-a"]
        self.start("building-a")
        building = self.run
        self.dispatch(self.plan())
        held = self.at_stage("builder")

        def terminal(run, env):
            screen = TerminalScreen(
                [*CORE, "chat", "--workspace", str(run.workspace), "--run-dir", str(run.run_dir)],
                cwd=run.workspace,
                env=env,
                cols=120,
                rows=34,
                tmux=require_tmux(self),
            )
            self.addCleanup(screen.close)
            return screen

        first = terminal(completed, completed_env)
        first.wait_for("Anything else?")
        listings = chat.History(completed.workspace, command=CORE, env=completed_env).list()
        waiting_number = next(
            number for number, row in enumerate(listings, 1) if row["run_dir"] == str(waiting.run_dir)
        )
        first.type(f"/open {waiting_number}")
        first.keys("Enter")
        first.wait_for("Approve this plan")
        first.paste("B draft 你好")
        first.keys("Left", "F8")
        first.wait_for("Plan approval needed")
        first.wait_for("inspect evidence")
        # Completion sorts after the only pending decision; select it explicitly.
        first.keys("Down", "a")
        first.wait_for("Alert acknowledged")
        first.keys("Escape")
        first.wait_for(lambda shown: "Approve this plan" in shown and composer_text(shown) == "B draft 你好")
        first.type("X")
        first.wait_for(lambda shown: composer_text(shown) == "B draft 你X好")
        current_plan = waiting.status()
        self.assertEqual(original_plan["needs"], current_plan["needs"])
        self.assertEqual(self.attempts(original_plan), self.attempts(current_plan))
        self.assertEqual("acknowledged", completed.status()["attention"]["acknowledgement"]["state"])
        self.assertEqual(self.attempts(original_completion), self.attempts(completed.status()))
        self.assertEqual(held["execution"]["controller_epoch"], building.status()["execution"]["controller_epoch"])

        second = terminal(completed, completed_env)
        second.wait_for("Anything else?")
        second.keys("F8")
        second.wait_for("[acknowledged]")
        self.assertEqual("B draft 你X好", composer_text(first.text()))
        second.keys("Escape")
        listings = chat.History(completed.workspace, command=CORE, env=completed_env).list()
        waiting_number = next(
            number for number, row in enumerate(listings, 1) if row["run_dir"] == str(waiting.run_dir)
        )
        second.type(f"/open {waiting_number}")
        second.keys("Enter")
        second.wait_for("Approve this plan")
        second.type("y")
        second.keys("Enter")
        second.wait_for("Anything else?", 120)
        accepted = waiting.status()
        self.assertTrue(accepted["done"])
        self.assertEqual(1, sum(stage == "builder" for stage, _, _ in self.attempts(accepted)))
        # The other viewer still holds the former approval prompt. It must inspect before acting.
        first.keys("C-u")
        first.type("y")
        first.keys("Enter")
        stale = first.wait_for("Anything else?")
        self.assertIn("plan changed while", stale.lower())
        self.assertEqual(self.attempts(accepted), self.attempts(waiting.status()))
        self.assertTrue(actions.working(building.status()), "the other project's Builder remains held")
        self.release("builder")
        final = self.wait(lambda value: value.get("done"))
        self.assertEqual(1, sum(stage == "builder" for stage, _, _ in self.attempts(final)))
        self.evidence.append({"matrix": ["S06", "S07", "S10", "S14"], "stale_viewer": stale, "view": final})
        for screen in (first, second):
            screen.keys("C-d")
            self.assertEqual(0, screen.exit_status(), "both viewers are leaving a completed chat")

    def test_fresh_full_screen_launch_detaches_and_is_found_through_public_listings(self):
        self.hold("requirements_gather")
        child, leader = self.viewer(fresh=True)
        try:
            deadline = time.monotonic() + 30
            while True:
                listed = subprocess.run(
                    [*CORE, "worker", "launches", "--workspace", str(self.workspace)],
                    env=self.env,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                )
                receipts = json.loads(listed.stdout)["launches"]
                if receipts and receipts[0].get("ready"):
                    break
                self.assertLess(time.monotonic(), deadline, "Fresh launch binding did not become observable")
                time.sleep(0.05)
            self.receipts.extend(receipts)
            binding = receipts[0]["binding"]
            self.run = taskrun.TaskRun(
                Path(binding["workspace"]), Path(binding["run_dir"]), command=tuple(CORE), env=self.env, timeout=10
            )
            reply = subprocess.run(
                [*CORE, "runs", "--workspace", str(self.run.workspace), "--json"],
                env=self.env,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            rows = json.loads(reply.stdout)["runs"]
            self.assertEqual(1, len(rows))
            self.assertEqual(str(self.run.run_dir), rows[0]["run_dir"])
            before = self.at_stage("requirements_gather")
            os.write(leader, b"/quit\r")
            child.wait(timeout=5)
            self.assertEqual(2, child.returncode)
            after = self.run.status()
            self.assertTrue(actions.working(after))
            self.assertEqual(self.attempts(before), self.attempts(after))
            self.release("requirements_gather")
            waiting = self.wait(lambda view: not actions.working(view))
            self.assertFalse(waiting["done"])
        finally:
            os.close(leader)

    def test_worker_loss_after_edits_keeps_source_routes_and_unfinished_verification(self):
        for stage in ("tester", "review_checkpoint"):
            self.hold(stage)
        self.start()
        self.dispatch(self.plan())
        before = self.at_any_stage(("tester", "review_checkpoint"))
        files = {name: (self.workspace / name).read_bytes() for name in ("greet.py", "test_greet.py", "README.md")}
        observed = services.UserServices(env=self.env).inspect(before["execution"]["launch_id"])
        self.assertTrue(observed["checked"])
        self.assertGreater(observed["pid"], 1)
        os.kill(observed["pid"], signal.SIGKILL)
        after = self.wait(lambda view: (view.get("controller") or {}).get("kind") != "running")
        self.assertFalse(after["done"])
        self.assertIsNone(after.get("delivery"))
        self.assertEqual(before["routes"], after["routes"])
        self.assertEqual(self.attempts(before), self.attempts(after))
        self.assertEqual(files, {name: (self.workspace / name).read_bytes() for name in files})

    def test_repeated_ctrl_c_only_requests_a_boundary_pause(self):
        self.hold("requirements_gather")
        self.start()
        before = self.at_stage("requirements_gather")
        child, leader = self.viewer()
        captured, stopped = bytearray(), threading.Event()

        def drain():
            while not stopped.is_set():
                if select.select([leader], [], [], 0.1)[0]:
                    try:
                        chunk = os.read(leader, 65536)
                    except OSError:
                        return
                    if not chunk:
                        return
                    captured.extend(chunk)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            attributes = termios.tcgetattr(leader)
            signal_lines = [
                line
                for line in Path(f"/proc/{child.pid}/status").read_text().splitlines()
                if line.startswith(("SigIgn:", "SigBlk:", "SigCgt:"))
            ]
            self.evidence.append(
                {
                    "viewer_pid": child.pid,
                    "foreground_pgid": os.tcgetpgrp(leader),
                    "isig": bool(attributes[3] & termios.ISIG),
                    "vintr": bytes(attributes[6][termios.VINTR]).hex(),
                    "signals": signal_lines,
                }
            )
            self.assertEqual(child.pid, os.tcgetpgrp(leader))
            self.assertTrue(attributes[3] & termios.ISIG)
            self.assertEqual(b"\x03", attributes[6][termios.VINTR])
            os.write(leader, b"\x03")

            def queued(view):
                self.assertIsNone(child.poll(), "TUI exited during the pause request; see captured terminal")
                return (view.get("pause") or {}).get("requested") is True

            self.wait(queued)
            os.write(leader, b"\x03\x03")
            after = self.run.status()
            self.assertIsNone(child.poll())
            self.assertTrue(actions.working(after))
            self.assertEqual(self.attempts(before), self.attempts(after))
            self.release("requirements_gather")
            paused = self.wait(lambda view: not actions.working(view))
            self.assertFalse(paused["done"])
            self.assertNotEqual("RUNNING", paused["status"])
            os.write(leader, b"\x04")
            child.wait(timeout=5)
        finally:
            stopped.set()
            reader.join(timeout=1)
            folder = Path(os.environ["AUTOCODE_WORKER_EVIDENCE"])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / (self._testMethodName + "-terminal.raw")).write_bytes(captured[-20000:])
            os.close(leader)

    # Remote CLI jobs over SSH (#4380). Each case below drives the run through SSH_CORE, so every
    # status read, inspection and action is a fresh SSH connection, and records one evidence matrix row.

    def remote(self, **extra):
        """A second task-run handle on the same run, as another SSH session holds one."""
        return taskrun.TaskRun(
            self.run.workspace, self.run.run_dir, command=SSH_CORE, env={**self.env, **extra}, timeout=60
        )

    def launches(self, *, run_dir=True, env=None):
        reply = subprocess.run(
            [
                *SSH_CORE,
                "worker",
                "launches",
                "--workspace",
                str(self.run.workspace if run_dir else self.workspace),
                *(("--run-dir", str(self.run.run_dir)) if run_dir else ()),
            ],
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return json.loads(reply.stdout)["launches"]

    def finish(self):
        """Follow the run to its end, taking only the view's own continue offers at ready boundaries."""
        done = self.wait(lambda view: not actions.working(view))
        for _ in range(8):
            if done.get("done"):
                break
            self.assertEqual("continue", (done.get("needs") or {}).get("kind"), summary(done))
            self.dispatch(done)
            done = self.wait(lambda view: not actions.working(view))
        self.assertTrue(done["done"], summary(done))
        return done

    def drop_viewer(self, until):
        """Open the terminal chat over SSH, wait for it to draw, then lose the connection."""
        child, leader = self.viewer(ssh=True, until=until)
        try:
            child.kill()
            child.wait(timeout=5)
        finally:
            os.close(leader)
        self.evidence.append({"viewer_event": "ssh_disconnect", "exit": child.returncode})

    def unreached(self, marker):
        """Wait until the remote shell whose connection dropped is gone, so its command can no longer run."""
        self.assertTrue(marker.exists(), "the remote shell never started")
        deadline = time.monotonic() + 30
        while subprocess.run(["pgrep", "-f", str(marker)], capture_output=True).returncode == 0:
            self.assertLess(time.monotonic(), deadline, "the dropped session's remote shell kept running")
            time.sleep(0.1)
        self.assertFalse(Path(str(marker) + ".ran").exists(), "the dropped session's command ran after all")

    @staticmethod
    def stages(view):
        return dict(Counter(stage for stage, _, _ in PersistentHost.attempts(view)))

    @staticmethod
    def plan_approvals(view):
        return [row.get("contract_token") for row in view.get("approvals") or [] if row.get("kind") == "plan"]

    def custody(self, since=None):
        """This user's connection-check custody store, for evidence: its pending record, its status and,
        with ``since``, every record written after that time."""
        root = custody.store_root(self.env)
        pending = root / "pending.json"
        recent = {}
        if since is not None and root.is_dir():
            for path in sorted(root.iterdir()):
                if path.is_file() and path.stat().st_mtime >= since:
                    try:
                        recent[path.name] = json.loads(path.read_text() or "null")
                    except ValueError:
                        recent[path.name] = path.read_text()[:400]
        return {
            "store": str(root),
            "files": len(list(root.iterdir())) if root.is_dir() else None,
            "pending": json.loads(pending.read_text()) if pending.is_file() else None,
            "status": custody.status(),
            "recent": recent,
        }

    def matrix(self, case, view, *, simulated=(), **facts):
        """One row of the qualification matrix: host, lifetime mode, identities, dispatch counts, outcome."""
        launches = self.launches()
        row = {
            "case": case,
            "connection": "real loopback SSH (OpenSSH) to this host",
            "simulated": list(simulated),
            "host": services.UserServices(env=self.env).capability(),
            "execution": view.get("execution"),
            "workspace": view.get("workspace"),
            "run_dir": view.get("run_dir"),
            "worktree": view.get("worktree"),
            "launches": [
                {key: launch.get(key) for key in ("launch_id", "phase", "dispatch_count", "ready", "reason")}
                for launch in launches
            ],
            "provider_attempts": self.stages(view),
            "plan_approvals": self.plan_approvals(view),
            "status": view.get("status"),
            "done": view.get("done"),
            "verified_complete": (view.get("delivery") or {}).get("verified_complete"),
            **facts,
        }
        self.evidence.append({"matrix": row})
        # Also in the job log, which stays readable where the uploaded evidence is not.
        print("MATRIX " + json.dumps(row, sort_keys=True), file=sys.stderr)
        return row

    def test_s1_a_build_started_over_ssh_survives_the_connection_drop_and_completes_once(self):
        self.hold("builder")
        self.start("ssh-build", command=SSH_CORE)
        self.dispatch(self.plan())
        before = self.at_stage("builder")
        place = {key: before.get(key) for key in ("workspace", "run_dir", "worktree")}
        launched = [row["launch_id"] for row in self.launches()]
        self.drop_viewer(b"ctrl-d detaches")
        # Reconnecting is a read: the same launch and controller, the same attempt, no new launch.
        after = self.run.status()
        self.assertTrue(actions.working(after))
        self.assertEqual(place, {key: after.get(key) for key in place})
        self.assertEqual(self.attempts(before), self.attempts(after))
        for key in ("launch_id", "controller_epoch"):
            self.assertEqual(before["execution"][key], after["execution"][key])
        self.assertEqual(launched, [row["launch_id"] for row in self.launches()])
        self.release("builder")
        done = self.finish()
        self.assertEqual(place, {key: done.get(key) for key in place})
        self.assertTrue(done["delivery"]["verified_complete"], done.get("delivery"))
        self.assertEqual(1, self.stages(done).get("builder"))
        self.matrix(
            "S1 disconnect during a build",
            done,
            reconnect={"launch_id": after["execution"]["launch_id"], "launches_before": launched},
        )

    def test_s2_a_plan_awaiting_approval_survives_the_disconnect_and_builds_once_for_the_shown_plan(self):
        self.start("ssh-approval", command=SSH_CORE)
        shown = self.plan()
        token = actions.approval_token(shown)
        launched = [row["launch_id"] for row in self.launches()]
        self.drop_viewer(b"Approve this plan")
        for _ in range(2):
            again = self.run.status()
            self.assertFalse(actions.working(again))
            self.assertEqual(shown["needs"], again["needs"])
            self.assertEqual(token, actions.approval_token(again))
            self.assertEqual(shown["observation"]["checkpoint_token"], again["observation"]["checkpoint_token"])
            self.assertEqual(self.attempts(shown), self.attempts(again))
            self.assertNotIn("builder", self.stages(again))
        self.assertEqual(launched, [row["launch_id"] for row in self.launches()])
        self.dispatch(again)
        done = self.finish()
        self.assertEqual(1, self.stages(done).get("builder"))
        self.assertEqual([token], self.plan_approvals(done))
        self.matrix("S2 disconnect at plan approval", done, shown_token=token, launches_before=launched)

    def test_s3_lost_launch_and_approval_replies_are_accounted_for_once(self):
        marker = self.workspace.parent / "ssh-dropped-start"
        destination = self.workspace / ".autocode" / "runs" / "ssh-lost-replies"
        offer = next(
            row
            for row in json.loads(
                subprocess.run(
                    [*SSH_CORE, "modes", "list", "--json"], env=self.env, capture_output=True, text=True, check=True
                ).stdout
            )["execution"]["modes"]
            if row["id"] == "durable_local"
        )
        task = ["--brief", BRIEF, "--in-place", *FIXTURE_OPTIONS, "--max-parallel-builders", "1"]
        start = actions.worker_transport(offer, task, self.workspace, destination, fresh=True)
        dropped = {**self.env, "WORKER_SSH_DROP": "before_admission", "WORKER_SSH_MARKER": str(marker)}
        lost = subprocess.run([*SSH_CORE, *start], env=dropped, capture_output=True, text=True, timeout=60)
        self.assertEqual(255, lost.returncode, lost.stderr)
        self.unreached(marker)
        # Never received: nothing was recorded, so the current offer is simply submitted.
        self.run = taskrun.TaskRun(self.workspace, destination, command=SSH_CORE, env=self.env, timeout=60)
        self.assertEqual([], self.launches(run_dir=False))
        self.assertFalse(destination.exists())
        self.start("ssh-lost-replies", command=SSH_CORE)
        shown = self.plan()
        token = actions.approval_token(shown)
        approve = actions.named(shown, self.run.workspace, self.run.run_dir)
        launched = [row["launch_id"] for row in self.launches()]

        marker = self.workspace.parent / "ssh-dropped-approval"
        with self.assertRaises(taskrun.TaskRunError):
            self.remote(WORKER_SSH_DROP="before_admission", WORKER_SSH_MARKER=str(marker)).dispatch_durable(
                approve, view=shown
            )
        self.unreached(marker)
        unchanged = self.run.status()
        self.assertEqual(shown["needs"], unchanged["needs"])
        self.assertEqual(shown["observation"]["checkpoint_token"], unchanged["observation"]["checkpoint_token"])
        self.assertEqual(launched, [row["launch_id"] for row in self.launches()])

        # Received, reply lost: the launch is listed and reconciled; repeating the same request is that launch.
        with self.assertRaises(taskrun.TaskRunError):
            self.remote(WORKER_SSH_DROP="reply").dispatch_durable(approve, view=shown)
        received = [row for row in self.launches() if row["launch_id"] not in launched]
        self.assertEqual(1, len(received), received)
        self.assertEqual(1, received[0]["dispatch_count"])
        self.receipts.extend(received)
        repeated = self.run.dispatch_durable(approve, view=shown)
        self.assertEqual(received[0]["launch_id"], repeated["launch_id"])
        self.assertEqual(1, repeated["dispatch_count"])
        self.bound(repeated)
        done = self.finish()
        self.assertEqual(1, self.stages(done).get("builder"))
        self.assertEqual([token], self.plan_approvals(done))
        self.assertEqual(1, sum(row["launch_id"] == repeated["launch_id"] for row in self.launches()))
        self.matrix(
            "S3 lost launch and approval replies",
            done,
            simulated=["the lost reply is discarded by the client fixture after the remote command ends"],
            lost_start_left_no_launch=True,
            reconciled_launch=received[0],
        )

    def revisable(self):
        """Let the offline Planner revise its plan for FEEDBACK (tests.test_intervention_plan_feedback_cli)."""
        provider = Path(self.env["PATH"].split(os.pathsep)[0]) / "codex"
        marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
        amendment = (
            "    feedback_rows = [row for row in data.get('requirement_trace_rows', [])\n"
            f"                     if row.get('source_quote') == {FEEDBACK!r}]\n"
            "    if stage == 'draft_plan' and feedback_rows:\n"
            "        report['requirements_rerun'] = ''\n"
            "        report['requirement_trace'].extend(\n"
            "            _trace((row['requirement_id'], 'Python standard library only'))[0] for row in feedback_rows)\n"
        )
        source = provider.read_text()
        self.assertIn(marker, source)
        provider.write_text(source.replace(marker, amendment + marker, 1))

    def test_s4_two_ssh_sessions_on_one_gate_make_one_transition(self):
        self.revisable()
        self.start("ssh-two-sessions", command=SSH_CORE, options=("--adaptive-planning",))
        first = self.plan()
        other = self.remote()
        seen = other.status()
        feedback = actions.message(
            seen, FEEDBACK, (seen.get("chat") or {}).get("context"), other.workspace, other.run_dir
        )
        sent = other.dispatch_durable(feedback, view=seen)
        self.receipts.append(sent)
        self.bound(sent)
        revised = self.plan()
        self.assertNotEqual(first["observation"]["checkpoint_token"], revised["observation"]["checkpoint_token"])
        # The first session still shows the earlier plan: its approval is refused and changes nothing.
        with self.assertRaises(taskrun.TaskRunError) as stale:
            self.run.dispatch_durable(actions.named(first, self.run.workspace, self.run.run_dir), view=first)
        refreshed = self.run.status()
        self.assertEqual(revised["needs"], refreshed["needs"])
        self.assertNotIn("builder", self.stages(refreshed))
        self.assertEqual([], self.plan_approvals(refreshed))
        # The refused request left no receipt behind for `worker launches` to list.
        listed = self.launches()
        self.assertTrue(listed)
        self.assertEqual([1] * len(listed), [launch["dispatch_count"] for launch in listed])
        # Both sessions then approve the current plan at once: one transition, one build.
        command = actions.named(refreshed, self.run.workspace, self.run.run_dir)
        with ThreadPoolExecutor(2) as pool:
            pending = [pool.submit(handle.dispatch_durable, command, view=refreshed) for handle in (self.run, other)]
            accepted = []
            for result in pending:
                try:
                    accepted.append(result.result())
                except taskrun.TaskRunError as error:
                    self.assertIn("run lock", str(error))
        self.assertTrue(accepted)
        self.assertEqual(1, len({receipt["launch_id"] for receipt in accepted}))
        self.receipts.extend(accepted)
        self.bound(accepted[0])
        done = self.finish()
        self.assertEqual(1, self.stages(done).get("builder"))
        self.assertEqual([actions.approval_token(refreshed)], self.plan_approvals(done))
        self.assertTrue(other.status()["done"], "the other session sees the result on refresh")
        self.matrix(
            "S4 two sessions on one gate",
            done,
            stale_refusal=str(stale.exception)[-400:],
            accepted_launches=sorted({receipt["launch_id"] for receipt in accepted}),
        )

    def test_s5_worker_loss_is_interrupted_work_a_fresh_ssh_session_inspects_without_replay(self):
        for stage in ("tester", "review_checkpoint"):
            self.hold(stage)
        self.start("ssh-worker-loss", command=SSH_CORE, options=("--max-cost-usd", "7", "--max-planning-calls", "19"))
        self.dispatch(self.plan())
        before = self.at_any_stage(("tester", "review_checkpoint"))
        files = {name: (self.workspace / name).read_bytes() for name in ("greet.py", "test_greet.py", "README.md")}
        observed = services.UserServices(env=self.env).inspect(before["execution"]["launch_id"])
        self.assertTrue(observed["checked"])
        os.kill(observed["pid"], signal.SIGKILL)
        lost = self.wait(lambda view: (view.get("controller") or {}).get("kind") != "running")
        launched = [row["launch_id"] for row in self.launches()]
        reads = [self.run.status() for _ in range(3)]
        for view in reads:
            self.assertFalse(actions.working(view))
            self.assertFalse(view["done"])
            self.assertIsNone(view.get("delivery"))
            self.assertEqual(self.attempts(before), self.attempts(view))
            self.assertEqual(before["routes"], view["routes"])
            self.assertEqual(before["approvals"], view["approvals"])
            self.assertEqual(7, view["cost"]["cap_usd"])
            self.assertEqual(19, view["planning_calls"]["cap"])
            self.assertEqual(lost["observation"]["checkpoint_token"], view["observation"]["checkpoint_token"])
        self.assertEqual(launched, [row["launch_id"] for row in self.launches()])
        self.assertEqual(files, {name: (self.workspace / name).read_bytes() for name in files})
        interrupted = reads[-1]
        # The view offers the next step itself; nothing waits on the person.
        self.assertEqual("continue", (interrupted.get("needs") or {}).get("kind"), summary(interrupted))
        # Taking that offer resumes the run (#4394): the lost Tester attempt runs again, nothing already
        # finished is replayed, and the task completes. A hold not yet reached is lifted so it can't block.
        for ready, _gate in self.gates.values():
            ready.touch(exist_ok=True)
        print("S5 CLEANUP EVIDENCE " + json.dumps(self.cleanup_evidence(), default=str), file=sys.stderr)
        done = self.finish()
        self.assertTrue((done.get("delivery") or {}).get("verified_complete"), summary(done))
        finished = ("requirements_gather", "draft_plan", "review_plan", "builder")
        self.assertEqual(
            [self.stages(before).get(stage) for stage in finished],
            [self.stages(done).get(stage) for stage in finished],
            summary(done),
        )
        self.assertEqual(7, done["cost"]["cap_usd"])
        self.assertEqual(19, done["planning_calls"]["cap"])
        self.matrix(
            "S5 worker loss during a provider attempt",
            done,
            simulated=["the worker is lost by SIGKILL of the service's main process"],
            interrupted={key: interrupted.get(key) for key in ("status", "needs", "controller", "pause", "recovery")},
            custody=self.custody(),
        )

    def cleanup_evidence(self):
        """Diagnostic only: what the interrupted attempt's own cleanup proof reads, for the job log."""
        import autocode_interrupted_review_proof as review_proof
        import autocode_supervision as supervision

        state = json.loads((Path(self.run.run_dir) / "state.json").read_text())
        record = state.get("active_stage") or {}
        try:
            observed = supervision.observe(record.get("supervision"))
            settled = review_proof.proof(state, self.workspace, observed)
        except Exception as error:  # noqa: BLE001 - a diagnostic reports whatever stopped it
            return {"error": repr(error)}
        return {
            "stage": record.get("stage"),
            "observed": observed,
            "proof": None if settled is None else settled["cleanup"],
            "execution": state.get("execution"),
        }

    def test_s6_a_host_without_a_reachable_user_manager_explains_itself_and_keeps_owned_runs(self):
        unsupported = {**self.env, "WORKER_SSH_UNSET": "XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS"}
        listed = subprocess.run(
            [*SSH_CORE, "modes", "list", "--json"], env=unsupported, capture_output=True, text=True, check=True
        )
        offer = next(row for row in json.loads(listed.stdout)["execution"]["modes"] if row["id"] == "durable_local")
        self.assertFalse(offer["available"], offer)
        self.assertTrue(offer["reason"])
        destination = self.workspace / ".autocode" / "runs" / "ssh-unsupported"
        with self.assertRaises(taskrun.TaskRunError) as client:
            taskrun.TaskRun.start_durable(
                self.workspace, destination, BRIEF, command=SSH_CORE, env=unsupported, options=FIXTURE_OPTIONS
            )
        self.assertIn(offer["reason"], str(client.exception))
        refused = subprocess.run(
            [
                *SSH_CORE,
                "worker",
                "launch",
                "--workspace",
                str(self.workspace),
                "--run-dir",
                str(destination),
                "--checkpoint",
                "-",
                "--",
                "--brief",
                BRIEF,
                "--in-place",
                *FIXTURE_OPTIONS,
            ],
            env=unsupported,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(2, refused.returncode, refused.stdout)
        self.assertIn(offer["reason"], refused.stderr)
        self.run = taskrun.TaskRun(self.workspace, destination, command=SSH_CORE, env=self.env, timeout=60)
        self.assertEqual([], self.launches(run_dir=False))
        self.assertFalse(destination.exists())
        # The ordinary owned run keeps its documented lifetime: it runs within the call to its first stop.
        before = self.custody()
        since = time.time()
        try:
            self.run = taskrun.TaskRun.start(
                self.workspace, BRIEF, options=FIXTURE_OPTIONS, command=SSH_CORE, env=unsupported, timeout=300
            )
        except taskrun.TaskRunError as error:
            process = error.process
            self.fail(
                json.dumps(
                    {
                        "error": str(error),
                        "stderr": process.stderr[-4000:] if process else None,
                        "custody_before": before,
                        "custody_after": self.custody(since),
                    },
                    indent=1,
                    default=str,
                )
            )
        view = self.run.status()
        self.assertEqual({"version": 1, "mode": "owned", "detach_supported": False}, view["execution"])
        self.assertFalse(actions.working(view))
        self.assertFalse(view["done"])
        self.matrix(
            "S6 unsupported host",
            view,
            simulated=["the user manager is made unreachable by removing XDG_RUNTIME_DIR and the bus address"],
            advertised=offer,
            client_refusal=str(client.exception)[-400:],
            launch_refusal=refused.stderr[-400:],
        )
