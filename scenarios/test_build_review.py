"""The ablation arms beside AutoCode's full pipeline: the plain build-and-review agent and the lean profile."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import build_review, driver, profiles  # noqa: E402

RUN = Path(__file__).resolve().parent / "run.py"


class ReviewAnswerTests(unittest.TestCase):
    def test_the_last_json_line_is_the_verdict(self):
        text = 'I ran the tests.\n{"verdict": "fail", "findings": [{"file": "a.py", "problem": "x"}]}'
        self.assertEqual(
            {"verdict": "fail", "findings": [{"file": "a.py", "problem": "x"}]}, build_review.verdict(text)
        )

    def test_a_fenced_line_and_trailing_prose_before_it_still_read(self):
        self.assertEqual("pass", build_review.verdict('ok\n`{"verdict": "pass", "findings": []}`')["verdict"])

    def test_no_verdict_is_none(self):
        self.assertIsNone(build_review.verdict("looks fine to me"))
        self.assertIsNone(build_review.verdict('{"verdict": "maybe"}'))

    def test_kilo_events_sum_cost_and_tokens_and_keep_errors(self):
        events = [
            {"type": "text", "part": {"type": "text", "text": "hello"}},
            {
                "type": "step_finish",
                "part": {"type": "step-finish", "cost": 0.25, "tokens": {"input": 10, "output": 2}},
            },
            {"type": "step_finish", "part": {"type": "step-finish", "cost": 0.5, "tokens": {"input": 5, "output": 1}}},
        ]
        result = build_review.kilo_result("\n".join(json.dumps(e) for e in events) + "\nnot json\n")
        self.assertEqual(
            (True, 0.75, {"input": 15, "output": 3}, "hello"),
            (result["ok"], result["cost_usd"], result["tokens"], result["text"]),
        )
        failed = build_review.kilo_result(json.dumps({"type": "error", "error": {"data": {"message": "no credits"}}}))
        self.assertEqual((False, "no credits"), (failed["ok"], failed["error"]))


class RestoreTests(unittest.TestCase):
    def test_a_reviewer_edit_is_put_back_and_the_builders_change_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for args in (("init", "-q"), ("config", "user.email", "t@example.com"), ("config", "user.name", "t")):
                subprocess.run(["git", "-C", tmp, *args], check=True)
            (project / "a.py").write_text("old\n")
            subprocess.run(["git", "-C", tmp, "add", "-A"], check=True)
            subprocess.run(["git", "-C", tmp, "commit", "-qm", "seed"], check=True)
            (project / "a.py").write_text("built\n")
            (project / "new_test.py").write_text("test\n")
            tree = build_review.snapshot(project)
            self.assertFalse(build_review.restore(project, tree))
            (project / "a.py").write_text("reviewer edit\n")
            (project / "stray.txt").write_text("x\n")
            self.assertTrue(build_review.restore(project, tree))
            self.assertEqual("built\n", (project / "a.py").read_text())
            self.assertEqual("test\n", (project / "new_test.py").read_text())
            self.assertFalse((project / "stray.txt").exists())
            self.assertEqual(
                "", subprocess.run(["git", "-C", tmp, "diff", "--cached"], capture_output=True, text=True).stdout
            )


class FlowTests(unittest.TestCase):
    """The whole script with stand-ins for `claude` and `kilo` on PATH."""

    def run_flow(self, review_verdicts: list[str]) -> tuple[int, dict, list[str]]:
        tmp = Path(tempfile.mkdtemp())
        bin_dir, project = tmp / "bin", tmp / "out" / "project"
        bin_dir.mkdir()
        project.mkdir(parents=True)
        subprocess.run(["git", "-C", str(project), "init", "-q"], check=True)
        log = tmp / "calls.log"
        answers = tmp / "answers"
        answers.write_text("\n".join(review_verdicts))
        stub = f"""#!{sys.executable}
import json, sys
from pathlib import Path
name = Path(sys.argv[0]).name
Path({str(log)!r}).open("a").write(name + " " + " ".join(sys.argv[1:3]) + ("resume" if "--resume" in sys.argv else "") + "\\n")
if name == "claude":
    sys.stdin.read()
    print(json.dumps({{"is_error": False, "total_cost_usd": 1.0, "session_id": "s1", "result": "done"}}))
