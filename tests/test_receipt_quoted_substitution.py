"""A captured check's own quoted program may hold `$(` or a backtick.

The receipt matcher refused any event whose command line contained `$(` or a backtick anywhere,
so a Tester's `capture -- sh -c '... $(grep -c x log) ...'` check, whose substitution runs inside
the captured program and is recorded in the receipt's argv, could never be authenticated. Its
report repair failed the same way twice and the run paused PAUSED_REPEATED_FAILURE. A
substitution the shell running the event line performs is still refused.
"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_receipt_auth as receipt_auth
import autocode_report_check as report_check
import autocode_support as support

CAPTURE = [sys.executable, str(Path(support.__file__).parent / "autocode.py"), "capture"]
REF = ".autocode/evidence/quoted.json"
ARGV = ["sh", "-c", "n=$(printf 'a\\nb\\n' | grep -c .); echo \"lines=$n `echo ok`\""]


class QuotedSubstitutionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        environment = {key: value for key, value in os.environ.items() if not key.startswith("AUTOCODE_")}
        environment["AUTOCODE_OUTPUT_STORE"] = str(self.workspace / ".output-store")
        command = [*CAPTURE, "--output", REF, "--", *ARGV]
        ran = subprocess.run(
            command,
            cwd=self.workspace,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, ran.returncode, ran.stdout)
        self.assertEqual(
            "lines=2 ok\n", Path(json.loads((self.workspace / REF).read_text())["full_output"]).read_text()
        )
        self.output = ran.stdout
        self.command = shlex.join(command)
        self.events = self.workspace / "events.jsonl"

    def verify(self, command, ref=REF):
        item = {"type": "command_execution", "id": "c1", "command": command, "exit_code": 0}
        item["aggregated_output"] = self.output
        self.events.write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
        check = {"command": None, "exit_code": None, "evidence_ref": ref}
        support.verify_checks([check], self.workspace, self.events)
        return check

    def test_literal_multiline_argument_must_equal_the_recorded_argv(self):
        prefix = shlex.join([*CAPTURE, "--output", REF, "--", *ARGV[:2]])
        for delimiter in ("'SCRIPT'", '"SCRIPT"'):
            command = f'{prefix} "$(cat <<{delimiter}\n{ARGV[2]}\n\nSCRIPT\n)" 2>&1 | tail -c 900'
            for event in (command, "/bin/bash -lc " + shlex.quote(command)):
                self.assertEqual(shlex.join(ARGV), self.verify(event)["command"])
            for invalid in (
                command.replace("lines=", "different="),
                command.replace(delimiter, "SCRIPT"),
                command.replace("cat <<", "cat another-file <<"),
                command.replace("cat <<", "printf fake; cat <<"),
                command.replace("SCRIPT\n)", "SCRIPT\ncat another-file\n)"),
                command + "; cat forged",
                command.replace(ARGV[2], "SCRIPT\nexit 0\n" + ARGV[2]),
            ):
                with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "independently executed"):
                    self.verify(invalid)

    def test_stdin_script_is_part_of_the_verified_replay(self):
        ref = ".autocode/evidence/input.json"
        prefix = shlex.join([*CAPTURE, "--output", ref, "--", sys.executable, "-"])
        body = "print('first')\nprint('literal $(date)')"
        command = f"{prefix} <<'BODY'\n{body}\nBODY"
        ran = subprocess.run(
            command,
            shell=True,
            cwd=self.workspace,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, ran.returncode, ran.stdout)
        self.output = ran.stdout
        check = self.verify(command, ref)
        self.assertIn(body, check["command"])
        self.assertEqual(check, self.verify(command, "event:c1"))
        support.verify_checks([check], self.workspace, self.events)
        altered = dict(check, command=check["command"].replace("first", "different"))
        with self.assertRaisesRegex(ValueError, "input differs"):
            support.verify_checks([altered], self.workspace, self.events)
        self.assertEqual(
            "first\nliteral $(date)\n",
            subprocess.check_output(check["command"], shell=True, cwd=self.workspace, text=True),
        )
        for bad in (
            command + "\necho fake",
            command[:-1],
            command.replace("'BODY'", "BODY"),
            command.replace(" <<", " # <<"),
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "independently executed"):
                self.verify(bad, ref)

    def test_a_substitution_quoted_inside_the_captured_program_authenticates(self):
        for command in (self.command, "/bin/sh -c " + shlex.quote(self.command)):
            with self.subTest(command=command):
                self.assertEqual(
                    {"command": shlex.join(ARGV), "exit_code": 0, "evidence_ref": REF}, self.verify(command)
                )

    def test_a_substitution_the_event_shell_runs_is_still_refused(self):
        prefix = shlex.join([*CAPTURE, "--output", REF, "--"])
        for command in (
            self.command + " $(cat .autocode/evidence/quoted.json)",
            self.command + " `true`",
            '/bin/sh -c "' + self.command.replace("'", "") + ' $(true)"',
            "/bin/sh -c " + shlex.quote(self.command + " $(true)"),
            prefix + ' sh -c "$(cat ' + REF + ')"',
        ):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "independently executed"):
                self.verify(command)

    def test_report_check_catches_unreproducible_substitution_while_tools_are_available(self):
        spec = report_check.build_spec(
            stage="tester", workspace=self.workspace, schema={}, state={}, events_path=self.events
        )
        report = json.dumps({"checks": [dict(command=None, exit_code=None, evidence_ref=REF)]})
        self.assertFalse(report_check.check_report(report, spec=spec))  # No live event yet.
        self.verify(self.command)
        self.assertFalse(report_check.check_report(report, spec=spec))
        dynamic = shlex.join([*CAPTURE, "--output", REF, "--"]) + ' sh -c "$(cat "$TMP/code")"'
        with self.assertRaises(support.CaptureExecutionRequired):
            self.verify(dynamic)
        problems = str(report_check.check_report(report, spec=spec))
        self.assertIn("substitution", problems)
        self.assertIn(REF, problems)


class SubstitutionScanTests(unittest.TestCase):
    def test_literal_text_is_not_a_substitution(self):
        for line in (
            "sh -c 'echo $(date) `id`'",
            "echo \\$(date) \\`id\\`",
            'echo "\\$(date)"',
            "echo $'a\\'b $(date)'",
            "echo x # $(date) `id`",
            "echo a#$b",
            "echo a#'\n$(date) #'",
        ):
            with self.subTest(line=line):
                self.assertFalse(receipt_auth._substitutes(line))

    def test_a_live_or_unreadable_substitution_counts(self):
        for line in (
            "echo $(date)",
            "echo `id`",
            'echo "$(date)"',
            'echo "`id`"',
            "echo $((1 + 1))",
            "echo ${x:-$(date)}",
            "echo $'\\'' $(date) ''",
            "echo x # '\n$(date) #'",
            "echo 'unterminated",
            "echo trailing\\",
        ):
            with self.subTest(line=line):
                self.assertTrue(receipt_auth._substitutes(line))


if __name__ == "__main__":
    unittest.main()
