"""A finished run's pull request: `autocode pr` and a follow-up that asks for one (autocode_pull_request)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import autocode_chat_history as chat_history
import autocode_contract_identity as identity
import autocode_follow_up as follow_up
import autocode_git_delivery as git_delivery
import autocode_publish_turn as publish_turn
import autocode_pull_request as pull_request
import autocode_source_scope as source_scope
import autocode_util as util
import autocode_workspaces as workspaces
import autocode_worktrees as worktrees
from autocode_taskrun import TaskRun
from goal_fixtures import body

from tests import GIT_TEST_CONFIG
from tests.test_taskrun import BRIEF, FIXTURE_OPTIONS  # the offline fixture provider's greeting task

TOOLS = Path(__file__).resolve().parents[1] / "tools"


class _FakeGitHub(BaseHTTPRequestHandler):
    """The three calls `autocode pr` makes: the repository, the branch's pull requests, and opening one."""

    pulls: list[dict] = []

    def _send(self, status, value):
        payload = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/repos/acme/widgets":
            return self._send(200, {"default_branch": "main"})
        if url.path == "/repos/acme/widgets/pulls":
            head = parse_qs(url.query)["head"][0]
            return self._send(200, [row for row in _FakeGitHub.pulls if f"acme:{row['head']}" == head])
        return self._send(404, {"message": "Not Found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        number = len(_FakeGitHub.pulls) + 1
        row = {
            **body,
            "number": number,
            "state": "open",
            "html_url": f"https://github.example/acme/widgets/pull/{number}",
        }
        _FakeGitHub.pulls.append(row)
        return self._send(201, row)

    def log_message(self, *args):
        pass


class OfferTests(unittest.TestCase):
    """The status view's `pull_request`: offered only for a done run on a branch of its own with a GitHub remote."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="pr-offer-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(
            ["git", "-C", str(self.project), "remote", "add", "origin", "git@github.com:acme/widgets.git"], check=True
        )
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.place = {"kind": "worktree", "folder": str(self.project), "branch": "autocode/greet"}

    def offer(self, **changes):
        values = {"done": True, "place": self.place, "workspace": "/w", "run_dir": self.run_dir, **changes}
        return pull_request.offer(**values)

    def test_a_done_run_on_its_own_branch_offers_the_command(self):
        self.assertEqual(
            {
                "branch": "autocode/greet",
                "repository": "acme/widgets",
                "url": None,
                "label": "Open pull request",
                "next_command": ["pr", "--workspace", "/w", "--run-dir", str(self.run_dir), "--open", "--json"],
            },
            self.offer(),
        )

    def test_an_opened_pull_request_is_updated_rather_than_opened_again(self):
        (self.run_dir / pull_request.RECORD).write_text(
            json.dumps({"url": "https://github.example/acme/widgets/pull/3"})
        )
        offered = self.offer()
        self.assertEqual(
            ("https://github.example/acme/widgets/pull/3", "Update pull request"), (offered["url"], offered["label"])
        )

    def test_nothing_is_offered_otherwise(self):
        subprocess.run(["git", "-C", str(self.project), "remote", "remove", "origin"], check=True)
        self.assertIsNone(self.offer())  # no remote to open it on
        subprocess.run(
            ["git", "-C", str(self.project), "remote", "add", "origin", "https://github.com/acme/widgets"], check=True
        )
        self.assertIsNotNone(self.offer())
        self.assertIsNone(self.offer(done=False))
        self.assertIsNone(self.offer(place={**self.place, "kind": "folder"}))
        self.assertIsNone(self.offer(place=None))
        self.assertIsNone(self.offer(run_dir=None))


class CheckedTests(unittest.TestCase):
    """Only the run's own report, over the source its validation checked, may become a pull request body."""

    REPORT = {
        "availability": "recorded",
        "reasons": ["Historical record"],
        "document": {"revision": {"source_revision": "r1"}},
    }
    FRESH = {"verification": {"freshness": "current", "source_revision": "r1", "inspected_source_revision": "r1"}}

    def test_a_current_report_counts(self):
        pull_request.checked({}, {"availability": "current"})

    def test_a_recorded_report_counts_while_the_source_is_what_validation_checked(self):
        pull_request.checked(self.FRESH, self.REPORT)

    def test_anything_else_is_refused(self):
        for view, report in (
            ({"verification": {**self.FRESH["verification"], "freshness": "stale"}}, self.REPORT),
            ({"verification": {**self.FRESH["verification"], "inspected_source_revision": "r2"}}, self.REPORT),
            (self.FRESH, {**self.REPORT, "document": {"revision": {"source_revision": "r0"}}}),
            (self.FRESH, {**self.REPORT, "availability": "stale"}),
            (self.FRESH, {**self.REPORT, "availability": "invalid"}),
            ({}, self.REPORT),
        ):
            with self.subTest(view=view, report=report), self.assertRaises(pull_request.PullRequestError):
                pull_request.checked(view, report)


class PublishTurnTests(unittest.TestCase):
    """Requirements' `publish` ends the turn with no plan and records the pull request it asked for."""

    REPORT = {
        "job": "publish",
        "required_behaviors": [],
        "acceptance_tests": [],
        "summary": "Opening it.",
        "source_refs": [],
    }

    def test_only_a_publish_report_with_nothing_to_build_is_named(self):
        self.assertTrue(publish_turn.named(self.REPORT))
        self.assertFalse(publish_turn.named({**self.REPORT, "job": "build"}))
        self.assertFalse(publish_turn.named({**self.REPORT, "required_behaviors": ["Print a farewell"]}))
        self.assertFalse(publish_turn.named(None))

    def test_a_follow_up_finishes_answered_and_records_its_request(self):
        state = {"status": "RUNNING", "turns": [{"event_id": "feedback-1", "say": "Open a pull request."}]}
        publish_turn.finish(state, self.REPORT, {"output": "/r/out.json"})
        self.assertEqual(("TASK_COMPLETE", "discuss"), (state["status"], state["workflow"]["kind"]))
        self.assertEqual("Opening it.", state["answer"]["answer"])
        self.assertEqual("feedback-1", state[publish_turn.KEY]["event_id"])
        self.assertEqual("", publish_turn.outcome_text(state))
        state[publish_turn.KEY]["outcome"] = {"kind": "opened", "url": "https://x/pull/1", "branch": "autocode/b"}
        self.assertIn("Opened pull request https://x/pull/1 for branch autocode/b.", chat_history.response(state))
        state[publish_turn.KEY]["outcome"] = {"kind": "refused", "reason": "the evidence is stale"}
        self.assertIn("No pull request was opened: the evidence is stale", chat_history.response(state))

    def test_a_first_message_is_only_answered(self):
        state = {"status": "RUNNING"}
        publish_turn.finish(state, self.REPORT, {})
        self.assertEqual("TASK_COMPLETE", state["status"])
        self.assertNotIn(publish_turn.KEY, state)

    def test_only_the_turn_that_asked_opens_one(self):
        state = {
            "status": "TASK_COMPLETE",
            "turns": [{"event_id": "feedback-1"}, {"event_id": "feedback-2"}],
            publish_turn.KEY: {"event_id": "feedback-1"},
        }
        saved = []
        self.assertEqual("", pull_request.deliver_requested(state, "/w", "/r", saved.append))
        self.assertEqual([], saved)


class BodyCompactionTests(unittest.TestCase):
    """Issue #4576: oversized evidence.md compacts deterministically under MAX_BODY while keeping verbatim disk copy and redaction guard."""

    RUN_DIR = Path("/ws/.autocode/runs/20261205-115443-agent-7b568b")
    BASE = "5d1b7029f5aabbccddeeff001122334455667788"

    def _live_shaped_markdown(self, *, criteria_count: int = 23, obligation_rows: int = 37) -> tuple[str, list[str]]:
        check_hashes = [f"{idx:064x}" for idx in range(1, 10)]
        passed_names = [
            f"tests.test_suite_{i}.CaseTests.test_behavior_under_combined_routing_{i}" for i in range(1, 130)
        ]
        results_json = json.dumps(
            {
                "collection_errors": [],
                "complete": True,
                "failed": [],
                "passed": passed_names,
                "skipped": [],
                "total": len(passed_names),
            }
        )
        inline_probe = (
            "/private/tmp/run/.venv/bin/python -c '<br>"
            + "<br>".join(
                f"assert stage_decisions.view(state_{line})['decision'] == 'skip'  # verify invariant {line}"
                for line in range(1, 165)
            )
            + '<br>print("ALL_PROBES_OK")<br>\''
        )
        lines = [
            "## AutoCode evidence",
            "",
            "Run **20261205-115443-agent-7b568b**: TASK_COMPLETE (build).",
            "Provider evidence: **live**; configured CLI sessions. Verified.",
            "This record reports what was checked. Review the diff; completion is evidence, not proof of correctness.",
            "",
            "## Intended outcome",
            "",
            "Record deterministic tester skip rows on combined-review runs without altering stage routing.",
            "",
            "Agreed plan: r12:" + ("a" * 64) + ". Completed: 2026-12-06T12:00:00+00:00.",
            "Plan goal hash: "
            + ("b" * 64)
            + " (what `autocode plan --check FILE` prints for a file holding exactly this plan).",
            "Elapsed wall time (including input waits): 4200.5 seconds.",
            "Checked source snapshot: " + ("c" * 64) + "; base commit: " + self.BASE + ".",
            "Content snapshot checked before delivery; a later delivery commit is not a tested Git SHA",
            "",
            "## Approvals",
            "",
            "Who approved the plan and each review, edited the plan or resumed the run from a pause, oldest first.",
            "",
            "| When | Decision | Git identity | Host | Command | Name given with --as |",
            "| --- | --- | --- | --- | --- | --- |",
            "| 2026-12-06T09:00:00+00:00 | Plan r12 approved | Dev <dev@example.test> | host | autocode approve | agent-review |",
            "",
            "## First interaction",
            "",
            "| Milestone | First observed at | Seconds from launch |",
            "| --- | --- | ---: |",
            "| Plan shown for approval | 2026-12-05T12:15:00+00:00 | 120.0 |",
            "",
            "## Acceptance criteria",
            "",
            "| ID | Criterion | Result | Evidence |",
            "| --- | --- | --- | --- |",
        ]
        for idx in range(1, criteria_count + 1):
            crit_text = (
                f'Combined-review skip behavior {idx}. Given a saved run with `settings.review_routing == "combined"` '
                + ("and deterministic pipeline projection across saved and resumed states, " * 14)
            )
            ev_text = (
                f"Verified by `tests.test_stage_decisions.test_ac{idx}` (exit 0), check-replay check[0] (exit 0), "
                + ("and validator-05.json check citations with clean replay. " * 6)
            )
            lines.append(f"| AC{idx} | {crit_text} | PASS, validator: PASS | {ev_text} |")

        lines += [
            "",
            "## Independent checks",
            "",
            "Artifact references below are local files, not publicly hosted evidence.",
            "",
            "| Command | Exit | Timed out | Seconds | Artifact (SHA-256) | Results |",
            "| --- | --- | --- | --- | --- | --- |",
            f"| python -m unittest discover | 0 | False | 182.06 | /run/check-replay/scratch-01.log ({check_hashes[0]}) | {results_json} |",
            f"| env AUTOCODE_CALLER= python -m unittest tests.test_workflow | 0 | False | 181.1 | /run/check-replay/scratch-02.log ({check_hashes[1]}) | {results_json} |",
            f"| ruff check tools/ tests/ | 0 | False | 0.39 | /run/check-replay/scratch-03.log ({check_hashes[2]}) | not recorded |",
            f"| ruff format --check tools/ tests/ | 0 | False | 0.40 | /run/check-replay/scratch-04.log ({check_hashes[3]}) | not recorded |",
            f"| mypy tools/ | 0 | False | 2.18 | /run/check-replay/scratch-05.log ({check_hashes[4]}) | not recorded |",
            f"| {inline_probe} | 0 | False | 47.84 | /run/check-replay/scratch-06.log ({check_hashes[5]}) | not recorded |",
            f"| {inline_probe} | 0 | False | 1.85 | /run/check-replay/scratch-07.log ({check_hashes[6]}) | not recorded |",
            f"| {inline_probe} | 0 | False | 4.86 | /run/check-replay/scratch-08.log ({check_hashes[7]}) | not recorded |",
            f"| {inline_probe} | 0 | False | 0.23 | /run/check-replay/scratch-09.log ({check_hashes[8]}) | not recorded |",
            "",
            "## Regression proof",
            "",
            "Runner verdict: PASS.",
            "Fail-before/pass-after tests: tests.test_stage_decisions.StatusViewTests.test_ac1_combined_review_status_view_carries_the_tester_skip_row",
            "- focused command: python -m unittest tests.test_stage_decisions",
            "",
            "## Changed-code evidence gate",
            "",
            "Runner gate: **PASS**. Every changed product line is covered by a mutation-sensitive test or accepted reason.",
            "Source: " + ("c" * 64) + ". Proof context: " + ("d" * 64) + ".",
            "Deterministic fallback: none.",
            "",
            "| Gap | File:line (SHA-256) | Status | Execution / mutation | Fallback | Reason / evidence |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for idx in range(1, obligation_rows + 1):
            lines.append(
                f"| changed-code:{idx:064x} | tools/autocode_workflow.py:{150 + idx} ({'e' * 64}): state['stage_skips'].append(entry) | "
                f"excepted | executed=True; mutation demonstrated=False; survived | none | "
                + ("Independently accepted Tester reason citing probe trace and unit suite; " * 10)
                + " |"
            )
        lines += [
            "",
            "### Recorded changed-code repair decisions",
            "",
            "These historical decisions retain their own source and proof context; they do not satisfy current gaps.",
            "- 2026-12-06T05:49:27+00:00: Completion Reviewer; " + ("unresolved gap history " * 180),
            "",
            "## Review findings",
            "",
            "- F-101 [closed, major]: Clean-copy check replay environment variable fixed and re-verified.",
            "",
            "## Roles and models",
            "",
            "| Job | Backend | Model | Prompt set (SHA-256) | Seconds | Result |",
            "| --- | --- | --- | --- | --- | --- |",
            *[f"| Builder | kilocode | glm-5.4 | {'f' * 64} | 42.1 | exit 0 |" for _ in range(80)],
            "",
            "## Reported usage",
            "",
            "Total requests: 80.",
            "",
            "## Not verified",
            "",
            "- Agreed limitation: live third-party GUI rendering was not exercised in headless CI.",
            "",
        ]
        return "\n".join(lines), check_hashes

    def test_within_limit_body_stays_exact_verbatim(self):
        md = "## AutoCode evidence\n\nSmall report.\n\n## Not verified\n\nNone.\n"
        out = pull_request.body(md, " tools/a.py | 2 +-", self.RUN_DIR, self.BASE)
        self.assertEqual(1, out.count(md.rstrip("\n")))
        self.assertLessEqual(len(out), pull_request.MAX_BODY)

    def test_unsafe_secret_is_caught_before_compaction_can_drop_it(self):
        canary = "ghp_CANARY0123456789abcdef0123456789ab"
        md, _ = self._live_shaped_markdown()
        self.assertGreater(len(md), pull_request.MAX_BODY)
        # Place secret inside both an oversized <br> command cell and a repair-decisions line that compaction elides.
        for injected in (
            md.replace("ALL_PROBES_OK", canary, 1),
            md.replace("unresolved gap history ", f"secret {canary} ", 1),
        ):
            with (
                self.subTest(where=injected[:40]),
                self.assertRaisesRegex(pull_request.PullRequestError, "unsafe to publish"),
            ):
                pull_request.body(injected, " tools/a.py | 2 +-", self.RUN_DIR, self.BASE)

    def test_live_shaped_oversized_evidence_compacts_under_limit_and_preserves_spine(self):
        import autocode_util as util

        for obl_rows in (0, 37):
            with self.subTest(obligation_rows=obl_rows):
                md, check_hashes = self._live_shaped_markdown(criteria_count=23, obligation_rows=obl_rows)
                self.assertGreater(len(md), pull_request.MAX_BODY)
                diffstat = " tools/autocode_workflow.py | 18 +++++++++++++-----\n 1 file changed, 13 insertions(+), 5 deletions(-)"
                out = pull_request.body(md, diffstat, self.RUN_DIR, self.BASE)
                self.assertLessEqual(len(out), pull_request.MAX_BODY)
                self.assertEqual(out, util.redact(out))
                self.assertIn("evidence.md", out)
                self.assertIn("--inspect-evidence", out)
                for required in (
                    "## AutoCode evidence",
                    "## Intended outcome",
                    "Record deterministic tester skip rows on combined-review runs",
                    "## Approvals",
                    "Plan r12 approved",
                    "## Acceptance criteria",
                    "## Independent checks",
                    "## Regression proof",
                    "Runner verdict: PASS.",
                    "## Not verified",
                    "Agreed limitation: live third-party GUI rendering",
                    "## Changes",
                    "tools/autocode_workflow.py | 18",
                    f"Opened by AutoCode from run `{self.RUN_DIR.name}`, base commit `{self.BASE[:12]}`.",
                ):
                    self.assertIn(required, out)
                for idx in range(1, 24):
                    self.assertIn(f"| AC{idx} |", out)
                self.assertGreaterEqual(out.count("PASS, validator: PASS"), 23)
                for idx, digest in enumerate(check_hashes, start=1):
                    self.assertIn(f"/run/check-replay/scratch-{idx:02d}.log ({digest})", out)

    def test_synthetic_unstructured_oversized_markdown_fits_within_limit(self):
        import autocode_util as util

        md = (
            "## AutoCode evidence\n\n"
            + ("Synthetic evidence line without tables. " * 2500)
            + "\n## Not verified\n\n- Caveat Z.\n"
        )
        self.assertGreater(len(md), 95_000)
        out = pull_request.body(md, " app.py | 1 +", self.RUN_DIR, self.BASE)
        self.assertLessEqual(len(out), pull_request.MAX_BODY)
        self.assertEqual(out, util.redact(out))
        self.assertIn("evidence.md", out)
        self.assertIn("## Changes", out)
        self.assertIn("app.py | 1 +", out)


class PullRequestCliTests(unittest.TestCase):
    """A run builds in its own worktree, completes, and its pull request opens with no model call."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="pr-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.remote = root / "acme" / "widgets.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        for key, value in GIT_TEST_CONFIG.items():  # the push's receive-pack does not see tests/__init__.py's config
            subprocess.run(["git", "-C", str(self.remote), "config", key, value], check=True)
        self.project = root / "project"
        self.project.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("remote", "add", "origin", str(self.remote))
        bindir = root / "bin"
        bindir.mkdir()
        shutil.copy2(TOOLS / "live_fixture_provider.py", bindir / "codex")
        (bindir / "codex").chmod(0o755)
        server = HTTPServer(("127.0.0.1", 0), _FakeGitHub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        _FakeGitHub.pulls = []
        self.env = {
            key: value for key, value in os.environ.items() if key not in ("OPENAI_API_KEY", "CODEX_API_KEY")
        } | {
            "GIT_AUTHOR_NAME": "T",
            "GIT_AUTHOR_EMAIL": "t@example.test",
            "GIT_COMMITTER_NAME": "T",
            "GIT_COMMITTER_EMAIL": "t@example.test",
            "PATH": f"{bindir}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "AUTOCODE_HOME": str(root / "registry"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "AUTOCODE_GITHUB_API": f"http://127.0.0.1:{server.server_port}",
            "GITHUB_TOKEN": "t",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-C", str(cwd or self.project), "-c", "user.name=T", "-c", "user.email=t@example.test", *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def autocode(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(TOOLS / "autocode.py"), *args],
            cwd=cwd or self.project,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=300,
        )

    def build(self) -> TaskRun:
        """The greeting CLI, built and completed in a worktree and branch of its own."""
        started = self.autocode("--brief", BRIEF, "--build-in-worktree", *FIXTURE_OPTIONS)
        self.assertEqual(2, started.returncode, started.stdout + started.stderr)
        (worktree,) = (self.project / ".autocode/worktrees").iterdir()
        (run_dir,) = (worktree / ".autocode/runs").iterdir()
        run = TaskRun(worktree, run_dir, env=self.env)
        run.advance_until_input()
        run.approve_plan(run.status()["needs"]["token"])
        run.advance_until_input()
        self.assertTrue(run.status()["done"])
        return run

    def pr(self, run: TaskRun, *args):
        return self.autocode("pr", "--workspace", str(run.workspace), "--run-dir", str(run.run_dir), *args)

    def remote_branch(self, branch):
        return self.git("ls-remote", str(self.remote), f"refs/heads/{branch}").split("\t")[0]

    def test_a_finished_run_opens_its_pull_request_from_the_named_command(self):
        run = self.build()
        view = run.status()
        offered = view["pull_request"]
        branch = view["worktree"]["branch"]
        self.assertEqual(
            ("Open pull request", None, "acme/widgets"), (offered["label"], offered["url"], offered["repository"])
        )
        tip = self.git("rev-parse", f"refs/heads/{branch}")

        checked = self.pr(run)
        self.assertEqual(0, checked.returncode, checked.stderr)
        self.assertIn("Nothing has been pushed", checked.stdout)
        self.assertEqual(("", []), (self.remote_branch(branch), _FakeGitHub.pulls))

        opened = self.autocode(*offered["next_command"])  # the command the view names, exactly
        self.assertEqual(0, opened.returncode, opened.stdout + opened.stderr)
        result = json.loads(opened.stdout.splitlines()[-1])
        self.assertEqual(("https://github.example/acme/widgets/pull/1", True), (result["url"], result["opened"]))
        self.assertEqual(tip, self.remote_branch(branch))
        (pull,) = _FakeGitHub.pulls
        self.assertEqual((branch, "main", True), (pull["head"], pull["base"], pull["draft"]))
        self.assertEqual("Provide a deterministic greeting CLI", pull["title"])
        self.assertIn(run.evidence_report()["markdown"].rstrip("\n"), pull["body"])
        self.assertIn("greet.py", pull["body"])
        after = run.status()["pull_request"]
        self.assertEqual((pull["html_url"], "Update pull request"), (after["url"], after["label"]))

        # Pressing again pushes to the same pull request; it never opens a second one.
        again = self.autocode(*offered["next_command"])
        self.assertEqual(0, again.returncode, again.stderr)
        self.assertFalse(json.loads(again.stdout.splitlines()[-1])["opened"])
        self.assertEqual(1, len(_FakeGitHub.pulls))

        # Source edited after completion is not what was checked: refused, and nothing is pushed.
        (Path(run.workspace) / "greet.py").write_text("print('edited')\n")
        refused = self.autocode(*offered["next_command"])
        self.assertEqual(1, refused.returncode, refused.stdout)
        self.assertIn("error", json.loads(refused.stdout.splitlines()[-1]))
        self.assertEqual(tip, self.remote_branch(branch))

    def test_create_a_pr_after_the_task_opens_it_with_no_planning(self):
        run = self.build()
        stages_before = len(json.loads((Path(run.run_dir) / "state.json").read_text())["stages"])
        said = self.autocode(
            "--workspace",
            str(run.workspace),
            "--run-dir",
            str(run.run_dir),
            "--follow-up",
            "Open a pull request for this.",
        )
        self.assertEqual(0, said.returncode, said.stderr)
        run.advance_until_input()
        view = run.status()
        self.assertTrue(view["done"], f"{view['status']}: {view.get('stop_reason')}")
        self.assertEqual("https://github.example/acme/widgets/pull/1", view["pull_request"]["url"])
        (pull,) = _FakeGitHub.pulls
        self.assertEqual(view["worktree"]["branch"], pull["head"])
        self.assertEqual(self.git("rev-parse", f"refs/heads/{pull['head']}"), self.remote_branch(pull["head"]))
        state = json.loads((Path(run.run_dir) / "state.json").read_text())
        # Requirements alone ran for the follow-up: no Planner, Builder or review was spent on it.
        self.assertEqual(["requirements_gather"], [row["stage"] for row in state["stages"][stages_before:]])
        self.assertEqual("opened", state[publish_turn.KEY]["outcome"]["kind"])
        self.assertIn("Opened pull request https://github.example/acme/widgets/pull/1", chat_history.response(state))

    def test_open_pull_request_compacts_oversized_report_without_touching_evidence_md_on_disk(self):
        import autocode_github as github

        run = self.build()
        evidence_file = Path(run.run_dir) / "evidence.md"
        original_disk_bytes = evidence_file.read_bytes()
        oversized_md, check_hashes = BodyCompactionTests()._live_shaped_markdown(criteria_count=23, obligation_rows=37)
        view = run.status()
        report = {**run.evidence_report(), "markdown": oversized_md}
        client = github.Client(token="t", api=self.env["AUTOCODE_GITHUB_API"])
        opened = pull_request.open_pull_request(
            view, report, workspace=run.workspace, run_dir=run.run_dir, client=client
        )
        self.assertTrue(opened["opened"])
        self.assertEqual("https://github.example/acme/widgets/pull/1", opened["url"])
        self.assertEqual(original_disk_bytes, evidence_file.read_bytes())
        (pull,) = _FakeGitHub.pulls
        self.assertLessEqual(len(pull["body"]), pull_request.MAX_BODY)
        self.assertIn(f"/run/check-replay/scratch-01.log ({check_hashes[0]})", pull["body"])


class LocalPriorReviewReportPullRequestTests(unittest.TestCase):
    """`autocode pr` accepts an intact local prior review report excluded from the branch and refuses drift."""

    def test_open_pull_request_accepts_intact_local_review_report_and_refuses_tampering(self):
        temp = tempfile.TemporaryDirectory(prefix="pr-local-report-")
        self.addCleanup(temp.cleanup)
        project = Path(temp.name).resolve() / "project"
        project.mkdir()
        workspaces.git(project, "init", "-q")
        workspaces.git(project, "config", "user.name", "T")
        workspaces.git(project, "config", "user.email", "t@example.test")
        workspaces.git(project, "remote", "add", "origin", "git@github.com:acme/widgets.git")
        (project / "app.py").write_text("old\n")
        workspaces.git(project, "add", "app.py")
        workspaces.git(project, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")

        data = workspaces.create(project, "Review then fix")
        tree = Path(data["workspace"])
        run_dir = tree / ".autocode/runs/r1"
        run_dir.mkdir(parents=True)
        before_ref = run_dir / "turn1.before.json"
        util.atomic_json(before_ref, util.snapshot(tree))

        review_plan = body()
        review_plan["git_delivery"] = None
        review_plan["milestones"] = [
            {
                "id": "M1",
                "objective": "Review",
                "acceptance_criteria": ["C1"],
                "affected_paths": ["review/findings.json"],
            }
        ]
        review_contract = {"task_id": "t", "revision": 1, "body": review_plan}
        review_contract["hash"] = util.digest(review_contract)
        review_event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(review_contract)}
        review_contract.update(approval_status="approved", approval_event=review_event, origin="draft_plan")

        state = {
            "version": 3,
            "task_id": "t",
            "status": "TASK_COMPLETE",
            "phase": "COMPLETE",
            "completed_at": "2026-12-16T00:00:00Z",
            "task": "Review PR",
            "run_dir": str(run_dir),
            "workspace": str(tree),
            "project_workspace": str(project),
            "task_branch": data["branch"],
            "base_commit": data["base_commit"],
            "settings": {},
            "workflow": {"kind": "review", "reason": "review", "signals": [], "source": "model", "then": "draft_plan"},
            "goal_contract": review_contract,
            "user_events": [review_event],
        }
        report = tree / "review/findings.json"
        report.parent.mkdir(parents=True)
        report_bytes = b'{"verdict": "request_changes", "findings": [{"id": "F1"}]}\n'
        report.write_bytes(report_bytes)
        report.chmod(0o644)
        expected_mode = stat.S_IMODE(report.lstat().st_mode)
        after_turn1 = source_scope.snapshot(tree, state)
        after_ref = run_dir / "turn1.after.json"
        util.atomic_json(after_ref, after_turn1)
        state["stages"] = [
            {"stage": "requirements_gather", "exit_code": 0, "before_ref": str(before_ref)},
            {
                "stage": "builder",
                "exit_code": 0,
                "contract_hash": review_contract["hash"],
                "source_revision": after_turn1["revision"],
                "before_ref": str(before_ref),
                "after_ref": str(after_ref),
            },
        ]
        state["validation"] = {
            "verdict": "PASS",
            "source_revision": after_turn1["revision"],
            "contract_hash": review_contract["hash"],
            "contract_revision": review_contract["revision"],
        }

        follow_up.accept(state, "Fix them.", tree, "2026-12-16T00:01:00Z")
        state["workflow"] = {"kind": "build", "reason": "fix", "signals": [], "source": "model", "then": "draft_plan"}
        fix_plan = body()
        fix_plan["git_delivery"] = {"kind": "atomic_commit", "message": "Fix blocking findings"}
        fix_plan["milestones"] = [
            {"id": "M1", "objective": "Fix", "acceptance_criteria": ["C1"], "affected_paths": ["app.py"]}
        ]
        fix_contract = {"task_id": "t", "revision": 2, "body": fix_plan}
        fix_contract["hash"] = util.digest(fix_contract)
        fix_event = {"kind": "goal_approval", "actor": "user_cli", "token": identity.token(fix_contract)}
        fix_contract.update(approval_status="approved", approval_event=fix_event, origin="revise_plan")
        state["contract_history"] = [review_contract]
        state["validation_archive"] = [{"reason": "Superseded", "validation": state["validation"]}]
        state["goal_contract"] = fix_contract
        state["user_events"].append(fix_event)
        (tree / "app.py").write_text("fixed\n")
        self.assertTrue(git_delivery.prepare(state, tree, source_scope.snapshot(tree, state)))
        state["status"] = "TASK_COMPLETE"
        (run_dir / "state.json").write_text(json.dumps(state))
        worktrees.deliver(state, tree)

        view = {"done": True, "status": "TASK_COMPLETE", "worktree": {"kind": "worktree", "branch": data["branch"]}}
        evidence_report = {
            "availability": "current",
            "markdown": "## AutoCode evidence\n\nVerified.\n",
            "document": {"plan": {"intended_outcome": "Fix blocking findings"}},
        }
        preview = pull_request.open_pull_request(view, evidence_report, workspace=tree, run_dir=run_dir, push=False)
        self.assertEqual(data["branch"], preview["branch"])
        self.assertNotIn("review/findings.json", preview["body"])
        self.assertEqual(report_bytes, report.read_bytes())

        # Any tamper (mode change, byte edit, symlink, hardlink, unrelated sibling) refuses PR creation.
        report.chmod(0o600 if expected_mode != 0o600 else 0o640)
        with self.assertRaises(pull_request.PullRequestError):
            pull_request.open_pull_request(view, evidence_report, workspace=tree, run_dir=run_dir, push=False)
        report.chmod(expected_mode)

        report.write_bytes(report_bytes + b"tampered\n")
        with self.assertRaises(pull_request.PullRequestError):
            pull_request.open_pull_request(view, evidence_report, workspace=tree, run_dir=run_dir, push=False)
        report.write_bytes(report_bytes)
        report.chmod(expected_mode)

        mirror = run_dir / "mirror.json"
        mirror.write_bytes(report_bytes)
        mirror.chmod(expected_mode)
        report.unlink()
        report.symlink_to(mirror)
        with self.assertRaises(pull_request.PullRequestError):
            pull_request.open_pull_request(view, evidence_report, workspace=tree, run_dir=run_dir, push=False)
        report.unlink()
        os.link(mirror, report)
        with self.assertRaises(pull_request.PullRequestError):
            pull_request.open_pull_request(view, evidence_report, workspace=tree, run_dir=run_dir, push=False)
        report.unlink()
        report.write_bytes(report_bytes)
        report.chmod(expected_mode)
        (tree / "review/extra.json").write_text("{}\n")
        with self.assertRaises(pull_request.PullRequestError):
            pull_request.open_pull_request(view, evidence_report, workspace=tree, run_dir=run_dir, push=False)


if __name__ == "__main__":
    unittest.main()
