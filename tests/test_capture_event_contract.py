"""Capture's native event must retain the full receipt used for authentication."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_opencode as opencode
import autocode_stage_context as stage_context
import autocode_support as support
import autocode_tool_handoff as tool_handoff
from providers.command import CommandProvider
from units import autoplanner


class CaptureEventContractTests(unittest.TestCase):
    def test_reprinted_receipt_and_inert_capture_tokens_never_authenticate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = root / ".autocode/evidence/check.json"
            path.parent.mkdir(parents=True)
            raw = path.with_suffix(".log")
            raw.write_text("ok\n")
            receipt = {
                "command": ["python3", "-c", "print('ok')"],
                "exit_code": 0,
                "full_output": str(raw),
                "full_output_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            }
            path.write_text(json.dumps(receipt))
            events = root / "events.jsonl"
            check = {"command": shlex.join(receipt["command"]), "exit_code": 0, "evidence_ref": str(path)}
            direct = shlex.join(
                [
                    sys.executable,
                    str(Path(support.__file__).parent / "autocode.py"),
                    "capture",
                    "--output",
                    str(path),
                    "--",
                    *receipt["command"],
                ]
            )
            for kind in ("command_execution", "tool_output"):
                for command in (
                    f"cat {shlex.quote(str(path))}",
                    f"printf '%s' fake; : capture --output {shlex.quote(str(path))}",
                    f"echo 'capture --output {path}'",
                    f"printf '%s' fake # {direct}",
                    f"{direct}; cat {shlex.quote(str(path))}",
                    f"{direct} | cat {shlex.quote(str(path))}",
                    f"{direct} | grep --regexp='.*' {shlex.quote(str(path))}",
                    f"{direct} | grep -e'.*' {shlex.quote(str(path))}",
                    f"{direct} | /tmp/grep '.*'",
                    shlex.join(["/tmp/zsh", "-lc", direct]),
                    f"./autocode capture --output {shlex.quote(str(path))} -- {shlex.join(receipt['command'])}",
                    f"autocode capture --output {shlex.quote(str(path))} -- {shlex.join(receipt['command'])}",
                    f"./python {shlex.quote(str(Path(support.__file__).parent / 'autocode.py'))} capture --output {shlex.quote(str(path))} -- {shlex.join(receipt['command'])}",
                    f"python {shlex.quote(str(Path(support.__file__).parent / 'autocode.py'))} capture --output {shlex.quote(str(path))} -- {shlex.join(receipt['command'])}",
                    f"/tmp/python {shlex.quote(str(Path(support.__file__).parent / 'autocode.py'))} capture --output {shlex.quote(str(path))} -- {shlex.join(receipt['command'])}",
                    f"{shlex.quote(sys.executable)} /tmp/autocode.py capture --output {shlex.quote(str(path))} -- {shlex.join(receipt['command'])}",
                    f"PATH=/tmp {direct}",
                    f"$(printf echo) {direct}",
                ):
                    with self.subTest(kind=kind, command=command):
                        events.write_text(
                            json.dumps(
                                {
                                    "type": "item.completed",
                                    "item": {
                                        "type": kind,
                                        "command": command,
                                        "exit_code": 0,
                                        "aggregated_output": path.read_text(),
                                    },
                                }
                            )
                            + "\n"
                        )
                        with self.assertRaisesRegex(ValueError, "No independently executed Validator tool event"):
                            support.verify_checks([dict(check)], root, events)
            for command in (
                direct,
                shlex.join(["/bin/zsh", "-lc", direct]),
                shlex.join(["/bin/zsh", "-l", "-c", direct]),
                f"cd {shlex.quote(str(root))} && {direct}",
            ):
                with self.subTest(command=command):
                    events.write_text(
                        json.dumps(
                            {
                                "type": "item.completed",
                                "item": {
                                    "type": "command_execution",
                                    "command": command,
                                    "exit_code": 0,
                                    "aggregated_output": path.read_text(),
                                },
                            }
                        )
                        + "\n"
                    )
                    support.verify_checks([dict(check)], root, events)

    def test_resumed_receipt_requires_current_handoff_launcher(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = root / ".autocode/evidence/check.json"
            path.parent.mkdir(parents=True)
            raw = path.with_suffix(".log")
            raw.write_text("ok\n")
            receipt = {
                "command": ["python3", "-c", "print('ok')"],
                "exit_code": 0,
                "full_output": str(raw),
                "full_output_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            }
            path.write_text(json.dumps(receipt))
            events = root / "events.jsonl"
            check = {"command": shlex.join(receipt["command"]), "exit_code": 0, "evidence_ref": str(path)}
            current = shlex.split(tool_handoff.capture_command("raw"))
            self.assertEqual(current[:3], shlex.split(autoplanner.capture_command()))
            self.assertEqual(
                [sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"], current[:3]
            )
            for prefix, expected in (
                (current, True),
                (["/old/venv/bin/python", *current[1:]], False),
                ([current[0], "/old/install/autocode.py", *current[2:]], False),
                (["autocode", "capture", "--mode", "raw"], False),
            ):
                command = shlex.join([*prefix, "--output", str(path), "--", *receipt["command"]])
                events.write_text(
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "type": "command_execution",
                                "command": command,
                                "exit_code": 0,
                                "aggregated_output": path.read_text(),
                            },
                        }
                    )
                    + "\n"
                )
                with self.subTest(prefix=prefix):
                    if expected:
                        support.verify_checks([dict(check)], root, events)
                    else:
                        with self.assertRaisesRegex(ValueError, "use this stage's exact capture_command"):
                            support.verify_checks([dict(check)], root, events)

    def test_large_capture_authenticates_from_either_end_of_native_display(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            ref = ".autocode/evidence/large.json"
            argv = [sys.executable, "-c", "print('x' * 400000)"]
            capture = [sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"]
            command = capture + ["--mode", "raw", "--output", ref, "--", *argv]
            environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
            environment["AUTOCODE_OUTPUT_STORE"] = str(workspace / ".output-store")
            ran = subprocess.run(
                command,
                cwd=workspace,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=20,
            )
            self.assertEqual(0, ran.returncode)
            receipt = workspace / ref
            original = receipt.read_bytes()
            self.assertEqual("x" * 400000 + "\n", Path(json.loads(original)["full_output"]).read_text())
            events = workspace / "events.jsonl"
            for kind, display in (("head", ran.stdout[:8192]), ("tail", ran.stdout[-8192:])):
                with self.subTest(display=kind):
                    item = {
                        "type": "command_execution",
                        "id": "large",
                        "command": shlex.join(command),
                        "exit_code": 0,
                        "aggregated_output": display,
                    }
                    events.write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
                    check = {"command": shlex.join(argv), "exit_code": 0, "evidence_ref": ref}
                    try:
                        support.verify_checks([check], workspace, events)
                    except ValueError as error:
                        self.fail(f"The {kind} display lost capture authentication: {error}")
                    receipt.write_text(json.dumps({**json.loads(original), "duration_seconds": 0}))
                    with self.assertRaisesRegex(ValueError, "independently executed"):
                        support.verify_checks([check], workspace, events)
                    receipt.write_bytes(original)

    def test_native_and_configured_event_providers_explain_receipt_preservation(self):
        configured = CommandProvider(
            {
                "name": "event-fixture",
                "command": ["unused"],
                "output": "opencode_events",
                "roles": {
                    role: {"model": "fixture", "effort": "medium"}
                    for role in ("task_planner", "planner", "builder", "tester", "completion", "plan_reviewer")
                },
            },
            Path("/unused/event-fixture.toml"),
        )
        for adapter in (opencode, configured):
            with self.subTest(adapter=type(adapter).__name__):
                prompt = adapter.prompt_for_schema(
                    "Task\nCURRENT HANDOFF DATA\n{}", {"type": "object"}, Path("/run/events.jsonl")
                )
                self.assertIn("Keep the complete JSON receipt printed by capture in the shell tool output", prompt)
                self.assertIn("Do not redirect capture stdout", prompt)
                self.assertIn("Reading or reprinting an older receipt is not a new execution", prompt)

    def test_builder_handoff_captures_without_run_store_discovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            # A running Builder has a checkpoint; its evidence directory need not exist yet.
            state_path = workspace / ".autocode/runs/builder/state.json"
            state = {
                "version": 3,
                "task": "Fix the approved defect",
                "workspace": str(workspace),
                "settings": {"roles": {"builder": {"engine": "codex", "model": "fixture"}}},
                "current_task": {"id": "task", "affected_paths": ["app.py"]},
                "goal_contract": {"hash": "approved", "body": {"constraints": ["Preserve existing tests"]}},
            }
            state_path.parent.mkdir(parents=True)
            checkpoint = json.dumps(state)
            state_path.write_text(checkpoint)
            read_text = Path.read_text

            def no_state_discovery(path, *args, **kwargs):
                if path == state_path:
                    raise AssertionError("the handoff must not read the run checkpoint")
                return read_text(path, *args, **kwargs)

            with (
                patch.object(stage_context.support, "snapshot", return_value={"revision": "r", "head": "h"}),
                patch.object(Path, "read_text", no_state_discovery),
            ):
                prompt, _ = stage_context.context_packet(state, "builder", state_path)
            packet = json.loads(prompt.split("CURRENT HANDOFF DATA\n", 1)[1])
            instruction = packet["builder_artifact_policy"]["instruction"]
            self.assertIn("state_file identifies mutable runner bookkeeping, not an input to read", instruction)
            self.assertIn("capture creates missing parent directories itself", instruction)
            self.assertIn("An actual capture failure must still be reported accurately", instruction)
            self.assertEqual(state["current_task"], packet["current_task"])
            self.assertEqual(state["goal_contract"], packet["goal_contract"])
            evidence = Path(packet["builder_artifact_policy"]["evidence_directory"])
            self.assertFalse(evidence.exists())
            environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
            environment["AUTOCODE_OUTPUT_STORE"] = str(workspace / ".output-store")
            for code in (1, 0):
                with self.subTest(exit_code=code):
                    # Every command starts with an absent parent, including a failing check.
                    output = evidence / f"check-{code}" / "receipt.json"
                    argv = shlex.split(packet["capture_command"]) + [
                        "--output",
                        str(output),
                        "--",
                        sys.executable,
                        "-c",
                        f"import sys; print('check result {code}'); sys.exit({code})",
                    ]
                    result = subprocess.run(
                        argv, cwd=workspace, env=environment, capture_output=True, text=True, timeout=20
                    )
                    self.assertEqual(code, result.returncode, result.stderr)
                    receipt = json.loads(result.stdout)
                    self.assertEqual(receipt, json.loads(output.read_text()))
                    self.assertEqual(code, receipt["exit_code"])
                    raw = Path(receipt["full_output"]).read_bytes()
                    self.assertEqual(f"check result {code}\n".encode(), raw)
                    self.assertEqual(hashlib.sha256(raw).hexdigest(), receipt["full_output_sha256"])
                    original = output.read_bytes()
                    sentinel = workspace / "must-not-run"
                    duplicate = argv[: argv.index("--") + 1] + [
                        sys.executable,
                        "-c",
                        f"from pathlib import Path; Path({str(sentinel)!r}).touch()",
                    ]
                    refused = subprocess.run(
                        duplicate, cwd=workspace, env=environment, capture_output=True, text=True, timeout=20
                    )
                    self.assertEqual(2, refused.returncode)
                    self.assertIn("existing evidence is immutable", refused.stderr)
                    self.assertFalse(sentinel.exists())
                    self.assertEqual(original, output.read_bytes())
            self.assertEqual(checkpoint, state_path.read_text())

    def test_filtered_or_suppressed_native_output_cannot_authenticate_a_saved_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            evidence = workspace / ".autocode" / "evidence"
            evidence.mkdir(parents=True)
            raw = evidence / "check.log"
            raw.write_text("synthetic test output\n")
            receipt_path = evidence / "check.json"
            argv = ["python3", "-c", "print('synthetic test output')"]
            receipt = {
                "command": argv,
                "exit_code": 0,
                "full_output": str(raw),
                "full_output_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            }
            receipt_path.write_text(json.dumps(receipt))
            original = (receipt_path.read_bytes(), raw.read_bytes())
            events = workspace / "events.jsonl"
            for kind, output in (
                ("complete", json.dumps(receipt) + "\n"),
                ("suppressed", ""),
                ("filtered", json.dumps({"exit_code": 0}) + "\n"),
            ):
                with self.subTest(kind=kind):
                    row = {
                        "type": "tool_use",
                        "sessionID": "synthetic-session",
                        "part": {
                            "id": "synthetic-tool",
                            "sessionID": "synthetic-session",
                            "messageID": "synthetic-message",
                            "tool": "shell",
                            "state": {
                                "status": "completed",
                                "input": {
                                    "command": shlex.join(
                                        [
                                            sys.executable,
                                            str(Path(support.__file__).parent / "autocode.py"),
                                            "capture",
                                            "--output",
                                            ".autocode/evidence/check.json",
                                            "--",
                                            *argv,
                                        ]
                                    )
                                },
                                "metadata": {"exit": 0},
                                "output": output,
                            },
                        },
                    }
                    events.write_text(json.dumps(row) + "\n")
                    check = {
                        "command": shlex.join(argv),
                        "exit_code": 0,
                        "evidence_ref": ".autocode/evidence/check.json",
                    }
                    if kind == "complete":
                        support.verify_checks([check], workspace, events)
                    else:
                        with self.assertRaisesRegex(ValueError, "No independently executed Validator tool event"):
                            support.verify_checks([check], workspace, events)
                    self.assertEqual(original, (receipt_path.read_bytes(), raw.read_bytes()))

    def test_a_stage_that_shortens_captures_display_still_authenticates_its_receipt(self):
        # Live Testers piped capture through `| tail -c 500`, `| grep -o '"exit_code": [0-9]*'` or `>/dev/null`;
        # the receipt line was cut, and each report was rejected, repaired and re-run (2026-11-02). The short
        # attestation line capture prints on stderr names the receipt's exact bytes, so it authenticates instead.
        capture = shlex.join([sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"])
        argv = [sys.executable, "-c", "print('ok')"]
        filters = {
            "tail": "| /usr/bin/tail -c 200",
            "merged-tail": "2>&1 | /usr/bin/tail -c 200",
            "grep": "| /usr/bin/grep -o '\"exit_code\": [0-9]*'",
            "discarded": ">/dev/null",
            # A merged line filter (live run 2026-11-02): the attestation line names "exit_code", so it is kept.
            "merged-grep": "2>&1 | /usr/bin/grep -E '\"exit_code\"|Tests ' | /usr/bin/cut -c1-300",
        }
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
            environment["AUTOCODE_OUTPUT_STORE"] = str(workspace / ".output-store")
            for number, (kind, shortened) in enumerate(filters.items(), 1):
                with self.subTest(kind=kind):
                    ref = f".autocode/evidence/{kind}.json"
                    command = f"{capture} --output {ref} -- {shlex.join(argv)} {shortened}"
                    ran = subprocess.run(
                        ["sh", "-c", command], cwd=workspace, env=environment, capture_output=True, text=True
                    )
                    self.assertEqual(0, ran.returncode, ran.stderr)
                    whole = json.dumps(json.loads((workspace / ref).read_text()))
                    self.assertNotIn(whole, ran.stdout)
                    # Claude Code's Bash result: stdout, then stderr (providers/claude_stream._output).
                    events = workspace / f"events-{kind}.jsonl"
                    item = {
                        "type": "command_execution",
                        "id": f"item_{number}",
                        "command": command,
                        "exit_code": 0,
                        "aggregated_output": ran.stdout + "\n" + ran.stderr,
                    }
                    events.write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
                    check = {"command": shlex.join(argv), "exit_code": 0, "evidence_ref": ref}
                    support.verify_checks([check], workspace, events)
                    # The line attests these bytes only: a receipt edited afterwards is refused.
                    receipt = workspace / ref
                    receipt.write_text(json.dumps({**json.loads(receipt.read_text()), "duration_seconds": 0}))
                    with self.assertRaisesRegex(ValueError, "No independently executed Validator tool event"):
                        support.verify_checks([dict(check)], workspace, events)

    def test_a_filter_that_drops_every_receipt_line_is_named_in_the_rejection(self):
        # `2>&1 | grep -o` keeps only the matched text, so no line can attest the receipt. The rejection says
        # which filter dropped it, so the fresh Tester attempt runs capture unfiltered instead of repeating it.
        capture = shlex.join([sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"])
        argv = [sys.executable, "-c", "print('ok')"]
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
            environment["AUTOCODE_OUTPUT_STORE"] = str(workspace / ".output-store")
            ref = ".autocode/evidence/only-exit.json"
            command = f"{capture} --output {ref} -- {shlex.join(argv)} 2>&1 | grep -o '\"exit_code\": [0-9]*'"
            ran = subprocess.run(["sh", "-c", command], cwd=workspace, env=environment, capture_output=True, text=True)
            self.assertEqual('"exit_code": 0\n' * 3, ran.stdout)
            events = workspace / "events.jsonl"
            item = {"type": "command_execution", "id": "item_1", "command": command, "exit_code": 0}
            item["aggregated_output"] = ran.stdout
            events.write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
            check = {"command": shlex.join(argv), "exit_code": 0, "evidence_ref": ref}
            with self.assertRaises(ValueError) as refused:
                support.verify_checks([check], workspace, events)
            self.assertIsInstance(refused.exception, support.CaptureExecutionRequired)
            message = str(refused.exception)
            self.assertTrue(message.startswith("No independently executed Validator tool event matches receipt"))
            self.assertIn("""`2>&1 | grep -o '"exit_code": [0-9]*'`""", message)
            self.assertIn("Run capture again without filtering its output", message)

    def test_a_compound_capture_call_raises_capture_execution_required(self):
        # Running capture chained with another command prints the receipt but cannot authenticate
        # as a standalone run; it must raise CaptureExecutionRequired so the Tester reruns with tools
        # rather than entering tools-off report repair.
        capture = shlex.join([sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"])
        argv = [sys.executable, "-c", "print('ok')"]
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
            environment["AUTOCODE_OUTPUT_STORE"] = str(workspace / ".output-store")
            ref = ".autocode/evidence/compound.json"
            command = f"echo preamble && {capture} --output {ref} -- {shlex.join(argv)}"
            ran = subprocess.run(["sh", "-c", command], cwd=workspace, env=environment, capture_output=True, text=True)
            self.assertEqual(0, ran.returncode, ran.stderr)
            events = workspace / "events.jsonl"
            item = {
                "type": "command_execution",
                "id": "item_1",
                "command": command,
                "exit_code": 0,
                "aggregated_output": ran.stdout + "\n" + ran.stderr,
            }
            events.write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
            check = {"command": shlex.join(argv), "exit_code": 0, "evidence_ref": ref}
            with self.assertRaises(support.CaptureExecutionRequired) as refused:
                support.verify_checks([check], workspace, events)
            self.assertIn("Run capture as its own Bash command", str(refused.exception))

    def test_a_cited_command_that_ran_only_inside_a_longer_call_is_named_in_the_rejection(self):
        # Live Testers ran `cmd 2>&1 | tail -15` or `a; b` in one call and cited `cmd` with a bare event:
        # (2026-11-02, 2026-11-06). Its own exit code is unknown, so it is still refused, and the rejection
        # now names the call so the fresh attempt runs the cited command by itself.
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            events = workspace / "events.jsonl"
            ran = "node node_modules/vitest/vitest.mjs run 2>&1 | tail -15"
            item = {"type": "command_execution", "id": "item_1", "command": ran, "exit_code": 0}
            item["aggregated_output"] = "Tests  4 passed (4)"
            events.write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
            check = {"command": "node node_modules/vitest/vitest.mjs run", "exit_code": None, "evidence_ref": "event:"}
            with self.assertRaises(ValueError) as refused:
                support.verify_checks([check], workspace, events)
            self.assertIsInstance(refused.exception, support.CaptureExecutionRequired)
            message = str(refused.exception)
            self.assertTrue(message.startswith("Check is not supported by an exact executed Validator event: "))
            self.assertIn(f"`{ran}`", message)
            self.assertIn("Run each command you cite as its own Bash call", message)
            # A command that ran nowhere keeps the plain message and stays plain ValueError.
            other = {"command": "go test ./...", "exit_code": None, "evidence_ref": "event:"}
            with self.assertRaisesRegex(
                ValueError, "^Check is not supported by an exact executed Validator event$"
            ) as plain:
                support.verify_checks([other], workspace, events)
            self.assertNotIsInstance(plain.exception, support.CaptureExecutionRequired)

    def test_large_capture_output_caps_stdout_display_and_globbed_command_authenticates(self):
        capture = shlex.join([sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"])
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            (workspace / "tests").mkdir()
            (workspace / "tests/a.test.txt").write_text("alpha\n")
            (workspace / "tests/b.test.txt").write_text("beta\n")
            environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
            environment["AUTOCODE_OUTPUT_STORE"] = str(workspace / ".output-store")

            ref_large = ".autocode/evidence/large.json"
            large_argv = shlex.join([sys.executable, "-c", 'print("x\\n" * 30000)'])
            large_cmd = f"{capture} --output {ref_large} -- {large_argv}"
            ran_large = subprocess.run(
                ["sh", "-c", large_cmd], cwd=workspace, env=environment, capture_output=True, text=True
            )
            self.assertEqual(0, ran_large.returncode, ran_large.stderr)
            self.assertLessEqual(len(ran_large.stdout.encode("utf-8")), 32_500)
            full_receipt = json.loads((workspace / ref_large).read_text())
            self.assertGreater(len(full_receipt["summary"]["content"]), 40_000)

            ref_glob = ".autocode/evidence/glob.json"
            glob_cmd = f"{capture} --output {ref_glob} -- head -n 1 tests/*.test.txt"
            ran_glob = subprocess.run(
                ["sh", "-c", glob_cmd], cwd=workspace, env=environment, capture_output=True, text=True
            )
            self.assertEqual(0, ran_glob.returncode, ran_glob.stderr)

            events = workspace / "events.jsonl"
            items = [
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "id": "item_large",
                        "command": large_cmd,
                        "exit_code": 0,
                        "aggregated_output": ran_large.stderr + "\n" + ran_large.stdout,
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "id": "item_glob",
                        "command": glob_cmd,
                        "exit_code": 0,
                        "aggregated_output": ran_glob.stdout + "\n" + ran_glob.stderr,
                    },
                },
            ]
            events.write_text("\n".join(json.dumps(r) for r in items) + "\n")
            support.verify_checks(
                [
                    {"command": None, "exit_code": 0, "evidence_ref": ref_large},
                    {"command": None, "exit_code": 0, "evidence_ref": ref_glob},
                ],
                workspace,
                events,
            )