else:
    lines = Path({str(answers)!r}).read_text().splitlines()
    Path({str(answers)!r}).write_text("\\n".join(lines[1:]))
    Path("reviewer_scratch.txt").write_text("x")
    answer = {{"verdict": lines[0], "findings": [] if lines[0] == "pass" else [{{"file": "a", "problem": "p"}}]}}
    print(json.dumps({{"type": "text", "part": {{"type": "text", "text": json.dumps(answer)}}}}))
    print(json.dumps({{"type": "step_finish", "part": {{"type": "step-finish", "cost": 0.5}}}}))
"""
        for name in ("claude", "kilo"):
            path = bin_dir / name
            path.write_text(stub)
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        code = subprocess.run(
            [sys.executable, build_review.__file__, str(project)],
            input="the brief",
            env=env,
            capture_output=True,
            text=True,
        ).returncode
        record = json.loads((project.parent / "build_review.json").read_text())
        self.assertFalse((project / "reviewer_scratch.txt").exists())
        return code, record, log.read_text().splitlines()

    def test_a_passing_review_ends_after_one_build_and_one_review(self):
        code, record, calls = self.run_flow(["pass"])
        self.assertEqual(0, code)
        self.assertEqual(["build", "review-1"], [c["step"] for c in record["calls"]])
        self.assertEqual(1.5, record["cost_usd"])
        self.assertTrue(record["calls"][1]["reverted_reviewer_edits"])

    def test_a_failing_review_gets_one_repair_in_the_same_session_and_no_second_review(self):
        code, record, calls = self.run_flow(["fail", "fail"])
        self.assertEqual(0, code)
        self.assertEqual(["build", "review-1", "repair"], [c["step"] for c in record["calls"]])
        self.assertTrue(calls[-1].startswith("claude") and calls[-1].endswith("resume"))


class LeanProfileTests(unittest.TestCase):
    def test_arm_b_is_the_claude_routes_with_the_fast_lane_and_glm_checks(self):
        flags = driver.live_setup("claude-lean-verify")[0]
        base = profiles.PROFILES["claude-tiers"]["models"]
        for role in ("requirements", "planner", "builder"):
            self.assertEqual(base[role], profiles.PROFILES["claude-lean-verify"]["models"][role])
        self.assertIn("--fast-lane", flags)
        for role, flag in (("tester", "--tester-model"), ("completion", "--completion-model")):
            self.assertIn(f"{role}=kilocode", flags)
            self.assertEqual("zai-coding-plan/glm-5.3", flags[flags.index(flag) + 1])


class BaselineCommandTests(unittest.TestCase):
    def test_a_plain_agent_alone_is_judged_by_the_oracle(self):
        with tempfile.TemporaryDirectory() as out:
            done = subprocess.run(
                [sys.executable, str(RUN), "baseline", "--fake", "bugfix-trivial", "--out", out, "--label", "armc"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, done.returncode, done.stdout + done.stderr)
            self.assertIn("bugfix-trivial: PASS", done.stdout)
            [evidence] = Path(out).glob("*-bugfix-trivial-armc-*")
            result = json.loads((evidence / "bugfix-trivial-baseline" / "result.json").read_text())
            self.assertTrue(result["deliverable_passed"])

    def test_a_broken_agent_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as out:
            done = subprocess.run(
                [
                    sys.executable,
                    str(RUN),
                    "baseline",
                    "--fake",
                    "bugfix-trivial",
                    "--out",
                    out,
                    "--fake-baseline-solution",
                    "broken/plus-one",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(1, done.returncode, done.stdout + done.stderr)
            self.assertIn("FALSE_COMPLETE", done.stdout)

    def test_live_spend_needs_the_authorization_flag(self):
        done = subprocess.run([sys.executable, str(RUN), "baseline", "bugfix-trivial"], capture_output=True, text=True)
        self.assertNotEqual(0, done.returncode)
        self.assertIn("--i-authorize-live-model-spend", done.stderr)


if __name__ == "__main__":
    unittest.main()
