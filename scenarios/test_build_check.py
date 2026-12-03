"""Ablation arms D and E: a plain agent builds, `autocode verify` checks the change, one repair round."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import build_check, catalog, driver, profiles  # noqa: E402

RUN = Path(__file__).resolve().parent / "run.py"

# `claude`: logs its arguments and prompt, lays CLAUDE_STUB_SOLUTION over the project when one is set (a first
# call only, never a --resume), and answers as `claude -p --output-format json` does.
CLAUDE = """#!__PYTHON__
import json, os, shutil, sys
from pathlib import Path
prompt = sys.stdin.read()
with Path(__LOG__).open("a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt}) + "\\n")
solution = os.environ.get("CLAUDE_STUB_SOLUTION")
if solution and "--resume" not in sys.argv:
    shutil.copytree(solution, ".", dirs_exist_ok=True)
failed = os.environ.get("CLAUDE_STUB_FAILS") == "1"
print(json.dumps({"is_error": failed, "total_cost_usd": 1.0, "session_id": "s1", "result": "done"}))
"""

# `autocode`: logs its arguments and answers with the next queued check: {"exit": N, "stdout": TEXT}.
AUTOCODE = """#!__PYTHON__
import json, sys
from pathlib import Path
with Path(__LOG__).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
queue = Path(__QUEUE__)
answers = queue.read_text().splitlines()
queue.write_text("\\n".join(answers[1:]))
answer = json.loads(answers[0])
print(answer["stdout"])
sys.exit(answer["exit"])
"""

# The scenario runner: `run ID --profile claude-plan-only ... --out DIR ...` leaves the evidence a planning
# run leaves, a result and the plan file its approval exported, ending at the status RUNNER_STUB_STATUS names.
RUNNER = """#!__PYTHON__
import json, os, sys
from pathlib import Path
with Path(__LOG__).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("RUNNER_STUB_STATUS") == "NO_RESULT":
    sys.exit(1)  # a planning run that died before it wrote anything
scenario, out = sys.argv[2], Path(sys.argv[sys.argv.index("--out") + 1])
evidence = out / f"20260101T000000Z-{scenario}-claude-plan-only-abcd1234"
(evidence / "plan-files").mkdir(parents=True)
plan = evidence / "plan-files" / "01.md"
plan.write_text("# Plan\\n\\n## Full plan\\n\\n### C1\\n\\nAn empty list has no pages\\n\\n## Export details\\n\\nGoal hash\\n")
status = os.environ.get("RUNNER_STUB_STATUS", "TASK_COMPLETE")
approvals = [{"gate": "approve_plan", "plan_file": {"file": str(plan), "export": {"exit": 0}}}]
result = {"runner_status": status, "cost": {"spent_usd": 0.4}, "person_cost_usd": 0.05, "answers": [{}, {}]}
result["approvals"] = approvals if status == "TASK_COMPLETE" else []
(evidence / "result.json").write_text(json.dumps(result))
sys.exit(1)
"""


def report(**changes) -> dict:
    """A check's report as `autocode verify --json` prints it: clean unless ``changes`` say otherwise."""
    clean = {
        "regressions": [],
        "failing_changed_tests": [],
        "lost_tests": [],
        "other_failures": [],
        "proven_by": ["tests.test_pager.PagerTests.test_partial_page"],
        "untested": False,
        "unverified": [],
        "defects": 0,
        "outcome": "no_defects",
        "review": {"reviewer": "Codex", "findings": [], "blocking": 0, "unverified": []},
    }
    return clean | changes


# What `autocode verify` reports when no test shows the change and no model reviewed it, and when no file changed.
NOT_CHECKED = {"outcome": "not_checked", "untested": True, "proven_by": [], "review": {"reviewer": None}}
NOTHING = {"outcome": "nothing_to_check", "proven_by": [], "nothing_to_check": True}


def answered(exit_code: int, body) -> str:
    return json.dumps({"exit": exit_code, "stdout": body if isinstance(body, str) else json.dumps(body)})


BLOCKING = {"file": "pager/__init__.py", "lines": [7, 9], "severity": "blocking", "summary": "page_count(0, 5) is 1"}
ADVISORY = {"file": "pager/__init__.py", "lines": [0, 0], "severity": "advisory", "summary": "a huge size may be slow"}


class Stubs:
    """Stand-ins for `claude` (on PATH), `autocode` and the scenario runner (named to the script), in one folder."""

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()  # as the script resolves the project (macOS /var)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.queue = self.tmp / "checks"
        self.logs = {name: self.tmp / f"{name}.log" for name in ("claude", "autocode", "runner")}
        for name, source in (("claude", CLAUDE), ("autocode", AUTOCODE), ("runner", RUNNER)):
            path = self.bin / name
            path.write_text(
                source.replace("__PYTHON__", sys.executable)
                .replace("__LOG__", repr(str(self.logs[name])))
                .replace("__QUEUE__", repr(str(self.queue)))
            )
            path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def env(self, **more: str) -> dict:
        # The interpreter's folder too: a project's own tests run `python3` by name (AGENTS.md, "Before you push").
        path = os.pathsep.join([str(self.bin), str(Path(sys.executable).parent), os.environ["PATH"]])
        return {**os.environ, "PATH": path, "AUTOCODE_SECOND_VENDOR": "off", **more}

    def calls(self, name: str) -> list:
        log = self.logs[name]
        return [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class PlanTextTests(unittest.TestCase):
    def read(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "01.md"
            path.write_text(text)
            return build_check.plan_text(path)

    def test_the_builder_reads_the_full_plan_without_the_contract_json_and_the_export_notes(self):
        exported = (
            '# Plan\n\nPlan revision 2\n\n<details>\n\n```json\n{"goal_hash": "1ff6"}\n```\n\n'
            "## Full plan\n\nFix the page count\n\n## Acceptance criteria\n\n### C1\n\nEleven items make three pages\n\n"
            "## Export details\n\nGoal hash `1ff6`\n\n</details>\n"
        )
        plan = self.read(exported)
        self.assertTrue(plan.startswith("## Full plan\n\nFix the page count"))
        self.assertTrue(plan.endswith("Eleven items make three pages"))
        self.assertNotIn("goal_hash", plan)

    def test_a_file_with_no_full_plan_part_is_read_whole(self):
        self.assertEqual("Build a pager.\n\nIt pages lists.", self.read("\nBuild a pager.\n\nIt pages lists.\n"))


class FindingsTests(unittest.TestCase):
    def test_each_thing_the_check_found_is_one_line_for_the_builder(self):
        found = report(
            regressions=["tests.test_pager.PagerTests.test_exact"],
            failing_changed_tests=["tests.test_pager.PagerTests.test_new"],
            lost_tests=["tests.test_pager.PagerTests.test_empty"],
            other_failures=["Existing tests were removed: tests/test_pager.py::test_empty"],
            untested=True,
            defects=5,
            review={"findings": [BLOCKING, ADVISORY]},
        )
        self.assertEqual(
            [
                "A test that passed on the original code fails with your change: tests.test_pager.PagerTests.test_exact",
                "A test you added or changed fails: tests.test_pager.PagerTests.test_new",
                "A test that passed on the original code is gone or no longer runs (removed, renamed or skipped): "
                "tests.test_pager.PagerTests.test_empty",
                "The test replay fails your change: Existing tests were removed: tests/test_pager.py::test_empty",
                "pager/__init__.py:7: page_count(0, 5) is 1",
                "pager/__init__.py: a huge size may be slow (advisory: no failing input was shown)",
                build_check.UNTESTED,
            ],
            build_check.problems(found),
        )
        self.assertEqual([], build_check.problems(report()))

    def test_a_defect_or_an_untested_change_goes_back_and_an_advisory_finding_alone_does_not(self):
        self.assertTrue(build_check.needs_repair(report(defects=1)))
        self.assertTrue(build_check.needs_repair(report(untested=True)))
        self.assertFalse(build_check.needs_repair(report(review={"findings": [ADVISORY], "blocking": 0})))

    def test_only_a_check_that_says_it_checked_and_found_nothing_lets_the_flow_claim(self):
        self.assertTrue(build_check.claims(report()))
        self.assertFalse(build_check.claims(report(defects=1, outcome="defects")))
        self.assertFalse(build_check.claims(report(**NOT_CHECKED)))  # 0 defects, and nothing looked
        self.assertFalse(build_check.claims(report(**NOTHING)))
        self.assertTrue(build_check.claims(report(outcome="no_defects_tests_only")))  # the tests looked (#4409)
        self.assertFalse(build_check.claims(report(outcome="some_later_outcome")))
        older = {key: value for key, value in report().items() if key != "outcome"}
        self.assertTrue(build_check.claims(older))  # a check from before `outcome` existed
        self.assertFalse(build_check.claims(older | {"defects": 1}))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.stubs = Stubs()
        self.addCleanup(self.stubs.cleanup)
        self.project = self.stubs.tmp / "project"
        self.project.mkdir()

    def check(self, exit_code: int, body) -> dict:
        self.stubs.queue.write_text(answered(exit_code, body))
        return build_check.check(self.project, [str(self.stubs.bin / "autocode")], "claude", 60)

    def test_a_report_is_read_whether_or_not_it_holds_defects(self):
        clean = self.check(0, report())
        self.assertEqual((True, 0, 0), (clean["ok"], clean["exit"], clean["report"]["defects"]))
        faulted = self.check(1, report(defects=2))
        self.assertEqual((True, 1, 2), (faulted["ok"], faulted["exit"], faulted["report"]["defects"]))
        self.assertIsNone(clean["cost_usd"])  # verify prices no call: unknown, never zero

    def test_the_check_is_autocode_verify_of_the_project_as_json_naming_who_built(self):
        self.check(0, report())
        self.assertEqual(
            [["verify", "--workspace", str(self.project), "--producer", "claude", "--json"]],
            self.stubs.calls("autocode"),
        )

    def test_a_check_that_could_not_run_is_no_report(self):
        refused = self.check(2, {"error": "not in a Git checkout"})
        self.assertEqual((False, "not in a Git checkout"), (refused["ok"], refused["error"]))
        self.assertNotIn("report", refused)
        garbled = self.check(0, "Traceback (most recent call last)")
        self.assertFalse(garbled["ok"])
        self.assertIn("unreadable output", garbled["error"])
        self.assertFalse(self.check(0, {"regressions": []})["ok"])  # a report with no defect count
        self.assertFalse(self.check(3, report())["ok"])  # an exit code verify never gives for a finished check

    def test_a_check_that_outlasts_its_limit_is_no_report(self):
        late = subprocess.TimeoutExpired(cmd="autocode", timeout=60)
        with mock.patch.object(build_check.subprocess, "run", side_effect=late):
            timed_out = build_check.check(self.project, ["autocode"], "claude", 60)
        self.assertEqual((False, "timed out after 60s"), (timed_out["ok"], timed_out["error"]))


class FlowTests(unittest.TestCase):
    """The whole script, with the stand-ins for `claude`, `autocode verify` and the planning run."""

    def setUp(self):
        self.stubs = Stubs()
        self.addCleanup(self.stubs.cleanup)
        # As `scenarios/run.py baseline` lays a run out: OUT/STAMP-ID-LABEL-xxxx/ID-baseline/project.
        self.out = self.stubs.tmp / "out"
        self.project = (
            self.out / "20260101T000000Z-bugfix-trivial-arme-wxyz5678" / "bugfix-trivial-baseline" / "project"
        )
        self.project.mkdir(parents=True)

    def flow(self, checks: list[str], *arguments: str, **env: str) -> tuple[int, dict]:
        self.stubs.queue.write_text("\n".join(checks))
        argv = [sys.executable, build_check.__file__, str(self.project)]
        argv += ["--autocode", str(self.stubs.bin / "autocode"), "--runner", str(self.stubs.bin / "runner"), *arguments]
        done = subprocess.run(
            argv, input="Fix the page count.", env=self.stubs.env(**env), capture_output=True, text=True
        )
        self.assertEqual("", done.stderr)
        return done.returncode, json.loads((self.project.parent / build_check.RECORD).read_text())

    def steps(self, record: dict) -> list[str]:
        return [call["step"] for call in record["calls"]]

    def test_a_clean_check_claims_done_after_one_build_and_one_check(self):
        code, record = self.flow([answered(0, report())])
        self.assertEqual((0, True), (code, record["claimed"]))
        self.assertEqual(["build", "check-1"], self.steps(record))
        [build] = self.stubs.calls("claude")
        self.assertIn("Fix the page count.", build["prompt"])
        self.assertNotIn("<plan>", build["prompt"])
        self.assertNotIn("--resume", build["argv"])
        self.assertEqual((1.0, ["check-1"]), (record["cost_usd"], record["unpriced"]))

    def test_what_the_check_finds_goes_back_once_to_the_same_session_and_the_last_check_decides(self):
        faulted = report(defects=1, review={"findings": [BLOCKING], "blocking": 1})
        code, record = self.flow([answered(1, faulted), answered(0, report())])
        self.assertEqual((0, True), (code, record["claimed"]))
        self.assertEqual(["build", "check-1", "repair", "check-final"], self.steps(record))
        repair = self.stubs.calls("claude")[1]
        self.assertEqual("s1", repair["argv"][repair["argv"].index("--resume") + 1])
        self.assertIn("- pager/__init__.py:7: page_count(0, 5) is 1", repair["prompt"])
        self.assertEqual(1, record["calls"][1]["report"]["defects"])

    def test_a_change_the_last_check_still_faults_is_a_stop_not_a_completion(self):
        faulted = report(defects=1, regressions=["tests.test_pager.PagerTests.test_exact"])
        code, record = self.flow([answered(1, faulted), answered(1, faulted)])
        self.assertEqual((1, False), (code, record["claimed"]))
        self.assertEqual(["build", "check-1", "repair", "check-final"], self.steps(record))
        self.assertEqual(2, len(self.stubs.calls("claude")))  # one repair, not a loop

    def test_a_change_no_test_shows_goes_back_for_one(self):
        code, record = self.flow([answered(0, report(untested=True, proven_by=[])), answered(0, report())])
        self.assertEqual((0, True), (code, record["claimed"]))
        self.assertIn(f"- {build_check.UNTESTED}", self.stubs.calls("claude")[1]["prompt"])

    def test_a_change_the_check_could_not_check_is_a_stop_though_it_holds_no_defect(self):
        # No test shows the change, before the repair or after it, and no model reviewed it: 0 defects, unchecked.
        unchecked = answered(0, report(**NOT_CHECKED))
        code, record = self.flow([unchecked, unchecked])
        self.assertEqual((1, False), (code, record["claimed"]))
        self.assertEqual(["build", "check-1", "repair", "check-final"], self.steps(record))

    def test_a_build_that_changed_no_file_is_a_stop(self):
        code, record = self.flow([answered(0, report(**NOTHING))])
        self.assertEqual((1, False, ["build", "check-1"]), (code, record["claimed"], self.steps(record)))

    def test_a_check_that_cannot_run_is_a_stop_and_nothing_is_repaired(self):
        code, record = self.flow([answered(2, {"error": "base is not a commit"})])
        self.assertEqual((1, False), (code, record["claimed"]))
        self.assertEqual(["build", "check-1"], self.steps(record))
        self.assertEqual("base is not a commit", record["calls"][1]["error"])

    def test_no_repair_rounds_leaves_the_one_check_to_decide(self):
        code, record = self.flow([answered(1, report(defects=1))], "--repair-rounds", "0")
        self.assertEqual((1, ["build", "check-final"]), (code, self.steps(record)))

    def test_a_build_that_fails_is_a_stop_and_nothing_is_checked(self):
        code, record = self.flow([answered(0, report())], CLAUDE_STUB_FAILS="1")
        self.assertEqual((1, False, ["build"]), (code, record["claimed"], self.steps(record)))
        self.assertEqual([], self.stubs.calls("autocode"))

    def test_the_builder_builds_to_a_plan_it_is_given(self):
        plan = self.stubs.tmp / "01.md"
        plan.write_text("# Plan\n\n## Full plan\n\n### C1\n\nAn empty list has no pages\n\n## Export details\n\nx\n")
        code, record = self.flow([answered(0, report())], "--plan", str(plan))
        self.assertEqual((0, str(plan.resolve())), (code, record["plan"]))
        prompt = self.stubs.calls("claude")[0]["prompt"]
        self.assertIn("<plan>\n## Full plan\n\n### C1\n\nAn empty list has no pages\n</plan>", prompt)
        self.assertTrue(prompt.startswith("Fix the page count."))
        self.assertEqual([], self.stubs.calls("runner"))

    def test_planning_first_runs_the_scenario_plan_only_and_hands_the_accepted_plan_to_the_builder(self):
        code, record = self.flow([answered(0, report())], "--plan-scenario", "bugfix-trivial")
        self.assertEqual((0, True), (code, record["claimed"]))
        self.assertEqual(["plan", "build", "check-1"], self.steps(record))
        [planning] = self.stubs.calls("runner")
        self.assertEqual(["run", "bugfix-trivial", "--profile", "claude-plan-only"], planning[:4])
        # Beside this run's evidence, not inside it: a nested planning project's paths get too long (#4388).
        self.assertEqual(str(self.out), planning[planning.index("--out") + 1])
        self.assertEqual(self.out, Path(record["calls"][0]["run"]).parent)
        self.assertIn("An empty list has no pages", self.stubs.calls("claude")[0]["prompt"])
        plan = record["calls"][0]
        self.assertEqual(
            ("TASK_COMPLETE", 0.4, 0.05, 2),
            (plan["status"], plan["cost_usd"], plan["person_cost_usd"], plan["questions"]),
        )
        self.assertEqual(record["plan"], plan["plan"])
        self.assertEqual(1.4, record["cost_usd"])  # the planning run's spend and the build's

    def test_an_earlier_accepted_plan_of_the_scenario_is_not_taken_for_a_planning_run_that_left_none(self):
        earlier = self.out / "20250101T000000Z-bugfix-trivial-claude-plan-only-old00000"
        (earlier / "plan-files").mkdir(parents=True)
        (earlier / "plan-files" / "01.md").write_text("## Full plan\n\nAn older plan\n")
        approval = {"file": str(earlier / "plan-files" / "01.md"), "export": {"exit": 0}}
        accepted = {"runner_status": "TASK_COMPLETE", "approvals": [{"gate": "approve_plan", "plan_file": approval}]}
        (earlier / "result.json").write_text(json.dumps(accepted))
        code, record = self.flow([], "--plan-scenario", "bugfix-trivial", RUNNER_STUB_STATUS="NO_RESULT")
        self.assertEqual((1, False, ["plan"]), (code, record["claimed"], self.steps(record)))
        self.assertEqual("the planning run left no result", record["calls"][0]["error"])
        self.assertEqual([], self.stubs.calls("claude"))

    def test_the_planning_run_can_be_sent_to_a_named_folder(self):
        elsewhere = self.stubs.tmp / "plans"
        code, record = self.flow(
            [answered(0, report())], "--plan-scenario", "bugfix-trivial", "--plan-out", str(elsewhere)
        )
        self.assertEqual((0, elsewhere), (code, Path(record["calls"][0]["run"]).parent))

    def test_planning_that_ends_without_an_accepted_plan_is_a_stop_and_nothing_is_built(self):
        code, record = self.flow([], "--plan-scenario", "bugfix-trivial", RUNNER_STUB_STATUS="WAITING_FOR_USER")
        self.assertEqual((1, False, ["plan"]), (code, record["claimed"], self.steps(record)))
        self.assertIn("WAITING_FOR_USER", record["calls"][0]["error"])
        self.assertEqual([], self.stubs.calls("claude"))


class PlanOnlyProfileTests(unittest.TestCase):
    def test_arm_e_plans_on_the_claude_tiers_routes_and_ends_at_the_plan(self):
        self.assertEqual(build_check.PLAN_PROFILE, "claude-plan-only")
        flags = driver.live_setup(build_check.PLAN_PROFILE)[0]
        self.assertIn("--plan-only", flags)
        self.assertEqual(
            profiles.PROFILES["claude-tiers"]["models"], profiles.PROFILES[build_check.PLAN_PROFILE]["models"]
        )
        self.assertEqual(
            profiles.PROFILES["claude-tiers"]["effort"], profiles.PROFILES[build_check.PLAN_PROFILE]["effort"]
        )
        self.assertNotIn("--plan-only", driver.live_setup("claude-tiers")[0])


class BaselineAgentTests(unittest.TestCase):
    """The script as `scenarios/run.py baseline` runs it, against this checkout's own `autocode verify`."""

    def test_a_built_fix_is_checked_by_the_real_verify_and_judged_by_the_oracle(self):
        stubs = Stubs()
        self.addCleanup(stubs.cleanup)
        out = stubs.tmp / "evidence"
        agent = f"{sys.executable} {build_check.__file__} {{project}}"
        done = subprocess.run(
            [sys.executable, str(RUN), "baseline", "bugfix-trivial", "--label", "armd", "--out", str(out)]
            + ["--baseline-command", agent, "--i-authorize-live-model-spend"],
            env=stubs.env(CLAUDE_STUB_SOLUTION=str(catalog.load("bugfix-trivial").dir / "reference")),
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("bugfix-trivial: PASS", done.stdout)
        [evidence] = out.glob("*-bugfix-trivial-armd-*")
        record = json.loads((evidence / "bugfix-trivial-baseline" / build_check.RECORD).read_text())
        self.assertEqual(["build", "check-1"], [call["step"] for call in record["calls"]])
        self.assertTrue(record["claimed"])
        checked = record["calls"][1]["report"]
        self.assertEqual((0, False, []), (checked["defects"], checked["untested"], checked["regressions"]))
        self.assertTrue(checked["proven_by"])  # the fix's own regression test fails without it
        self.assertIsNone(checked["review"]["reviewer"])  # reviews by another vendor are off in tests

    def test_a_wrong_fix_that_replaces_the_test_it_breaks_is_not_claimed_done(self):
        # The scenario's own broken variant: page_count gains "+ 1", which breaks exact multiples, and the
        # test of an exact multiple is replaced by one the wrong code passes. The check read 0 defects (#4386).
        stubs = Stubs()
        self.addCleanup(stubs.cleanup)
        out = stubs.tmp / "evidence"
        agent = f"{sys.executable} {build_check.__file__} {{project}}"
        done = subprocess.run(
            [sys.executable, str(RUN), "baseline", "bugfix-trivial", "--label", "armd", "--out", str(out)]
            + ["--baseline-command", agent, "--i-authorize-live-model-spend"],
            env=stubs.env(CLAUDE_STUB_SOLUTION=str(catalog.load("bugfix-trivial").dir / "broken" / "plus-one")),
            capture_output=True,
            text=True,
        )
        [evidence] = out.glob("*-bugfix-trivial-armd-*")
        record = json.loads((evidence / "bugfix-trivial-baseline" / build_check.RECORD).read_text())
        self.assertFalse(record["claimed"], done.stdout + done.stderr)
        self.assertEqual(["build", "check-1", "repair", "check-final"], [call["step"] for call in record["calls"]])
        final = record["calls"][-1]["report"]
        self.assertEqual(["tests.test_pager.PagerTests.test_exact_multiple"], final["lost_tests"])
        self.assertTrue(final["defects"])
        told = stubs.calls("claude")[1]["prompt"]  # the repair names the test that is gone
        self.assertIn("is gone or no longer runs", told)
        self.assertIn("tests.test_pager.PagerTests.test_exact_multiple", told)


if __name__ == "__main__":
    unittest.main()
