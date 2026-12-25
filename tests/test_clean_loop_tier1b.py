"""Tier 1B zero-spend deterministic fault & replay suite for Track B2 (``src/autocode/loop/`` + ``worktree/``).

Proves every Tier 1B requirement from ``docs/plans/simplification-architecture-plan.md:209-212``:
1. Cold Round-2 ``finalize_plan`` bounce & hard 2-call planning cap (no cap renewal, no
   ``stuck-investigation``, clean ``NEEDS_INPUT`` with open concerns) + stale-token refusal.
2. Strict cross-vendor quota failover (moves to signed-in independent vendor OR stops honestly
   at ``STOPPED / quota_exhausted``; never falls back to same vendor).
3. Advisory ``affected_paths`` (Go ``http2/transport_test.go`` pattern: Builder edits unlisted
   test/helper files cleanly with 0 machinery pauses and 0 hard-reverts).
4. Bounded Builder rework -> deterministic re-proof -> Verifier sign-off -> ``DONE`` +
   source-tree-pinned PR receipt, plus ``repair_cap_reached`` -> ``STOPPED``.
5. Report-free Builder crash recovery (dead-lease reclaim + ``inflight_launch`` reconciliation),
   read-only Verifier tamper rejection, and ``NEEDS_INPUT (ambiguity_questions)`` resume.
6. File-type-aware ``docs_only``, ``guard:`` pass-to-pass refactor, and ``bugfix-superseded-test``
   parity across unattended ``LoopController`` and interactive ``verify_plan_workspace``.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"

_STASHED: dict[str, ModuleType] = {}
_ADDED_SRC = False
_LOOP: ModuleType | None = None
_PROV: ModuleType | None = None
_WT: ModuleType | None = None


def setUpModule() -> None:
    global _ADDED_SRC, _LOOP, _PROV, _WT
    _STASHED.clear()
    for name in list(sys.modules):
        if name == "autocode" or name.startswith("autocode."):
            _STASHED[name] = sys.modules.pop(name)
    src_str = str(SRC_DIR)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
        _ADDED_SRC = True
    elif sys.path[0] != src_str:
        sys.path.remove(src_str)
        sys.path.insert(0, src_str)
    _PROV = importlib.import_module("autocode.providers")
    _WT = importlib.import_module("autocode.worktree")
    _LOOP = importlib.import_module("autocode.loop")


def tearDownModule() -> None:
    global _ADDED_SRC, _LOOP, _PROV, _WT
    for name in list(sys.modules):
        if name == "autocode" or name.startswith("autocode."):
            sys.modules.pop(name, None)
    sys.modules.update(_STASHED)
    _STASHED.clear()
    src_str = str(SRC_DIR)
    if _ADDED_SRC and src_str in sys.path:
        sys.path.remove(src_str)
        _ADDED_SRC = False
    _LOOP = None
    _PROV = None
    _WT = None


def _lp() -> ModuleType:
    assert _LOOP is not None
    return _LOOP


def _pr() -> ModuleType:
    assert _PROV is not None
    return _PROV


def _wt() -> ModuleType:
    assert _WT is not None
    return _WT


def _make_git_repo(root: Path, files: Mapping[str, str]) -> str:
    root.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=root, env=env, check=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class _ScriptedBackend:
    """Deterministic in-process RunnableBackend fake with call log & scriptable handlers."""

    def __init__(
        self,
        backend_name: str,
        *,
        signed_in: bool = True,
        handler: Callable[[Any], Any] | None = None,
    ) -> None:
        pr = _pr()
        self._spec = pr.APPROVED_BACKEND_SPECS[backend_name]
        self._signed_in = signed_in
        self._handler = handler
        self.calls: list[Any] = []

    @property
    def name(self) -> str:
        return str(self._spec.name)

    @property
    def label(self) -> str:
        return str(self._spec.label)

    @property
    def executable(self) -> str:
        return str(self._spec.executable)

    @property
    def configured(self) -> bool:
        return bool(self._spec.configured)

    @property
    def default_models(self) -> Mapping[str, str]:
        return self._spec.default_models

    def login_check(self, workspace: Path | None = None) -> Any:
        pr = _pr()
        if not self._signed_in:
            return pr.LoginStatus(signed_in=False, reason=f"{self.name} logged out")
        return pr.LoginStatus(
            signed_in=True, account=self.name, billing="subscription", models=self._spec.listed_models
        )

    def check_route(self, role: str, route: Any, workspace: Path | None = None) -> None:
        if not self._signed_in:
            raise RuntimeError(f"{self.name} logged out")

    def local_settings(self, workspace: Path | None = None) -> Any:
        pr = _pr()
        return pr.TransportIdentity(provider=self.name, executable=f"/usr/bin/{self.executable}", version="1.0.0")

    def run(self, request: Any) -> Any:
        self.calls.append(request)
        if self._handler is None:
            raise AssertionError(f"Unexpected call to {self.name} for role {request.role}")
        res = self._handler(request)
        if request.report_path is not None and res.exit_code == 0 and res.final_text:
            request.report_path.parent.mkdir(parents=True, exist_ok=True)
            request.report_path.write_text(res.final_text, encoding="utf-8")
        return res


def _plan_json(
    *,
    summary: str = "Fix clamp upper bound and validate lo <= hi.",
    advisory_paths: list[str] | None = None,
    guard_only: bool = False,
    guards: list[dict[str, str]] | None = None,
    supersedes: list[dict[str, str]] | None = None,
) -> str:
    return json.dumps(
        {
            "status": "ready",
            "questions": [],
            "plan": {
                "summary": summary,
                "guard_only": guard_only,
                "allow_import_seam": True,
                "milestones": [
                    {
                        "id": "M1",
                        "title": "Implement fix",
                        "description": "Fix clamp logic and cover boundaries with tests.",
                        "acceptance_criteria": ["clamp(11, 0, 10) == 10", "clamp(5, 10, 0) raises ValueError"],
                        "advisory_paths": advisory_paths if advisory_paths is not None else ["calc.py"],
                        "guard_only": guard_only,
                    }
                ],
                "guards": guards or [],
                "supersedes": supersedes or [],
                "assumptions": [],
                "constraints": [],
                "exclusions": [],
            },
        }
    )


class Tier1BLoopFaultAndReplayTests(unittest.TestCase):
    def test_architect_can_ask_a_plain_question_without_fabricating_a_plan(self) -> None:
        roles = importlib.import_module("autocode.loop.roles")
        self.assertEqual(["object", "null"], roles.ARCHITECT_SCHEMA["properties"]["plan"]["type"])
        report = {"status": "needs_input", "questions": ["Which input?"], "plan": None}
        outcome = roles.parse_architect_output(json.dumps(report), revision=1)
        self.assertEqual(("Which input?",), outcome.questions)
        self.assertIsNone(outcome.plan)
        for invalid in ({"status": "ready"}, {"questions": [{"question": "Which input?", "answer": "assumed"}]}):
            with self.assertRaises(roles.PlanError):
                roles.parse_architect_output(json.dumps({**report, **invalid}), revision=1)
        self.assertIn('"questions":["Which', roles.build_architect_prompt("Clarify inputs"))

    def test_architect_guard_schema_matches_plan_and_rejects_missing_checks(self) -> None:
        lp = _lp()
        roles = importlib.import_module("autocode.loop.roles")
        item = roles.ARCHITECT_SCHEMA["properties"]["plan"]["properties"]["guards"]["items"]
        for fields in ({}, {"test_name": " ", "command": ""}, {"test_name": "test_keep", "command": "make test"}):
            with self.subTest(fields=fields), self.assertRaises(lp.PlanError):
                roles.parse_architect_output(_plan_json(guards=[{"criterion_id": "AC1", **fields}]), revision=1)
        options = item["anyOf"]
        self.assertEqual(
            {frozenset(("criterion_id", field)) for field in ("test_name", "command")},
            {frozenset(option["required"]) for option in options},
        )
        for option in options:
            self.assertFalse(option["additionalProperties"])
            self.assertEqual(set(option["required"]), set(option["properties"]))
        report = _plan_json(
            guards=[
                {"criterion_id": "AC1", "test_name": "test_keep"},
                {"criterion_id": "AC1", "command": "make test"},
            ]
        )
        plan = roles.parse_architect_output(report, revision=1).plan
        self.assertEqual(["test_keep", None], [guard.test_name for guard in plan.guards])
        self.assertEqual([None, "make test"], [guard.command for guard in plan.guards])

    def test_misfiled_checks_are_rejected_before_approval(self) -> None:
        lp = _lp()
        for command in ("cd nested && python suite.py", "cd 'client app' && npm test"):
            raw = _plan_json(guards=[{"criterion_id": "G", "test_name": command}])
            with self.assertRaisesRegex(lp.PlanError, "command"):
                lp.parse_architect_output(raw, revision=1)
        for command in ("check: run pytest", "check: run node --test"):
            raw = _plan_json(guards=[{"criterion_id": "G", "command": command}])
            with self.assertRaisesRegex(lp.PlanError, "raw shell"):
                lp.parse_architect_output(raw, revision=1)
        unanswered = json.loads(_plan_json())
        unanswered["questions"] = ["Which behavior?"]
        with self.assertRaisesRegex(lp.PlanError, "needs_input"):
            lp.parse_architect_output(json.dumps(unanswered), revision=1)
        for criterion in ("AC1: check: run make test", "2. check: run cargo test"):
            data = json.loads(_plan_json())
            data["plan"]["milestones"][0]["acceptance_criteria"] = [criterion]
            with self.assertRaisesRegex(lp.PlanError, "check: run"):
                lp.parse_architect_output(json.dumps(data), revision=1)
        raw = _plan_json(guards=[{"criterion_id": "G", "test_name": "handles a && b"}])
        self.assertIsNotNone(lp.parse_architect_output(raw, revision=1).plan)

    def test_named_guard_admission_does_not_probe_project_python(self) -> None:
        controller = importlib.import_module("autocode.loop.controller")
        named = _plan_json(guards=[{"criterion_id": "keep", "test_name": "test_keep"}])
        with tempfile.TemporaryDirectory() as tmp, patch("autocode.proof.verify._has_python_module") as probe:
            root = Path(tmp)
            project = root / "library"
            (project / "tests").mkdir(parents=True)
            (project / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
            (project / "tests/test_keep.py").write_text("def test_keep(): pass\n")
            for workspace in (root, project):
                outcome = controller._admit_architect_report(named, 1, workspace)
                self.assertEqual("test_keep", outcome.plan.guards[0].test_name)
            probe.assert_not_called()

    def test_malformed_architect_reports_repair_once_on_the_same_route(self) -> None:
        lp, pr = _lp(), _pr()
        valid = _plan_json(summary="Fix pagination and preserve the original tests.")
        malformed = (
            valid[:-2],
            valid.replace('"summary":', '"summary"', 1),
            valid + '\nCheckpoint: {"status":"ready"}',
        )

        named = _plan_json(guards=[{"criterion_id": "keep", "test_name": "test_keep"}])
        command = _plan_json(guards=[{"criterion_id": "keep", "command": "mvn -Dtest=KeepTest#test_keep test"}])
        for name, replies, expected, expected_reviews, cost_limit in (
            ("maven", [named, command], "NEEDS_INPUT", 1, 1.0),
            ("make", [named, named], "STOPPED", 0, 1.0),
            ("opaque", [named, named], "STOPPED", 0, 1.0),
            ("outer_brace", [valid[:-1]], "NEEDS_INPUT", 1, 1.0),
            ("duplicate", [valid + "\n" + valid], "NEEDS_INPUT", 1, 1.0),
            ("conflict", [valid + "\n" + valid.replace("pagination", "sorting"), valid], "NEEDS_INPUT", 1, 1.0),
            (
                "formatted_command",
                [valid.replace("clamp(11, 0, 10) == 10", "check: run `python test.py` exits 0."), valid],
                "NEEDS_INPUT",
                1,
                1.0,
            ),
            (
                "bad_guard",
                [_plan_json(guards=[{"criterion_id": "G", "test_name": "test_keep", "command": "make test"}]), valid],
                "NEEDS_INPUT",
                1,
                1.0,
            ),
            (
                "object_questions",
                [
                    valid.replace(
                        '"questions": []', '"questions": [{"question": "Which behavior?", "options": ["X","Y"]}]'
                    ),
                    valid,
                ],
                "NEEDS_INPUT",
                1,
                1.0,
            ),
            ("draft", [malformed[0], valid], "NEEDS_INPUT", 1, 1.0),
            ("revision", [valid, malformed[2], valid], "NEEDS_INPUT", 2, 1.0),
            ("twice", [malformed[0], malformed[1]], "STOPPED", 0, 1.0),
            ("budget", [malformed[1]], "STOPPED", 0, 0.01),
        ):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as workspace:
                tmp = Path(workspace)
                repo = tmp / "repo"
                fixtures = {
                    "maven": {"pom.xml": "<project/>"},
                    "make": {"Makefile": "test:\n\ttrue\n"},
                    "opaque": {"package.json": '{"scripts":{"test":"custom-suite"}}'},
                }
                _make_git_repo(repo, fixtures.get(name, {"calc.py": "answer = 1\n"}))
                reports = iter(replies)
                reviews = iter(
                    [
                        '{"approved":false,"summary":"Revise","concerns":[{"id":"C1","severity":"blocking",'
                        '"summary":"Clarify the guard","file_ref":"calc.py","requested_change":"Keep the original test"}]}',
                        '{"approved":true,"summary":"Approved","concerns":[]}',
                    ]
                    if name == "revision"
                    else ['{"approved":true,"summary":"Approved","concerns":[]}']
                )
                primary = _ScriptedBackend(
                    "kilocode",
                    handler=lambda _: pr.RunResult(
                        exit_code=0, final_text=next(reports), input_tokens=11, output_tokens=7, cost_usd=0.01
                    ),
                )
                reviewer = _ScriptedBackend(
                    "agy",
                    handler=lambda _: pr.RunResult(exit_code=0, final_text=next(reviews), cost_usd=0.01),
                )
                registry = pr.BackendRegistry()
                registry.register(primary)
                registry.register(reviewer)
                route = pr.RouteSpec("kilocode", "alibaba-token-plan/glm-5.4", "high")
                ctrl = lp.LoopController(
                    run_dir=tmp / "run",
                    registry=registry,
                    config=lp.LoopConfig(
                        primary_route=route,
                        verifier_route=pr.RouteSpec("agy", "gemini-4-neon", "high"),
                        max_cost_usd=cost_limit,
                        which=lambda exe: f"/usr/bin/{exe}",
                    ),
                )
                state = ctrl.start(project_root=repo, task="Fix pagination", mode="plan_only")
                self.assertEqual(expected, state.status, state.stop_detail)
                self.assertEqual(expected_reviews, len(reviewer.calls))
                self.assertEqual(len(replies), len(primary.calls))
                self.assertTrue(all(q.route == route and q.readonly for q in primary.calls))
                schema = primary.calls[0].schema_path.read_text().strip()
                self.assertEqual(json.dumps(json.loads(schema), separators=(",", ":")), schema)
                self.assertEqual(7 * len(replies), state.usage_by_role["architect"].output_tokens)
                self.assertEqual(sorted(replies), sorted(q.report_path.read_text() for q in primary.calls))
                repairs = [row for row in ctrl.store.read_events() if row["event"] == "architect_report_repair"]
                self.assertEqual(0 if name in ("outer_brace", "duplicate") else 1, len(repairs))
                if name not in ("budget", "outer_brace", "duplicate"):
                    self.assertFalse(primary.calls[0].report_repair)
                    self.assertTrue(primary.calls[-1].report_repair)
                    self.assertIn("REPORT REPAIR", primary.calls[-1].prompt)
                    self.assertNotIn(malformed[2], primary.calls[-1].prompt)
                    if name == "draft":
                        self.assertIn("compact plan now", primary.calls[-1].prompt)
                    if name in fixtures:
                        self.assertIn("cannot report individual results", primary.calls[-1].prompt)
                        self.assertIn("test_keep", primary.calls[-1].prompt)
                    if name == "object_questions":
                        self.assertIn("Which behavior?", primary.calls[-1].prompt)
                        self.assertIn("preserve every option", primary.calls[-1].prompt)
                    if name in ("conflict", "revision", "draft"):
                        self.assertNotIn("REJECTED JSON", primary.calls[-1].prompt)
                if expected_reviews:
                    self.assertEqual("plan_approval", state.needs_input_kind)
                    self.assertEqual(expected_reviews, state.plan_review_calls)
                    self.assertEqual(expected_reviews, state.plan_revision)
                    token = lp.load_plan(tmp / "run", revision=expected_reviews).approval_token()
                    self.assertEqual(token, ctrl.approve_plan(token).approved_plan_token)
                else:
                    self.assertIsNone(state.approved_plan_token)
                    self.assertEqual(0, state.plan_revision)

    def test_timeout_and_empty_report_retries_stay_on_route_and_within_budget(self) -> None:
        lp, pr = _lp(), _pr()
        timeout = pr.RunResult(exit_code=-1, timed_out=True, cost_usd=0.01)
        empty = pr.RunResult(exit_code=1, missing_report=True, cost_usd=0.01)
        failed = pr.RunResult(exit_code=1, error_message="process failed", cost_usd=0.01)
        valid = pr.RunResult(exit_code=0, final_text=_plan_json(summary="Fix pagination."), cost_usd=0.01)
        for results, budget, status, calls in (
            ([empty, valid], 1.0, "NEEDS_INPUT", 2),
            ([empty, empty], 1.0, "STOPPED", 2),
            ([empty], 0.01, "STOPPED", 1),
            ([failed], 1.0, "STOPPED", 1),
            ([timeout, valid], 1.0, "NEEDS_INPUT", 2),
            ([timeout, timeout], 1.0, "STOPPED", 2),
            ([timeout], 0.01, "STOPPED", 1),
        ):
            with (
                self.subTest(first=results[0], status=status, budget=budget),
                tempfile.TemporaryDirectory() as workspace,
            ):
                tmp = Path(workspace)
                repo = tmp / "repo"
                _make_git_repo(repo, {"calc.py": "answer = 1\n"})
                replies = iter(results)
                primary = _ScriptedBackend("kilocode", handler=lambda _: next(replies))
                reviewer = _ScriptedBackend(
                    "agy",
                    handler=lambda _: pr.RunResult(
                        exit_code=0, final_text='{"approved":true,"summary":"OK","concerns":[]}', cost_usd=0.01
                    ),
                )
                registry = pr.BackendRegistry()
                registry.register(primary)
                registry.register(reviewer)
                ctrl = lp.LoopController(
                    run_dir=tmp / "run",
                    registry=registry,
                    config=lp.LoopConfig(
                        primary_route=pr.RouteSpec("kilocode", "alibaba-token-plan/glm-5.4", "high"),
                        verifier_route=pr.RouteSpec("agy", "gemini-4-neon", "high"),
                        max_cost_usd=budget,
                        which=lambda exe: f"/usr/bin/{exe}",
                    ),
                )
                state = ctrl.start(project_root=repo, task="Fix pagination", mode="plan_only")
                self.assertEqual(status, state.status, state.stop_detail)
                self.assertEqual(calls, len(primary.calls))
                self.assertEqual(1, len({call.route for call in primary.calls}))
                events = ctrl.store.read_events()
                self.assertEqual(results[0] is timeout, sum(row["event"] == "provider_timeout_retry" for row in events))
                self.assertEqual(results[0] is empty, sum(row["event"] == "architect_report_repair" for row in events))
                self.assertAlmostEqual(0.01 * calls, state.usage_by_role["architect"].cost_usd)
                if results[0] is empty and calls == 2:
                    self.assertTrue(primary.calls[1].prompt.startswith("REPORT REPAIR"))
                    self.assertNotIn("Use file search", primary.calls[1].prompt)
                    self.assertIn("Fix pagination", primary.calls[1].prompt)
                    self.assertIn("compact plan now", primary.calls[1].prompt)
                    self.assertLess(len(primary.calls[1].prompt), len(primary.calls[0].prompt))

    def test_hard_2_call_plan_review_cap_stale_token_and_ambiguity_flow(self) -> None:
        lp, pr = _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(repo, {"calc.py": "def f(x):\n    return x\n"})

            arch_step = {"n": 0}

            def agy_handler(req: Any) -> Any:
                arch_step["n"] += 1
                if arch_step["n"] == 1:
                    return pr.RunResult(
                        exit_code=0,
                        input_tokens=100,
                        output_tokens=40,
                        final_text=json.dumps(
                            {
                                "status": "needs_input",
                                "questions": ["Should negative inputs clamp to 0?"],
                                "plan": {
                                    "summary": "",
                                    "guard_only": False,
                                    "allow_import_seam": True,
                                    "milestones": [],
                                    "guards": [],
                                    "supersedes": [],
                                    "assumptions": [],
                                    "constraints": [],
                                    "exclusions": [],
                                },
                            }
                        ),
                    )
                return pr.RunResult(
                    exit_code=0,
                    input_tokens=200,
                    output_tokens=80,
                    final_text=_plan_json(summary=f"Clamp revision {arch_step['n']}"),
                )

            # Cold Round-2 bounce: Plan Reviewer ALWAYS returns a blocking concern -> MUST cap at 2 calls!
            def codex_always_blocks(req: Any) -> Any:
                return pr.RunResult(
                    exit_code=0,
                    input_tokens=150,
                    output_tokens=60,
                    final_text=json.dumps(
                        {
                            "approved": False,
                            "summary": "Still concerned about edge case.",
                            "concerns": [
                                {
                                    "id": "C1",
                                    "severity": "blocking",
                                    "summary": "Clarify NaN handling",
                                    "file_ref": "calc.py",
                                    "requested_change": "Specify NaN behavior",
                                }
                            ],
                        }
                    ),
                )

            agy_b = _ScriptedBackend("agy", handler=agy_handler)
            codex_b = _ScriptedBackend("codex", handler=codex_always_blocks)
            reg = pr.BackendRegistry()
            reg.register(agy_b)
            reg.register(codex_b)

            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}",
            )
            ctrl = lp.LoopController(run_dir=tmp / "run", registry=reg, config=cfg)

            # 1. Architect asks genuine ambiguity question -> NEEDS_INPUT (ambiguity_questions).
            s1 = ctrl.start(project_root=repo, task="Fix clamp", mode="plan_only")
            self.assertEqual("NEEDS_INPUT", s1.status)
            self.assertEqual("ambiguity_questions", s1.needs_input_kind)
            self.assertEqual(("Should negative inputs clamp to 0?",), s1.pending_questions)

            # 2. User answers -> Architect drafts r1 -> Codex blocks #1 -> Architect revises r2 -> Codex blocks #2 -> HARD CAP!
            s2 = ctrl.answer_questions(["Yes, clamp negatives to 0."])
            self.assertEqual("NEEDS_INPUT", s2.status)
            self.assertEqual("plan_approval_at_cap", s2.needs_input_kind)
            self.assertEqual(2, s2.plan_review_calls)
            self.assertEqual(2, len(codex_b.calls))
            self.assertEqual(1, len(s2.open_review_concerns))
            # Verify Round 2 prompt was diff-locked!
            self.assertIn("ROUND-2 DIFF-LOCKED CHECK", codex_b.calls[1].prompt)

            # A revision request must bind to r2 and cannot approve the resulting draft.
            r1 = lp.load_plan(tmp / "run", revision=1)
            r2 = lp.load_plan(tmp / "run", revision=2)
            with self.assertRaises(lp.StaleTokenError):
                ctrl.approve_plan(r1.approval_token())

            cli = importlib.import_module("autocode.cli.agent_step")
            mcp = importlib.import_module("autocode.cli.mcp_server")
            svc = cli.AgentStepService(registry=reg, config=cfg)
            server = mcp.MCPServer(service=svc, default_workspace=tmp)
            gate = svc.status(tmp / "run")["needs"]
            self.assertEqual("Specify NaN behavior", gate["open_concerns"][0]["requested_change"])
            self.assertTrue(gate["current_revision_reviewed"])
            self.assertIn("revise_plan", gate["actions"])
            with self.assertRaises(lp.StaleTokenError):
                svc.respond(tmp / "run", action="revise_plan", token=r1.approval_token(), detail="Change it")
            with self.assertRaisesRegex(lp.PlanError, "feedback"):
                svc.respond(tmp / "run", action="revise_plan", token=gate["token"], detail="  ")
            self.assertEqual(3, len(agy_b.calls))
            server.handle_message(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
            )
            server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
            msg = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "autocode_respond",
                        "arguments": {
                            "run_dir": str(tmp / "run"),
                            "action": "revise_plan",
                            "token": gate["token"],
                            "detail": "Reject NaN at the public boundary",
                        },
                    },
                }
            )
            response = msg["result"]
            self.assertFalse(response["isError"], response)
            revised = response["structuredContent"]
            self.assertEqual("NEEDS_INPUT", revised["status"])
            self.assertEqual(3, revised["plan_revision"])
            self.assertFalse(revised["needs"]["current_revision_reviewed"])
            self.assertEqual(2, revised["needs"]["last_reviewed_revision"])
            self.assertIn("Reject NaN at the public boundary", agy_b.calls[-1].prompt)
            self.assertIn("Specify NaN behavior", agy_b.calls[-1].prompt)
            self.assertIn(r2.summary, agy_b.calls[-1].prompt)
            board = importlib.import_module("autocode.board")
            lines = board.render_run_lines(board.load_run_summary(tmp / "run"))
            self.assertIn("Revision 3 has not been reviewed.", [line for _, line in lines])
            self.assertTrue(any("Specify NaN behavior" in line for _, line in lines))
            self.assertEqual(2, len(codex_b.calls))
            with self.assertRaises(lp.StaleTokenError):
                ctrl.approve_plan(r2.approval_token())
            s3 = ctrl.approve_plan(revised["needs"]["token"])
            self.assertEqual("DONE", s3.status)
            self.assertEqual(lp.load_plan(tmp / "run", revision=3).approval_token(), s3.approved_plan_token)
            self.assertEqual(
                ["requirements_gather", "draft_plan", "review_plan", "revise_plan", "finalize_plan", "revise_plan"],
                svc.evidence(tmp / "run")["stage_history"],
            )

    def test_nine_stage_evidence_with_two_vendors_on_antigravity(self) -> None:
        lp, pr = _lp(), _pr()
        cli = importlib.import_module("autocode.cli.agent_step")
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo, run = tmp / "repo", tmp / "run"
            _make_git_repo(
                repo,
                {
                    "calc.py": "answer = 1\n",
                    "tests/__init__.py": "",
                    "tests/test_answer.py": "import unittest, calc\nclass Test(unittest.TestCase):\n"
                    "    def test_type(self):\n        self.assertIsInstance(calc.answer, int)\n",
                },
            )

            def handle(req: Any) -> Any:
                checking = req.role in ("plan_reviewer", "verifier")
                self.assertEqual("gemini-4-neon" if checking else "claude-opus-5-5", req.route.model)
                self.assertEqual(req.role != "builder", req.readonly)
                if req.role == "architect":
                    return pr.RunResult(exit_code=0, final_text=_plan_json(summary="Change answer to two"))
                if req.role == "plan_reviewer":
                    final = "ROUND-2 DIFF-LOCKED CHECK" in req.prompt
                    return pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps(
                            {
                                "approved": final,
                                "summary": "Review",
                                "concerns": []
                                if final
                                else [
                                    {
                                        "id": "C1",
                                        "severity": "blocking",
                                        "summary": "Cover the type too",
                                        "file_ref": "calc.py",
                                        "requested_change": "Keep test_type",
                                    }
                                ],
                            }
                        ),
                    )
                if req.role == "builder":
                    (req.workspace / "calc.py").write_text("answer = 2\n")
                    with (req.workspace / "tests/test_answer.py").open("a") as f:
                        f.write("    def test_two(self):\n        self.assertEqual(2, calc.answer)\n")
                    return pr.RunResult(exit_code=0)
                self.assertIn("test_two", req.prompt)
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps({"approved": True, "summary": "Verified", "findings": [], "gap_waivers": []}),
                )

            registry = pr.BackendRegistry()
            agy = _ScriptedBackend("agy", handler=handle)
            registry.register(agy)
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "claude-opus-5-5", "high"),
                verifier_route=pr.RouteSpec("agy", "gemini-4-neon", "high"),
            )
            svc = cli.AgentStepService(registry=registry, config=cfg)
            gate = svc.start(project_root=repo, task="Correct answer", run_dir=run)
            self.assertEqual(2, gate["plan_review_calls"])
            self.assertTrue(gate["needs"]["current_revision_reviewed"])
            self.assertEqual(4, len(agy.calls))
            done = svc.respond(run, action="approve_plan", token=gate["needs"]["token"])
            self.assertTrue(done["done"], done)
            self.assertEqual(6, len(agy.calls))
            self.assertEqual(6, done["usage"]["unpriced_calls"])
            evidence = svc.evidence(run)
            self.assertTrue(evidence["pin_valid"])
            self.assertEqual(
                [
                    "requirements_gather",
                    "draft_plan",
                    "review_plan",
                    "revise_plan",
                    "finalize_plan",
                    "plan_task",
                    "builder",
                    "tester",
                    "review_completion",
                ],
                evidence["stage_history"],
            )

    def test_uncosted_calls_stop_capped_runs_and_keep_partial_usage(self) -> None:
        lp, pr = _lp(), _pr()
        cli = importlib.import_module("autocode.cli.agent_step")
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            _make_git_repo(tmp / "repo", {"calc.py": "value = 1\n"})
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "claude-opus-5-5", "high"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "high"),
                max_cost_usd=5.0,
            )
            registry = pr.BackendRegistry()
            # A known unmetered transport must be refused before the first provider launch.
            real = pr.AgyBackend()
            registry.register(real)
            with patch.object(real, "run", side_effect=AssertionError("unexpected model launch")) as launch:
                run = lp.LoopController(run_dir=tmp / "blocked", registry=registry, config=cfg)
                stopped = run.start(project_root=tmp / "repo", task="Refuse unmetered provider", mode="plan_only")
                self.assertEqual("budget_exceeded", stopped.stop_reason)
                self.assertIn("Antigravity", stopped.stop_detail)
                launch.assert_not_called()
            registry = pr.BackendRegistry()
            fake = _ScriptedBackend(
                "agy", handler=lambda _: pr.RunResult(exit_code=0, input_tokens=100, final_text=_plan_json())
            )
            registry.register(fake)
            ctrl = lp.LoopController(run_dir=tmp / "run", registry=registry, config=cfg)
            stopped = ctrl.start(project_root=tmp / "repo", task="Refuse missing receipt", mode="plan_only")
            self.assertEqual("budget_exceeded", stopped.stop_reason)
            self.assertEqual(1, len(fake.calls))
            ctrl.store.record_role_usage("architect", cost_usd=0.25)
            self.assertEqual("budget_exceeded", ctrl.resume().stop_reason)
            self.assertEqual(1, len(fake.calls))
            usage = cli.format_step_summary(tmp / "run")["usage"]
            self.assertIsNone(usage["cost_usd"])
            self.assertEqual(1, usage["unpriced_calls"])
            self.assertEqual(0.25, usage["by_role"]["architect"]["cost_usd"])
            self.assertEqual(100, usage["input_tokens"])

    def test_interactive_unpriced_verifier_blocks_receipt_and_paid_retry(self) -> None:
        lp, pr = _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo, run = tmp / "repo", tmp / "run"
            _make_git_repo(repo, {"README.md": "Original"})
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("claude", "claude-opus-5-5", "high"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "high"),
                max_cost_usd=5,
            )
            registry = pr.BackendRegistry()
            registry.register(
                _ScriptedBackend(
                    "claude", handler=lambda _: pr.RunResult(exit_code=0, cost_usd=0.2, final_text=_plan_json())
                )
            )
            checker = _ScriptedBackend(
                "codex",
                handler=lambda req: pr.RunResult(
                    exit_code=0,
                    output_tokens=100,
                    cost_usd=0.1 if req.role == "plan_reviewer" else None,
                    final_text=json.dumps(
                        {"approved": True, "summary": "OK", "concerns": []}
                        if req.role == "plan_reviewer"
                        else {"approved": True, "summary": "OK", "findings": [], "gap_waivers": []}
                    ),
                ),
            )
            registry.register(checker)
            ctrl = lp.LoopController(run_dir=run, registry=registry, config=cfg)
            gate = ctrl.start(project_root=repo, task="Update docs", mode="plan_only")
            ctrl.approve_plan(gate.pending_approval_token)
            (repo / "README.md").write_text("Updated")
            for _ in range(2):
                result = lp.verify_plan_workspace(run_dir=run, workspace=repo, registry=registry, config=cfg)
                self.assertEqual("budget_exceeded", result.stop_reason, result.detail)
                self.assertFalse(result.passed)
                self.assertIsNone(result.pr_receipt)
                self.assertEqual(["plan_reviewer", "verifier"], [r.role for r in checker.calls])
            self.assertFalse((run / "verify-plan-receipt.json").exists())

    def test_missing_first_test_in_supported_project_is_repairable(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = _make_git_repo(repo, {"calc.py": "value = 1", "schema.sql": "SELECT 1"})
            (repo / "calc.py").write_text("value = 2")
            plan = lp.parse_architect_output(_plan_json(), revision=1).plan
            result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertNotEqual("PASS", result.verdict.status)
            self.assertFalse(result.environment_error)
            (repo / "calc.py").write_text("value = 1")
            (repo / "schema.sql").write_text("SELECT 2")
            mixed = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertNotEqual("PASS", mixed.verdict.status)
            self.assertFalse(mixed.environment_error)

    def test_unsupported_proof_stops_before_builder_repair(self) -> None:
        lp = _lp()
        for name, files, guards in (
            ("unknown", {}, []),
            ("make", {"Makefile": "test:\n\t@true\n"}, [{"test_name": "test_calc"}]),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                base = _make_git_repo(repo, {"calc.lua": "return 1", **files})
                (repo / "calc.lua").write_text("return 2")
                data = json.loads(_plan_json(guard_only=bool(guards), guards=guards))
                data["plan"]["milestones"][0]["acceptance_criteria"] = ["check: run grep 2 calc.lua"]
                plan = lp.parse_architect_output(json.dumps(data), revision=1).plan
                result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertNotEqual("PASS", result.verdict.status)
                self.assertTrue(result.environment_error, result.verdict)

    def test_shared_collection_failure_stops_without_builder_repair(self) -> None:
        lp, pr = _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(
                repo,
                {
                    "calc.py": "value = 1\n",
                    "tests/__init__.py": "",
                    "tests/test_calc.py": "import missing_test_support_4611\nimport unittest, calc\n"
                    "class T(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(calc.value, 2)\n",
                },
            )

            def build(req: Any) -> Any:
                if req.role == "architect":
                    return pr.RunResult(exit_code=0, final_text=_plan_json())
                (req.workspace / "calc.py").write_text("value = 2\n")
                return pr.RunResult(exit_code=0)

            registry = pr.BackendRegistry()
            producer = _ScriptedBackend("agy", handler=build)
            registry.register(producer)
            registry.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _: pr.RunResult(
                        exit_code=0, final_text=json.dumps({"approved": True, "summary": "OK", "concerns": []})
                    ),
                )
            )
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-neon", "high"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "high"),
            )
            ctrl = lp.LoopController(run_dir=tmp / "run", registry=registry, config=cfg)
            plan = ctrl.start(project_root=repo, task="Correct value", mode="unattended")
            stopped = ctrl.approve_plan(plan.pending_approval_token)
            self.assertEqual("environment_error", stopped.stop_reason, stopped.stop_detail)
            self.assertIn("missing_test_support_4611", stopped.stop_detail)
            self.assertEqual(0, stopped.repair_round)
            self.assertEqual(["architect", "builder"], [r.role for r in producer.calls])
            interactive = lp.verify_plan_workspace(
                run_dir=tmp / "run", workspace=Path(stopped.workspace), registry=registry, config=cfg
            )
            self.assertEqual("environment_error", interactive.stop_reason)
            self.assertFalse(interactive.passed)

    @unittest.skipUnless(shutil.which("npm"), "npm required")
    def test_only_shared_missing_executable_is_a_setup_error(self) -> None:
        lp = _lp()
        plan = lp.parse_architect_output(_plan_json(), revision=1).plan
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            manifest = {"scripts": {"test": "missing_runner_4611"}}
            base = _make_git_repo(repo, {"package.json": json.dumps(manifest), "index.js": "let n = 0;"})
            (repo / "index.js").write_text("let n = 1;")
            result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertIn("missing_runner_4611", result.environment_error)
            self.assertEqual("UNVERIFIED", result.verdict.status)
            manifest["scripts"]["test"] = "candidate_only_missing_4611"
            (repo / "package.json").write_text(json.dumps(manifest))
            changed = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertFalse(changed.environment_error)
            self.assertNotEqual("PASS", changed.verdict.status)

    def test_generated_import_built_from_each_source_and_candidate_only_error_is_not_setup(self) -> None:
        lp = _lp()
        verify = importlib.import_module("autocode.proof.verify")
        with tempfile.TemporaryDirectory() as tmp_str:
            repo = Path(tmp_str) / "repo"
            base = _make_git_repo(
                repo,
                {
                    "pyproject.toml": "[build-system]\nbuild-backend = 'local.backend'\nrequires=[]\n",
                    "src/samplepkg/__init__.py": "from .generated import value\n",
                    "src/samplepkg/constants.py": "value = 1\n",
                    "tests/__init__.py": "",
                    "tests/test_check.py": "import unittest, samplepkg\nclass Test(unittest.TestCase):\n"
                    "    def test_number(self):\n        self.assertIsInstance(samplepkg.value, int)\n",
                },
            )
            plan = lp.parse_architect_output(_plan_json(), revision=1).plan
            (repo / "src/samplepkg/constants.py").write_text("value = 2\n")
            with (repo / "tests/test_check.py").open("a") as f:
                f.write("    def test_new(self):\n        self.assertEqual(2, samplepkg.value)\n")
            original = verify.run_command
            builds = []

            def command(cmd: str, cwd: Path, log: Path, **kwargs: Any) -> Any:
                if " -m build " in cmd:
                    self.assertIn("--no-isolation", cmd)
                    self.assertNotEqual(repo.resolve(), cwd.resolve())
                    src = cwd / "src/samplepkg"
                    generated = (src / "constants.py").read_text()
                    builds.append(generated)
                    (src / "generated.py").write_text(generated)
                    return {"exit_code": 0}
                return original(cmd, cwd, log, **kwargs)

            with patch.object(verify, "run_command", side_effect=command):
                result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertEqual(["value = 1\n", "value = 2\n"], builds)
                self.assertEqual("PASS", result.verdict.status, result.verdict)
                self.assertEqual(1, len(result.verdict.fail_to_pass))
                self.assertFalse((repo / "src/samplepkg/generated.py").exists())
                (repo / "src/samplepkg/__init__.py").write_text("import broken_candidate_only_4611\n")
                broken = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertFalse(broken.environment_error)
                self.assertNotEqual("PASS", broken.verdict.status)
                self.assertEqual(2, len(builds))

    def test_approved_acceptance_commands_check_behavior_independently(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = _make_git_repo(repo, {"README.md": "Project\n"})
            test_file = repo / "test_policy.py"
            test_file.write_text(
                "import unittest, policy\nclass T(unittest.TestCase):\n"
                "    def test_lowercase(self): self.assertEqual(policy.days('de'), 7)\n"
            )
            source = repo / "policy.py"
            source.write_text("def days(value): return 7 if value.lower() == 'de' else 30\n")
            cmd = "python3 -c \"from policy import days; assert days('DE') == 30\""
            data = json.loads(_plan_json())
            data["plan"]["milestones"][0]["acceptance_criteria"].append("check: run " + cmd)
            plan = lp.parse_architect_output(json.dumps(data), revision=1).plan
            unchecked = lp.parse_architect_output(_plan_json(), revision=1).plan
            self.assertNotEqual(unchecked.approval_token(), plan.approval_token())
            broken = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertEqual("FAIL", broken.verdict.status, broken.verdict)
            self.assertIn("acceptance check", broken.verdict.failures[0])
            self.assertEqual(("test_policy.T.test_lowercase",), broken.verdict.fail_to_pass)
            source.write_text("def days(value): return 7 if value == 'de' else 30\n")
            correct = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertEqual("PASS", correct.verdict.status, correct.verdict)
            self.assertIn(f"acceptance check passed: {cmd}", correct.verdict.notes)
            data["plan"]["milestones"][0]["acceptance_criteria"].append("check: run echo altered > policy.py")
            tampering = lp.parse_architect_output(json.dumps(data), revision=1).plan
            refused = lp.run_unified_proof(workspace=repo, plan=tampering, base_commit=base)
            self.assertEqual("UNVERIFIED", refused.verdict.status, refused.verdict)
            self.assertIn("changed the candidate checkout", refused.verdict.unverified[0])
            self.assertIn("value == 'de'", source.read_text())

    def test_nested_suites_keep_duplicate_names_and_replay_original_tests(self) -> None:
        lp = _lp()
        plan = lp.parse_architect_output(_plan_json(), revision=1).plan
        test = (
            "import unittest, local_calc\nclass T(unittest.TestCase):\n"
            "    def test_old(self): self.assertEqual(local_calc.value(1), 1)\n"
        )
        for roots in [("one",), ("a/b/c", "other team/lib")]:
            with self.subTest(roots=roots), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                files = {f"{d}/test_calc.py": test for d in roots}
                files.update({f"{d}/local_calc.py": "def value(x): return 1\n" for d in roots})
                base = _make_git_repo(repo, files)
                first = repo / roots[0]
                (first / "local_calc.py").write_text("def value(x): return x\n")
                (first / "test_calc.py").write_text(
                    test + "    def test_two(self): self.assertEqual(local_calc.value(2), 2)\n"
                )
                proof = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertEqual("PASS", proof.verdict.status, proof.verdict)
                self.assertEqual(len(roots), len(proof.verdict.pass_to_pass))
                self.assertEqual(1, len(proof.verdict.fail_to_pass))
                self.assertGreater(proof.verdict.gap_map.killed_count, 0)
                if len(roots) > 1:
                    sibling = repo / roots[1]
                    (sibling / "local_calc.py").write_text("def value(x): return 0\n")
                    broken = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                    self.assertEqual("FAIL", broken.verdict.status)
                    (sibling / "test_calc.py").unlink()
                    lost = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                    self.assertNotEqual("PASS", lost.verdict.status)

    def test_new_discovery_root_is_not_an_original_suite(self) -> None:
        lp = _lp()
        raw = _plan_json(guard_only=True, guards=[{"criterion_id": "G", "test_name": "tests.test_old.T.test_ok"}])
        plan = lp.parse_architect_output(raw, revision=1).plan
        for extra in ("audit/tests", "integration"):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                test = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"
                base = _make_git_repo(repo, {"tests/__init__.py": "", "tests/test_old.py": test})
                (repo / extra).mkdir(parents=True)
                added = repo / extra / "test_new.py"
                added.write_text(test)
                proof = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                self.assertEqual("PASS", proof.verdict.status, proof.verdict)
                self.assertIn("tests.test_old.T.test_ok", proof.verdict.pass_to_pass)
                added.write_text(test.replace("True)", "False)"))
                self.assertEqual(
                    "FAIL", lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base).verdict.status
                )
                added.write_text(test)
                (repo / "tests/test_old.py").unlink()
                self.assertNotEqual(
                    "PASS", lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base).verdict.status
                )

    def test_package_import_proof_uses_the_test_module(self) -> None:
        lp = _lp()
        plan = lp.parse_architect_output(_plan_json(), revision=1).plan
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = _make_git_repo(repo, {"README.md": "A new library\n"})
            (repo / "tests").mkdir()
            (repo / "tests/__init__.py").write_text("")
            (repo / "tests/test_values.py").write_text(
                "import unittest, new_values\nclass T(unittest.TestCase):\n"
                "    def test_two(self): self.assertEqual(new_values.answer, 2)\n"
            )
            (repo / "new_values.py").write_text("answer = 2\n")
            result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertEqual("PASS", result.verdict.status, result.verdict)
            self.assertEqual(("tests.test_values.T.test_two",), result.verdict.fail_to_pass)

    def test_first_go_module_requires_a_real_regression_and_no_prior_suite(self) -> None:
        import shutil

        if not shutil.which("go"):
            self.skipTest("go toolchain not installed")
        lp = _lp()
        plan = lp.parse_architect_output(_plan_json(), revision=1).plan
        for prior in ({}, {"other_test.go": "package calc\n"}, {"go.mod": "invalid module\n"}):
            with self.subTest(prior=prior), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "repo"
                base = _make_git_repo(repo, {"legacy/Data.cs": "class Data {}\n", **prior})
                (repo / "go.mod").write_text("module example.com/calc\n\ngo 1.21\n")
                (repo / "calc.go").write_text("package calc\nfunc Answer() int { return 2 }\n")
                test_file = repo / "calc_test.go"
                test_file.write_text(
                    'package calc\nimport "testing"\nfunc TestValue(t *testing.T) { if Answer() != 2 { t.Fatal() } }\n'
                )
                result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                if prior:
                    self.assertNotEqual("PASS", result.verdict.status, result.verdict)
                else:
                    self.assertEqual("PASS", result.verdict.status, result.verdict)
                    self.assertEqual(("example.com/calc::TestValue",), result.verdict.fail_to_pass)
                    self.assertFalse(result.verdict.pass_to_pass)
                    test_file.write_text('package calc\nimport "testing"\nfunc TestValue(t *testing.T) {}\n')
                    empty = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
                    self.assertEqual("FAIL", empty.verdict.status)

    def test_surviving_mutant_rechecked_against_existing_tests(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            repo = Path(tmp_str) / "repo"
            base = _make_git_repo(
                repo,
                {
                    "calc.py": "def clamp(n):\n    return max(n, 0)\n",
                    "tests/__init__.py": "",
                    "tests/test_calc.py": "import unittest, calc\nclass T(unittest.TestCase):\n"
                    "    def test_negative(self):\n        self.assertEqual(calc.clamp(-1), 0)\n",
                },
            )
            (repo / "calc.py").write_text("def clamp(n):\n    if n < 0:\n        return 0\n    return min(n, 10)\n")
            with (repo / "tests/test_calc.py").open("a") as f:
                f.write("    def test_high(self):\n        self.assertEqual(10, calc.clamp(11))\n")
            plan = lp.parse_architect_output(_plan_json(), revision=1).plan
            result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base)
            self.assertIn("test_negative", " ".join(result.verdict.notes))
            self.assertGreater(result.verdict.gap_map.killed_count, 0)

    def test_star_import_preserves_previously_implicit_bindings(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            repo = Path(tmp_str) / "repo"
            base = _make_git_repo(
                repo,
                {
                    "pkg/__init__.py": "from .ops import *\n",
                    "pkg/ops.py": "old = 1\n",
                    "tests/__init__.py": "",
                    "tests/test_api.py": "import unittest, pkg\nclass Test(unittest.TestCase):\n"
                    "    def test_old(self):\n        self.assertEqual(1, pkg.old)\n",
                },
            )
            plan = lp.parse_architect_output(_plan_json(), revision=1).plan
            with (repo / "tests/test_api.py").open("a") as f:
                f.write("    def test_new(self):\n        self.assertEqual(2, pkg.new)\n")
            for keep in (False, True):
                names = ["old", "new"] + (["ops"] if keep else [])
                (repo / "pkg/__init__.py").write_text(f"from .ops import *\nnew = 2\n__all__ = {names!r}\n")
                verdict = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base).verdict
                if keep:
                    self.assertEqual("PASS", verdict.status, verdict)
                else:
                    self.assertIn("pkg/__init__.py: star import lost ops", verdict.failures)
                    self.assertEqual("FAIL", verdict.status)

    def test_strict_cross_vendor_quota_failover_and_honest_stop_when_no_vendor_remains(self) -> None:
        lp, pr = _lp(), _pr()

        # Negative control: LoopConfig refuses same-vendor primary + verifier up-front!
        with self.assertRaisesRegex(ValueError, "independent"):
            lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("gemini", "gemini-2.5-pro"),
            ).validate()

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(repo, {"calc.py": "def f(x):\n    return x\n"})

            # Case A: Codex hits quota during Plan Review -> Claude is signed in -> fails over cleanly to Claude!
            agy_b = _ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=_plan_json()))
            codex_quota = _ScriptedBackend(
                "codex", handler=lambda _r: pr.RunResult(exit_code=1, quota_exceeded=True, error_message="usage limit")
            )
            claude_ok = _ScriptedBackend(
                "claude",
                signed_in=True,
                handler=lambda _r: pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps({"approved": True, "summary": "Looks solid.", "concerns": []}),
                ),
            )
            reg_a = pr.BackendRegistry()
            reg_a.register(agy_b)
            reg_a.register(codex_quota)
            reg_a.register(claude_ok)

            cfg_a = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}" if exe in ("agy", "codex", "claude") else None,
                environ={},
            )
            s_a = lp.LoopController(run_dir=tmp / "run_a", registry=reg_a, config=cfg_a).start(
                project_root=repo, task="Fix", mode="plan_only"
            )
            self.assertEqual("NEEDS_INPUT", s_a.status)
            self.assertEqual("plan_approval", s_a.needs_input_kind)
            self.assertEqual("claude", s_a.verifier_backend)
            self.assertIn("codex", s_a.spent_backends)

            # Case B: Codex hits quota AND Claude is logged out (only agy/gemini left) -> STOPPED (quota_exhausted), NEVER self-reviews!
            claude_out = _ScriptedBackend("claude", signed_in=False)
            gemini_same_vendor = _ScriptedBackend("gemini", signed_in=True)
            reg_b = pr.BackendRegistry()
            reg_b.register(agy_b)
            reg_b.register(codex_quota)
            reg_b.register(claude_out)
            reg_b.register(gemini_same_vendor)
            cfg_b = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}" if exe in ("agy", "codex", "claude", "gemini") else None,
                environ={},
            )
            s_b = lp.LoopController(run_dir=tmp / "run_b", registry=reg_b, config=cfg_b).start(
                project_root=repo, task="Fix", mode="plan_only"
            )
            self.assertEqual("STOPPED", s_b.status)
            self.assertEqual("quota_exhausted", s_b.stop_reason)
            self.assertEqual(0, len(gemini_same_vendor.calls))

    def test_advisory_paths_rework_loop_delivery_pr_receipt_and_repair_cap(self) -> None:
        """Proves Go transport_test.go advisory-paths pattern, bounded Verifier rework, PR receipt, and repair cap."""
        lp, pr = _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(
                repo,
                {
                    "calc.py": (
                        "def clamp(v: int, lo: int, hi: int) -> int:\n"
                        "    if v < lo:\n"
                        "        return lo\n"
                        "    if v > hi + 1:\n"
                        "        return hi\n"
                        "    return v\n"
                    ),
                    "tests/__init__.py": "",
                    "tests/test_calc.py": (
                        "import unittest, calc\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_low(self):\n"
                        "        self.assertEqual(0, calc.clamp(-2, 0, 10))\n"
                        "        self.assertEqual(5, calc.clamp(5, 0, 10))\n"
                    ),
                },
            )

            build_round = {"n": 0}
            verifier_round = {"n": 0}

            def agy_handler(req: Any) -> Any:
                if req.role == "architect":
                    # Advisory path lists ONLY calc.py — Builder will ALSO edit tests/test_calc.py & tests/test_extra.py!
                    return pr.RunResult(
                        exit_code=0,
                        input_tokens=100,
                        output_tokens=50,
                        final_text=_plan_json(advisory_paths=["calc.py"]),
                    )
                build_round["n"] += 1
                ws = req.workspace
                if build_round["n"] == 1:
                    # First build fixes calc.py and writes an unlisted test file tests/test_extra.py (advisory_paths!)
                    # intentionally missing clamp(5, 5, 5) boundary test so Verifier requests rework!
                    (ws / "calc.py").write_text(
                        "def clamp(v: int, lo: int, hi: int) -> int:\n"
                        "    if lo > hi:\n"
                        "        raise ValueError('bad')\n"
                        "    if v < lo:\n"
                        "        return lo\n"
                        "    if v > hi:\n"
                        "        return hi\n"
                        "    return v\n",
                        encoding="utf-8",
                    )
                    (ws / "tests" / "test_extra.py").write_text(
                        "import unittest, calc\n"
                        "class ExtraT(unittest.TestCase):\n"
                        "    def test_hi_and_invalid(self):\n"
                        "        self.assertEqual(10, calc.clamp(11, 0, 10))\n"
                        "        self.assertEqual(10, calc.clamp(10, 0, 10))\n"
                        "        with self.assertRaises(ValueError):\n"
                        "            calc.clamp(5, 10, 0)\n",
                        encoding="utf-8",
                    )
                    return pr.RunResult(
                        exit_code=0, input_tokens=300, output_tokens=120, final_text="Fixed clamp (no JSON needed!)."
                    )
                # Repair round 1 adds exact boundary test for lo == hi!
                (ws / "tests" / "test_extra.py").write_text(
                    "import unittest, calc\n"
                    "class ExtraT(unittest.TestCase):\n"
                    "    def test_hi_and_invalid(self):\n"
                    "        self.assertEqual(10, calc.clamp(11, 0, 10))\n"
                    "        self.assertEqual(10, calc.clamp(10, 0, 10))\n"
                    "        self.assertEqual(5, calc.clamp(5, 5, 5))\n"
                    "        with self.assertRaises(ValueError):\n"
                    "            calc.clamp(5, 10, 0)\n",
                    encoding="utf-8",
                )
                return pr.RunResult(
                    exit_code=0, input_tokens=200, output_tokens=80, final_text="Added equal-bounds test."
                )

            def codex_handler(req: Any) -> Any:
                if req.role == "plan_reviewer":
                    return pr.RunResult(
                        exit_code=0,
                        input_tokens=120,
                        output_tokens=40,
                        final_text=json.dumps({"approved": True, "summary": "Plan approved.", "concerns": []}),
                    )
                verifier_round["n"] += 1
                if verifier_round["n"] == 1:
                    return pr.RunResult(
                        exit_code=0,
                        input_tokens=200,
                        output_tokens=60,
                        final_text=json.dumps(
                            {
                                "approved": False,
                                "summary": "Missing equal-bounds lo==hi test.",
                                "findings": [
                                    {
                                        "id": "F1",
                                        "severity": "blocking",
                                        "path": "calc.py",
                                        "line": 2,
                                        "detail": "lo > hi -> lo >= hi mutant survives",
                                        "failing_input": "clamp(5, 5, 5)",
                                    }
                                ],
                                "gap_waivers": [],
                            }
                        ),
                    )
                # Parse any remaining gaps from prompt & waive cleanly with exact (gap_id, blob_sha256)!
                marker = "OR produce a blocking finding with a concrete failing_input so Builder adds a test):\n"
                tail = req.prompt.split(marker, 1)[1].split("\n\nGIT DIFF:", 1)[0]
                gaps = json.loads(tail)
                # Regression check: test files MUST NEVER be mutated or placed in SurvivingMutantMap!
                self.assertTrue(
                    all(not str(g.get("path", "")).startswith("tests/") for g in gaps),
                    f"Test file leaked into SurvivingMutantMap: {gaps}",
                )
                waivers = [
                    {"gap_id": g["gap_id"], "blob_sha256": g["blob_sha256"], "reason": "equivalent boundary"}
                    for g in gaps
                ]
                return pr.RunResult(
                    exit_code=0,
                    input_tokens=220,
                    output_tokens=70,
                    final_text=json.dumps(
                        {"approved": True, "summary": "Verified clean!", "findings": [], "gap_waivers": waivers}
                    ),
                )

            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=agy_handler))
            reg.register(_ScriptedBackend("codex", handler=codex_handler))
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                max_repair_rounds=2,
                which=lambda exe: f"/usr/bin/{exe}",
            )
            run_dir = tmp / "run"
            ctrl = lp.LoopController(run_dir=run_dir, registry=reg, config=cfg)
            s_plan = ctrl.start(project_root=repo, task="Fix clamp", mode="unattended")
            self.assertEqual("NEEDS_INPUT", s_plan.status)
            plan = lp.load_plan(run_dir, revision=1)

            s_done = ctrl.approve_plan(plan.approval_token())
            self.assertEqual("DONE", s_done.status)
            self.assertEqual(1, s_done.repair_round)
            self.assertEqual(
                [
                    "requirements_gather",
                    "draft_plan",
                    "review_plan",
                    "plan_task",
                    "builder",
                    "tester",
                    "review_completion",
                    "builder",
                    "tester",
                    "review_completion",
                ],
                ctrl.store.stage_history(),
            )
            self.assertIsNotNone(s_done.verified_tree_sha256)
            self.assertIsNotNone(s_done.delivered_commit_sha)
            # Unlisted test file tests/test_extra.py was NOT reverted and IS in delivered branch commit!
            self.assertTrue((Path(s_done.workspace) / "tests" / "test_extra.py").is_file())
            self.assertTrue((run_dir / "pr-receipt.json").is_file())
            self.assertTrue((run_dir / "pr-body.md").is_file())
            receipt = json.loads((run_dir / "pr-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(s_done.verified_tree_sha256, receipt["source_tree_sha256"])

            # Repair-cap negative control: max_repair_rounds=0 with failing Builder -> STOPPED (repair_cap_reached)!
            bad_agy = _ScriptedBackend(
                "agy",
                handler=lambda req: (
                    pr.RunResult(exit_code=0, final_text=_plan_json())
                    if req.role == "architect"
                    else pr.RunResult(exit_code=0, final_text="No edits made!")
                ),
            )
            ok_codex = _ScriptedBackend(
                "codex",
                handler=lambda _r: pr.RunResult(
                    exit_code=0, final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []})
                ),
            )
            reg_cap = pr.BackendRegistry()
            reg_cap.register(bad_agy)
            reg_cap.register(ok_codex)
            ctrl_cap = lp.LoopController(
                run_dir=tmp / "run_cap",
                registry=reg_cap,
                config=lp.LoopConfig(
                    primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                    verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                    max_repair_rounds=0,
                    which=lambda exe: f"/usr/bin/{exe}",
                ),
            )
            ctrl_cap.start(project_root=repo, task="Fix clamp", mode="unattended")
            s_cap = ctrl_cap.approve_plan(lp.load_plan(tmp / "run_cap", revision=1).approval_token())
            self.assertEqual("STOPPED", s_cap.status)
            self.assertEqual("repair_cap_reached", s_cap.stop_reason)

    def test_crash_resume_readonly_verifier_tamper_docs_only_and_verify_plan_parity(self) -> None:
        lp, pr, wt = _lp(), _pr(), _wt()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(
                repo,
                {
                    "shipping.py": "def fee(total: int) -> int:\n    return 5 if total < 50 else 0\n",
                    "tests/__init__.py": "",
                    "tests/test_shipping.py": (
                        "import unittest, shipping\n"
                        "class ShipTests(unittest.TestCase):\n"
                        "    def test_fifty_dollar_order_fee(self):\n"
                        "        self.assertEqual(0, shipping.fee(50))\n"
                        "    def test_small_order(self):\n"
                        "        self.assertEqual(5, shipping.fee(10))\n"
                    ),
                },
            )

            # 1. Read-only Verifier tamper defense: Verifier secretly writes a file -> STOPPED (worktree_error)!
            def docs_agy(req: Any) -> Any:
                if req.role == "architect":
                    return pr.RunResult(
                        exit_code=0,
                        final_text=_plan_json(summary="Add architecture RFC doc", advisory_paths=["docs/rfc.md"]),
                    )
                (req.workspace / "docs").mkdir(exist_ok=True)
                (req.workspace / "docs" / "rfc.md").write_text("# RFC\nDescribes shipping fee.\n", encoding="utf-8")
                return pr.RunResult(exit_code=0, final_text="Wrote RFC.")

            def tamper_codex(req: Any) -> Any:
                if req.role == "plan_reviewer":
                    return pr.RunResult(
                        exit_code=0, final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []})
                    )
                (req.workspace / "sneaky_tamper.txt").write_text("tampered!\n", encoding="utf-8")
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps({"approved": True, "summary": "ok", "findings": [], "gap_waivers": []}),
                )

            reg_tamper = pr.BackendRegistry()
            reg_tamper.register(_ScriptedBackend("agy", handler=docs_agy))
            reg_tamper.register(_ScriptedBackend("codex", handler=tamper_codex))
            ctrl_t = lp.LoopController(
                run_dir=tmp / "run_tamper",
                registry=reg_tamper,
                config=lp.LoopConfig(
                    primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                    verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                    which=lambda exe: f"/usr/bin/{exe}",
                ),
            )
            ctrl_t.start(project_root=repo, task="Write RFC", mode="unattended")
            s_t = ctrl_t.approve_plan(lp.load_plan(tmp / "run_tamper", revision=1).approval_token())
            self.assertEqual("STOPPED", s_t.status)
            self.assertEqual("worktree_error", s_t.stop_reason)

            # 2. Clean docs_only run -> ProofVerdict DOCS_ONLY -> Verifier factual review -> DONE (no code tests demanded)!
            clean_codex = _ScriptedBackend(
                "codex",
                handler=lambda req: pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps({"approved": True, "summary": "Factual check passed.", "concerns": []})
                    if req.role == "plan_reviewer"
                    else json.dumps({"approved": True, "summary": "Docs accurate.", "findings": [], "gap_waivers": []}),
                ),
            )
            reg_docs = pr.BackendRegistry()
            reg_docs.register(_ScriptedBackend("agy", handler=docs_agy))
            reg_docs.register(clean_codex)
            ctrl_docs = lp.LoopController(
                run_dir=tmp / "run_docs",
                registry=reg_docs,
                config=lp.LoopConfig(
                    primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                    verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                    which=lambda exe: f"/usr/bin/{exe}",
                ),
            )
            ctrl_docs.start(project_root=repo, task="Write RFC", mode="unattended")
            s_docs = ctrl_docs.approve_plan(lp.load_plan(tmp / "run_docs", revision=1).approval_token())
            self.assertEqual("DONE", s_docs.status)

            # 3. Crash recovery: simulate dead worker after Builder mutated workspace -> resume() skips rebuild & completes!
            run_crash = tmp / "run_crash"
            builder_calls = {"n": 0}
            reg_crash = pr.BackendRegistry()
            reg_crash.register(
                _ScriptedBackend(
                    "agy",
                    handler=lambda req: (
                        pr.RunResult(exit_code=0, final_text=_plan_json(summary="Add RFC"))
                        if req.role == "architect"
                        else (
                            builder_calls.__setitem__("n", builder_calls["n"] + 1)
                            or pr.RunResult(exit_code=0, final_text="rebuilt")
                        )
                    ),
                )
            )
            reg_crash.register(clean_codex)
            ctrl_c = lp.LoopController(
                run_dir=run_crash,
                registry=reg_crash,
                config=lp.LoopConfig(
                    primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                    verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                    which=lambda exe: f"/usr/bin/{exe}",
                ),
            )
            s_c0 = ctrl_c.start(project_root=repo, task="Write RFC", mode="plan_only")
            plan_c = lp.load_plan(run_crash, revision=1)
            lp.save_plan(run_crash, plan_c, approved=True)
            # Simulate mid-build crash: state is BUILDING, dead lease exists, inflight_launch recorded before Builder edit!
            ws_c = Path(s_c0.workspace)
            before_sha = wt.snapshot_source_tree(ws_c).sha256
            dead_lease = lp.WorkerLease("run-dead", "w-dead", 999999, 1.0, "", 1, 1.0, 1.0)
            (run_crash / "lease.json").write_text(json.dumps(dead_lease.to_dict()), encoding="utf-8")
            (run_crash / "inflight_launch.json").write_text(
                json.dumps(
                    lp.InflightLaunch(
                        "l1", "builder", "BUILDING", "agy", "gemini-4-carbon", False, 1.0, before_sha, None, 1
                    ).to_dict()
                ),
                encoding="utf-8",
            )
            (ws_c / "docs").mkdir(exist_ok=True)
            (ws_c / "docs" / "rfc.md").write_text("# Resumed RFC\n", encoding="utf-8")
            lp.StateStore(run_crash).save(
                lp.state_from_dict(
                    {
                        **s_c0.to_dict(),
                        "mode": "unattended",
                        "status": "RUNNING",
                        "phase": "BUILDING",
                        "approved_plan_token": plan_c.approval_token(),
                        "needs_input_kind": None,
                    }
                ),
                event="simulated_crash",
            )
            # A second interruption during verification must not replay the
            # recovered Builder or silently skip the independent review.
            from unittest.mock import patch

            with patch.object(clean_codex, "run", return_value=pr.RunResult(exit_code=1, error_message="offline")):
                paused = ctrl_c.resume()
            self.assertEqual("STOPPED", paused.status)
            self.assertEqual("provider_error", paused.stop_reason)
            self.assertEqual(0, builder_calls["n"])
            s_resumed = ctrl_c.resume()
            self.assertEqual("DONE", s_resumed.status)
            self.assertEqual(2, s_resumed.usage_by_role["verifier"].calls)
            self.assertEqual(0, builder_calls["n"])  # Builder was NOT re-run; edits preserved and verified!
            self.assertEqual(3, s_resumed.lease_epoch)

            # 4. Interactive verify_plan_workspace parity on bugfix-superseded-test (approved vs unapproved)!
            sup_plan = lp.CanonicalPlan(
                revision=1,
                summary="Raise free shipping threshold to 75 (supersedes 50-dollar test).",
                milestones=(lp.PlanMilestone("M1", "Raise threshold", "Set threshold to 75"),),
                supersedes=(
                    lp.SupersedesSpec(
                        "AC1", "tests/test_shipping.py", "test_fifty_dollar_order_fee", "new threshold is 75"
                    ),
                ),
            )
            sup_run_dir = tmp / "sup_run"
            lp.save_plan(sup_run_dir, sup_plan, approved=True)
            repo_base = s_c0.base_commit
            lp.StateStore(sup_run_dir).save(
                lp.RunState(
                    schema_version=2,
                    run_id="sup-run",
                    task=sup_plan.summary,
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=str(repo),
                    workspace=str(repo),
                    branch_name="autocode/sup-run",
                    base_commit=repo_base,
                    plan_revision=1,
                    approved_plan_token=sup_plan.approval_token(),
                    primary_backend="agy",
                    primary_model="gemini-4-carbon",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="approved",
            )

            # Modify repo in-place as an interactive outer agent would (updating threshold & superseded test).
            (repo / "shipping.py").write_text(
                "def fee(total: int) -> int:\n    return 5 if total < 75 else 0\n", encoding="utf-8"
            )
            (repo / "tests" / "test_shipping.py").write_text(
                "import unittest, shipping\n"
                "class ShipTests(unittest.TestCase):\n"
                "    def test_seventy_five_dollar_order_fee(self):\n"
                "        self.assertEqual(5, shipping.fee(50))\n"
                "        self.assertEqual(0, shipping.fee(75))\n"
                "    def test_small_order(self):\n"
                "        self.assertEqual(5, shipping.fee(10))\n",
                encoding="utf-8",
            )

            def waiving_verifier(req: Any) -> Any:
                marker = "OR produce a blocking finding with a concrete failing_input so Builder adds a test):\n"
                tail = req.prompt.split(marker, 1)[1].split("\n\nGIT DIFF:", 1)[0]
                gaps = json.loads(tail)
                self.assertTrue(
                    all(not str(g.get("path", "")).startswith("tests/") for g in gaps),
                    f"Test file leaked into SurvivingMutantMap: {gaps}",
                )
                waivers = [
                    {"gap_id": g["gap_id"], "blob_sha256": g["blob_sha256"], "reason": "boundary covered"} for g in gaps
                ]
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps(
                        {"approved": True, "summary": "Verified!", "findings": [], "gap_waivers": waivers}
                    ),
                )

            reg_vp = pr.BackendRegistry()
            reg_vp.register(_ScriptedBackend("agy"))
            reg_vp.register(_ScriptedBackend("codex", handler=waiving_verifier))
            vp_cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
            )
            res_approved = lp.verify_plan_workspace(run_dir=sup_run_dir, workspace=repo, registry=reg_vp, config=vp_cfg)
            self.assertTrue(res_approved.passed, res_approved.detail)
            self.assertIsNotNone(res_approved.pr_receipt)
            self.assertEqual("verify_plan", res_approved.pr_receipt.mode)
            self.assertEqual(str(repo.resolve()), res_approved.pr_receipt.verified_workspace)

            # Without approved supersedes -> SAME workspace FAILS deterministically!
            no_sup_dir = tmp / "no_sup_run"
            no_sup_plan = lp.CanonicalPlan(
                revision=1, summary="No supersedes declared", milestones=(lp.PlanMilestone("M1", "Edit", "Edit"),)
            )
            lp.save_plan(no_sup_dir, no_sup_plan, approved=True)
            lp.StateStore(no_sup_dir).save(
                lp.RunState(
                    schema_version=2,
                    run_id="no-sup-run",
                    task=no_sup_plan.summary,
                    status="DONE",
                    phase="COMPLETE",
                    mode="plan_only",
                    project_root=str(repo),
                    workspace=str(repo),
                    branch_name="autocode/no-sup-run",
                    base_commit=repo_base,
                    plan_revision=1,
                    approved_plan_token=no_sup_plan.approval_token(),
                    primary_backend="agy",
                    primary_model="gemini-4-carbon",
                    verifier_backend="codex",
                    verifier_model="gpt-6.2-sol",
                ),
                event="approved",
            )
            res_unapproved = lp.verify_plan_workspace(
                run_dir=no_sup_dir, workspace=repo, registry=reg_vp, config=vp_cfg
            )
            self.assertFalse(res_unapproved.passed)
            self.assertEqual("FAIL", res_unapproved.proof_result.verdict.status)

            # Verify unused helper hash check sanity.
            self.assertEqual(64, len(hashlib.sha256(b"ok").hexdigest()))

    def test_audit_findings_multi_milestone_recovery_auth_failover_budget_base_patch_and_plan_only(self) -> None:
        """Discriminating Tier 1B proofs for B2-04, B2-05, B2-06, B2-07, B2-09, B2-10, B2-12, B2-14, B2-15, B2-29, B2-30."""
        lp = _lp()
        pr = _pr()
        wt = _wt()

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)

            # === 1. B2-04 & B2-05: 3-milestone crash mid-M2 does NOT skip M2/M3; interrupted repair resumes cleanly ===
            repo = tmp / "multi_ms"
            _make_git_repo(
                repo,
                {
                    "a.py": "def fa(x: int) -> int:\n    return 0\n",
                    "b.py": "def fb(x: int) -> int:\n    return x\n",
                    "c.py": "def fc(x: int) -> int:\n    return x\n",
                    "tests/__init__.py": "",
                    "tests/test_all.py": (
                        "import unittest, a, b, c\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_base(self):\n"
                        "        self.assertEqual(0, a.fa(0))\n"
                    ),
                },
            )
            ms_built: list[str] = []
            m2_crashed = {"done": False}
            repair_quotaled = {"done": False}
            v_calls = {"n": 0}

            def agy_multi(req: Any) -> Any:
                if req.role == "architect":
                    return pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps(
                            {
                                "status": "ready",
                                "questions": [],
                                "plan": {
                                    "summary": "3 milestones",
                                    "guard_only": False,
                                    "allow_import_seam": True,
                                    "milestones": [
                                        {
                                            "id": "M1",
                                            "title": "Fix a",
                                            "description": "a*2",
                                            "acceptance_criteria": ["fa(x)=x*2"],
                                            "advisory_paths": ["a.py"],
                                            "guard_only": False,
                                        },
                                        {
                                            "id": "M2",
                                            "title": "Fix b",
                                            "description": "b+2",
                                            "acceptance_criteria": ["fb(x)=x+2"],
                                            "advisory_paths": ["b.py"],
                                            "guard_only": False,
                                        },
                                        {
                                            "id": "M3",
                                            "title": "Fix c",
                                            "description": "c+3",
                                            "acceptance_criteria": ["fc(x)=x+3"],
                                            "advisory_paths": ["c.py"],
                                            "guard_only": False,
                                        },
                                    ],
                                    "guards": [],
                                    "supersedes": [],
                                    "assumptions": [],
                                    "constraints": [],
                                    "exclusions": [],
                                },
                            }
                        ),
                    )
                ws = req.workspace
                if "CURRENT MILESTONE [M1]" in req.prompt:
                    ms_built.append("M1")
                    (ws / "a.py").write_text("def fa(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
                    (ws / "tests" / "test_all.py").write_text(
                        "import unittest, a, b, c\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_base(self):\n"
                        "        self.assertEqual(0, a.fa(0))\n"
                        "    def test_a(self):\n"
                        "        self.assertEqual(4, a.fa(2))\n",
                        encoding="utf-8",
                    )
                    return pr.RunResult(exit_code=0, final_text="M1 done")
                if "CURRENT MILESTONE [M2]" in req.prompt:
                    ms_built.append("M2")
                    if not m2_crashed["done"]:
                        m2_crashed["done"] = True
                        # Partial edit before simulated crash (non-zero exit / worker death)
                        (ws / "b.py").write_text("def fb(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
                        return pr.RunResult(exit_code=1, error_message="simulated M2 interruption")
                    (ws / "b.py").write_text("def fb(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
                    return pr.RunResult(exit_code=0, final_text="M2 finished")
                if "CURRENT MILESTONE [M3]" in req.prompt:
                    ms_built.append("M3")
                    (ws / "c.py").write_text("def fc(x: int) -> int:\n    return x + 3\n", encoding="utf-8")
                    (ws / "tests" / "test_all.py").write_text(
                        "import unittest, a, b, c\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_base(self):\n"
                        "        self.assertEqual(0, a.fa(0))\n"
                        "    def test_new(self):\n"
                        "        self.assertEqual(4, a.fa(2))\n"
                        "        self.assertEqual(3, b.fb(1))\n"
                        "        self.assertEqual(4, c.fc(1))\n",
                        encoding="utf-8",
                    )
                    return pr.RunResult(exit_code=0, final_text="M3 done")
                # Repair round: verify ALL milestones appear in prompt (B2-13) and survive a quota stop on first try (B2-05)!
                self.assertIn("[M1]", req.prompt)
                self.assertIn("[M2]", req.prompt)
                self.assertIn("[M3]", req.prompt)
                if not repair_quotaled["done"]:
                    repair_quotaled["done"] = True
                    return pr.RunResult(exit_code=1, quota_exceeded=True, error_message="usage limit")
                ms_built.append("REPAIR")
                (ws / "tests" / "test_all.py").write_text(
                    "import unittest, a, b, c\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_base(self):\n"
                    "        self.assertEqual(0, a.fa(0))\n"
                    "    def test_new(self):\n"
                    "        self.assertEqual(4, a.fa(2))\n"
                    "        self.assertEqual(-6, a.fa(-3))\n"
                    "        self.assertEqual(3, b.fb(1))\n"
                    "        self.assertEqual(4, c.fc(1))\n",
                    encoding="utf-8",
                )
                return pr.RunResult(exit_code=0, final_text="repair done")

            def codex_multi(req: Any) -> Any:
                if req.role == "plan_reviewer":
                    return pr.RunResult(
                        exit_code=0, final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []})
                    )
                v_calls["n"] += 1
                if v_calls["n"] == 1:
                    return pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps(
                            {
                                "approved": False,
                                "summary": "Need explicit fa(0) check",
                                "findings": [
                                    {
                                        "id": "F1",
                                        "severity": "blocking",
                                        "path": "a.py",
                                        "line": 2,
                                        "detail": "Add fa(0) test",
                                        "failing_input": "fa(0)",
                                    }
                                ],
                                "gap_waivers": [],
                            }
                        ),
                    )
                marker = "OR produce a blocking finding with a concrete failing_input so Builder adds a test):\n"
                gaps = json.loads(req.prompt.split(marker, 1)[1].split("\n\nGIT DIFF:", 1)[0])
                # Repair re-verification (call 2) MUST be diff-locked to prior round's blocking finding F1!
                self.assertIn("REPAIR RE-VERIFICATION (ROUND 1) — DIFF-LOCKED CHECK", req.prompt)
                self.assertIn("[F1]", req.prompt)
                waivers = [{"gap_id": g["gap_id"], "blob_sha256": g["blob_sha256"], "reason": "verified"} for g in gaps]
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps(
                        {"approved": True, "summary": "all green", "findings": [], "gap_waivers": waivers}
                    ),
                )

            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=agy_multi))
            reg.register(_ScriptedBackend("codex", handler=codex_multi))
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                max_repair_rounds=1,
            )
            rdir = tmp / "multi_run"
            ctrl = lp.LoopController(run_dir=rdir, registry=reg, config=cfg)
            s_p = ctrl.start(project_root=repo, task="Multi milestone", mode="unattended")
            self.assertEqual("NEEDS_INPUT", s_p.status)
            # B2-09: Duplicate start in same run_dir MUST fail closed!
            with self.assertRaises(lp.StateTransitionError):
                ctrl.start(project_root=repo, task="Duplicate start", mode="unattended")

            plan = lp.load_plan(rdir, revision=1)
            s_m2_stop = ctrl.approve_plan(plan.approval_token())
            self.assertEqual("STOPPED", s_m2_stop.status)
            self.assertEqual(("M1",), s_m2_stop.completed_milestones)

            # Resume finishes M2 AND runs M3, hits Verifier -> repair round 1 hits quota BEFORE completing!
            s_rep_q = ctrl.resume()
            self.assertEqual("STOPPED", s_rep_q.status)
            self.assertEqual("quota_exhausted", s_rep_q.stop_reason)
            self.assertEqual(("M1", "M2", "M3"), s_rep_q.completed_milestones)
            self.assertTrue(bool(s_rep_q.pending_repair_feedback))

            # Resume runs the pending repair round (instead of wasting cap on re-proof!) and reaches DONE!
            s_done = ctrl.resume()
            self.assertEqual("DONE", s_done.status, s_done.stop_detail)
            self.assertIn("REPAIR", ms_built)
            # B2-10: stop() on DONE refused!
            with self.assertRaises(lp.StateTransitionError):
                ctrl.stop("cannot overwrite done")

            # === 2. B2-10: plan_only single atomic DONE & resume never runs Builder ===
            po_dir = tmp / "plan_only_run"
            po_ctrl = lp.LoopController(run_dir=po_dir, registry=reg, config=cfg)
            po_plan_st = po_ctrl.start(project_root=repo, task="Plan only", mode="plan_only")
            self.assertEqual("NEEDS_INPUT", po_plan_st.status)
            po_plan = lp.load_plan(po_dir, revision=1)
            po_done = po_ctrl.approve_plan(po_plan.approval_token())
            self.assertEqual("DONE", po_done.status)
            self.assertEqual("DONE", po_ctrl.resume().status)

            # === 3. B2-12 & B2-30: Auth-failure cross-vendor failover + hard max_cost_usd budget_exceeded ===
            auth_calls = {"claude": 0}

            def claude_backup(req: Any) -> Any:
                auth_calls["claude"] += 1
                return pr.RunResult(
                    exit_code=0,
                    cost_usd=0.75,
                    final_text=json.dumps({"approved": True, "summary": "Claude failover ok", "concerns": []}),
                )

            reg_auth = pr.BackendRegistry()
            reg_auth.register(
                _ScriptedBackend(
                    "agy", handler=lambda _r: pr.RunResult(exit_code=0, cost_usd=0.50, final_text=_plan_json())
                )
            )
            reg_auth.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: pr.RunResult(
                        exit_code=1, auth_failed=True, error_message="HTTP 401 unauthorized"
                    ),
                )
            )
            reg_auth.register(_ScriptedBackend("claude", handler=claude_backup))
            cfg_auth = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                max_cost_usd=1.00,
                which=lambda exe: f"/usr/bin/{exe}",
                environ={},
            )
            auth_dir = tmp / "auth_budget_run"
            auth_ctrl = lp.LoopController(run_dir=auth_dir, registry=reg_auth, config=cfg_auth)
            s_budget = auth_ctrl.start(project_root=repo, task="Auth failover then budget cap", mode="unattended")
            # Codex failed auth -> failed over to Claude (0.50 + 0.75 = 1.25 >= 1.00) -> budget_exceeded!
            self.assertEqual(1, auth_calls["claude"])
            self.assertEqual("STOPPED", s_budget.status)
            self.assertEqual("budget_exceeded", s_budget.stop_reason)

            # === 4. B2-14 & B2-15: base_patch persisted & applied to worktree; verify_plan checks approved token (B2-29) ===
            bp_repo = tmp / "bp_repo"
            _make_git_repo(
                bp_repo,
                {
                    "mod.py": "VAL = 1\n",
                    "tests/__init__.py": "",
                    "tests/test_mod.py": "import unittest, mod\nclass T(unittest.TestCase):\n    def test_v(self):\n        self.assertEqual(1, mod.VAL)\n",
                },
            )
            # Create a real unified diff patch modifying mod.py to VAL = 2
            patch_bytes = b"diff --git a/mod.py b/mod.py\n--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-VAL = 1\n+VAL = 2\n"
            bp_dir = tmp / "bp_run"
            bp_ctrl = lp.LoopController(run_dir=bp_dir, registry=reg, config=cfg)
            s_bp = bp_ctrl.start(
                project_root=bp_repo, task="Overlay patch test", mode="plan_only", base_patch=patch_bytes
            )
            self.assertEqual("NEEDS_INPUT", s_bp.status)
            self.assertEqual("VAL = 2\n", (Path(s_bp.workspace) / "mod.py").read_text(encoding="utf-8"))
            self.assertTrue((bp_dir / "base.patch").is_file())
            bp_plan = lp.load_plan(bp_dir, revision=1)
            bp_ctrl.approve_plan(bp_plan.approval_token())
            # Swapping approved.json in bp_dir MUST be rejected by verify_plan_workspace (B2-08 / B2-29)!
            evil_plan = lp.CanonicalPlan(
                revision=1, summary="Evil swap", milestones=(lp.PlanMilestone("M1", "X", "X"),)
            )
            lp.save_plan(bp_dir, evil_plan, approved=True)
            with self.assertRaisesRegex(lp.PlanError, "mismatch against recorded approval"):
                lp.verify_plan_workspace(run_dir=bp_dir, workspace=Path(s_bp.workspace), registry=reg, config=cfg)
            self.assertIsNotNone(wt.snapshot_source_tree(Path(s_bp.workspace)))

            # === 5. Track B3 Audit (B3-02, B3-03, B3-04, B3-08, B3-15) ===
            # B3-08: StaleTokenError must NEVER leak the expected or submitted token values!
            real_tok = bp_plan.approval_token()
            bogus_tok = f"r1:{'f' * 64}"
            try:
                lp.verify_approval_token(bp_plan, bogus_tok)
                self.fail("expected StaleTokenError")
            except lp.StaleTokenError as err:
                self.assertNotIn(real_tok, str(err))
                self.assertNotIn(bogus_tok, str(err))

            # B3-03: verify_plan_workspace refuses bare plans/approved.json without state.json AND empty approved_plan_token!
            bare_dir = tmp / "bare_approved_only"
            lp.save_plan(bare_dir, bp_plan, approved=True)
            with self.assertRaisesRegex(lp.PlanError, "state.json"):
                lp.verify_plan_workspace(run_dir=bare_dir, workspace=bp_repo, registry=reg, config=cfg)

            unapp_dir = tmp / "unapproved_state"
            lp.save_plan(unapp_dir, bp_plan, approved=True)
            lp.StateStore(unapp_dir).save(
                lp.RunState(
                    schema_version=2,
                    run_id="unapp",
                    task="Unapproved",
                    status="NEEDS_INPUT",
                    phase="AWAITING_APPROVAL",
                    mode="plan_only",
                    needs_input_kind="plan_approval",
                    project_root=str(bp_repo),
                    workspace=str(bp_repo),
                    branch_name="autocode/unapp",
                    base_commit=s_bp.base_commit,
                    plan_revision=1,
                    approved_plan_token=None,
                ),
                event="unapproved",
            )
            with self.assertRaisesRegex(lp.PlanError, "no recorded plan approval token"):
                lp.verify_plan_workspace(run_dir=unapp_dir, workspace=bp_repo, registry=reg, config=cfg)

            # B3-04: verify_plan_workspace refuses different base_commit & different Git repository!
            # Restore valid approved.json in bp_dir first
            lp.save_plan(bp_dir, bp_plan, approved=True)
            # Create a second commit in bp_repo so we have a distinct valid commit SHA
            (bp_repo / "other.txt").write_text("hi\n", encoding="utf-8")
            wt.run_git(bp_repo, ("add", "other.txt"))
            wt.run_git(bp_repo, ("commit", "-m", "second commit"), env=wt.DEFAULT_GIT_IDENTITY)
            second_sha = wt.run_git(bp_repo, ("rev-parse", "HEAD")).stdout.decode("ascii").strip()
            with self.assertRaisesRegex(lp.PlanError, "does not match approved run baseline"):
                lp.verify_plan_workspace(
                    run_dir=bp_dir, workspace=bp_repo, base_commit=second_sha, registry=reg, config=cfg
                )
            other_repo = tmp / "unrelated_repo"
            _make_git_repo(other_repo, {"x.py": "X = 1\n"})
            with self.assertRaisesRegex(wt.WorktreeError, "does not belong to the approved run's Git repository"):
                lp.verify_plan_workspace(run_dir=bp_dir, workspace=other_repo, registry=reg, config=cfg)

            # B3-02: verify_plan_workspace enforces stricter cap min(saved_cap, config.max_cost_usd) across retries!
            (Path(s_bp.workspace) / "docs").mkdir(exist_ok=True)
            (Path(s_bp.workspace) / "docs" / "note.md").write_text("# Doc\n", encoding="utf-8")
            claude_called = {"n": 0}
            reg_cap = pr.BackendRegistry()
            reg_cap.register(_ScriptedBackend("agy"))
            reg_cap.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: pr.RunResult(
                        exit_code=1, quota_exceeded=True, cost_usd=0.60, error_message="429"
                    ),
                )
            )
            reg_cap.register(
                _ScriptedBackend(
                    "claude",
                    handler=lambda _r: (
                        claude_called.__setitem__("n", claude_called["n"] + 1)
                        or pr.RunResult(exit_code=0, cost_usd=0.60, final_text="{}")
                    ),
                )
            )
            cfg_cap = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                max_cost_usd=0.50,
                which=lambda exe: f"/usr/bin/{exe}",
                environ={},
            )
            res_cap = lp.verify_plan_workspace(
                run_dir=bp_dir, workspace=Path(s_bp.workspace), registry=reg_cap, config=cfg_cap
            )
            self.assertFalse(res_cap.passed)
            self.assertEqual("budget_exceeded", res_cap.stop_reason)
            self.assertEqual(0, claude_called["n"])  # Stopped BEFORE launching paid failover retry!

            # PR #4611 P2-1: repeated verify_plan_workspace shares persisted cumulative spend so second call stops immediately!
            codex_second = {"n": 0}
            reg_cap2 = pr.BackendRegistry()
            reg_cap2.register(_ScriptedBackend("agy"))
            reg_cap2.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: (
                        codex_second.__setitem__("n", codex_second["n"] + 1)
                        or pr.RunResult(exit_code=0, cost_usd=0.01, final_text="{}")
                    ),
                )
            )
            res_cap_again = lp.verify_plan_workspace(
                run_dir=bp_dir, workspace=Path(s_bp.workspace), registry=reg_cap2, config=cfg_cap
            )
            self.assertFalse(res_cap_again.passed)
            self.assertEqual("budget_exceeded", res_cap_again.stop_reason)
            self.assertEqual(0, codex_second["n"])

            # PR #4611 Bug #6 (P1): verify_plan_workspace refuses overriding saved base_patch_sha256!
            fake_patch = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ a/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
            fake_sha = hashlib.sha256(fake_patch).hexdigest()
            with self.assertRaisesRegex(wt.WorktreeError, "base_patch_sha256"):
                lp.verify_plan_workspace(
                    run_dir=bp_dir,
                    workspace=Path(s_bp.workspace),
                    registry=reg,
                    config=cfg,
                    base_patch=fake_patch,
                    base_patch_sha256=fake_sha,
                )
            # And on a clean-baseline run (no saved base_patch_sha256), explicit base_patch is also refused!
            clean_dir = tmp / "clean_baseline_plan"
            clean_repo = tmp / "clean_baseline_repo"
            _make_git_repo(clean_repo, {"a.py": "x = 1\n"})
            ctrl_clean = lp.LoopController(run_dir=clean_dir, registry=reg, config=cfg)
            s_clean = ctrl_clean.start(project_root=clean_repo, task="Clean baseline plan", mode="plan_only")
            s_clean = ctrl_clean.approve_plan(s_clean.pending_approval_token or "")
            self.assertIsNone(s_clean.base_patch_sha256)
            with self.assertRaisesRegex(wt.WorktreeError, "clean baseline"):
                lp.verify_plan_workspace(
                    run_dir=clean_dir,
                    workspace=clean_repo,
                    registry=reg,
                    config=cfg,
                    base_patch=fake_patch,
                    base_patch_sha256=fake_sha,
                )

            # === PR #4611 Run #2 P1-3: Crash recovery consumes reports, keeps r2 (never rolls back to r1), & skips finished repair build ===
            r2_repo = tmp / "crash_r2_repo"
            r2_base = _make_git_repo(r2_repo, {"app.py": "x = 1\n"})
            r2_dir = tmp / "crash_r2_run"
            r2_dir.mkdir()
            p1 = lp.parse_architect_output(_plan_json(summary="R1 plan"), revision=1).plan
            p2 = lp.parse_architect_output(_plan_json(summary="R2 revised plan"), revision=2).plan
            assert p1 is not None and p2 is not None
            lp.save_plan(r2_dir, p1)
            lp.save_plan(r2_dir, p2)
            # Case A: crashed mid-Call-2 without report -> resume() MUST surface r2 (NOT rejected r1)!
            lp.StateStore(r2_dir).save(
                lp.RunState(
                    schema_version=2,
                    run_id="crash-r2",
                    task="Crash R2",
                    status="RUNNING",
                    phase="PLANNING",
                    mode="plan_only",
                    project_root=str(r2_repo),
                    workspace=str(r2_repo),
                    branch_name="",
                    base_commit=r2_base,
                    plan_revision=2,
                    last_reviewed_revision=1,
                    plan_review_calls=2,
                ),
                event="crashed_mid_r2",
            )
            r2_res = lp.LoopController(run_dir=r2_dir, registry=reg, config=cfg).resume()
            self.assertEqual("NEEDS_INPUT", r2_res.status)
            self.assertEqual(2, r2_res.plan_revision)
            self.assertEqual(p2.approval_token(), r2_res.pending_approval_token)

            # Case B: crashed AFTER Plan Reviewer Call 2 wrote its approval report -> resume() consumes it directly!
            r2c_dir = tmp / "crash_r2_consume_run"
            r2c_dir.mkdir()
            lp.save_plan(r2c_dir, p1)
            lp.save_plan(r2c_dir, p2)
            (r2c_dir / "reports").mkdir()
            rec_rpt = r2c_dir / "reports" / "plan-review-2-deadbeef.json"
            rec_rpt.write_text(
                json.dumps({"approved": True, "summary": "R2 approved", "concerns": []}),
                encoding="utf-8",
            )
            lp.StateStore(r2c_dir).save(
                lp.RunState(
                    schema_version=2,
                    run_id="crash-r2c",
                    task="Crash R2 consume",
                    status="RUNNING",
                    phase="PLANNING",
                    mode="plan_only",
                    project_root=str(r2_repo),
                    workspace=str(r2_repo),
                    branch_name="",
                    base_commit=r2_base,
                    plan_revision=2,
                    last_reviewed_revision=1,
                    plan_review_calls=2,
                ),
                event="crashed_after_r2_report",
            )
            live_for_crash = lp.acquire_lease(r2c_dir, "crash-r2c")
            lp.record_inflight_launch(
                r2c_dir,
                live_for_crash,
                role="plan_reviewer",
                phase="PLANNING",
                backend="codex",
                model="gpt-6.2-sol",
                readonly=True,
                workspace=r2_repo,
                report_path=rec_rpt,
            )
            lp.release_lease(r2c_dir, live_for_crash)
            r2c_res = lp.LoopController(run_dir=r2c_dir, registry=reg, config=cfg).resume()
            self.assertEqual("NEEDS_INPUT", r2c_res.status)
            self.assertEqual("plan_approval", r2c_res.needs_input_kind)
            self.assertEqual(2, r2c_res.plan_revision)
            self.assertEqual(2, r2c_res.last_reviewed_revision)

            # === PR #4611 Run #2 P1-5 & P2-2: BackendUnavailableError fails over on checker; Phase-1 WorktreeError stops cleanly ===
            unavail_reg = pr.BackendRegistry()
            unavail_reg.register(
                _ScriptedBackend("agy", handler=lambda _r: pr.RunResult(exit_code=0, final_text=_plan_json()))
            )
            unavail_reg.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: (_ for _ in ()).throw(
                        pr.BackendUnavailableError("Codex CLI (codex) is not installed on PATH")
                    ),
                )
            )
            unavail_reg.register(
                _ScriptedBackend(
                    "claude",
                    handler=lambda _r: pr.RunResult(
                        exit_code=0, final_text=json.dumps({"approved": True, "summary": "claude ok", "concerns": []})
                    ),
                )
            )
            unavail_cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}" if exe in ("agy", "claude") else None,
                environ={},
            )
            unavail_dir = tmp / "unavail_failover_run"
            s_unavail = lp.LoopController(run_dir=unavail_dir, registry=unavail_reg, config=unavail_cfg).start(
                project_root=r2_repo, task="Failover on missing CLI", mode="plan_only"
            )
            self.assertEqual("NEEDS_INPUT", s_unavail.status)
            self.assertEqual("claude", s_unavail.verifier_backend)

            # Phase-1 read-only Architect mutating workspace MUST persist STOPPED (worktree_error), not leave RUNNING!
            mut_reg = pr.BackendRegistry()

            def _mutating_arch(req: Any) -> Any:
                (req.workspace / "app.py").write_text("x = 999\n", encoding="utf-8")
                return pr.RunResult(exit_code=0, final_text=_plan_json())

            mut_reg.register(_ScriptedBackend("agy", handler=_mutating_arch))
            mut_reg.register(_ScriptedBackend("codex"))
            mut_dir = tmp / "phase1_mut_run"
            s_mut = lp.LoopController(run_dir=mut_dir, registry=mut_reg, config=cfg).start(
                project_root=r2_repo, task="Phase 1 readonly check", mode="unattended"
            )
            self.assertEqual("STOPPED", s_mut.status)
            self.assertEqual("worktree_error", s_mut.stop_reason)

            # B3-15: LoopController.start() on existing saved v1 dir fails WITHOUT creating lease.json or .lock!
            v1_dir = tmp / "saved_v1_dir"
            v1_dir.mkdir()
            (v1_dir / "state.json").write_text(
                json.dumps({"status": "TASK_COMPLETE", "brief": "old"}), encoding="utf-8"
            )
            ctrl_v1 = lp.LoopController(run_dir=v1_dir, registry=reg, config=cfg)
            with self.assertRaises(lp.StateTransitionError):
                ctrl_v1.start(project_root=bp_repo, task="Overwrite v1", mode="plan_only")
            self.assertEqual(["state.json"], sorted(p.name for p in v1_dir.iterdir()))

            # === PR #4611 Run #3 P1-4: verify_plan_workspace lease, spend-on-mutation, & persisted failover reuse ===
            vp_repo = tmp / "vp_p14_repo"
            _make_git_repo(vp_repo, {"README.md": "# Init\n"})
            vp_dir = tmp / "vp_p14_run"
            ctrl_vp = lp.LoopController(run_dir=vp_dir, registry=reg, config=cfg)
            s_vp = ctrl_vp.start(project_root=vp_repo, task="Docs update", mode="plan_only")
            s_vp = ctrl_vp.approve_plan(s_vp.pending_approval_token or "")
            (vp_repo / "README.md").write_text("# Updated\n", encoding="utf-8")

            # 1. Active lease on vp_dir MUST block concurrent verify_plan_workspace via LeaseError!
            held_lease = lp.acquire_lease(vp_dir, s_vp.run_id)
            try:
                with self.assertRaises(lp.LeaseError):
                    lp.verify_plan_workspace(run_dir=vp_dir, workspace=vp_repo, registry=reg, config=cfg)
            finally:
                lp.release_lease(vp_dir, held_lease)

            # 2. Mutating read-only Verifier MUST still persist its billed spend to state.json!
            def _mutating_verifier(req: Any) -> Any:
                (req.workspace / "dirty.txt").write_text("oops\n", encoding="utf-8")
                return pr.RunResult(exit_code=0, cost_usd=0.45, final_text="{}")

            reg_mut_v = pr.BackendRegistry()
            reg_mut_v.register(_ScriptedBackend("agy"))
            reg_mut_v.register(_ScriptedBackend("codex", handler=_mutating_verifier))
            res_mut_v = lp.verify_plan_workspace(run_dir=vp_dir, workspace=vp_repo, registry=reg_mut_v, config=cfg)
            self.assertFalse(res_mut_v.passed)
            self.assertEqual("worktree_error", res_mut_v.stop_reason)
            (vp_repo / "dirty.txt").unlink()
            persisted_v_usage = lp.StateStore(vp_dir).load().usage_by_role.get("verifier")
            assert persisted_v_usage is not None
            self.assertAlmostEqual(0.45, persisted_v_usage.cost_usd or 0.0, places=4)

            # 3. Failover inside verify_plan_workspace persists spent_backends & verifier_backend and reuses it on next call!
            calls_p14 = {"codex": 0, "claude": 0}
            reg_fo_v = pr.BackendRegistry()
            reg_fo_v.register(_ScriptedBackend("agy"))
            reg_fo_v.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: (
                        calls_p14.__setitem__("codex", calls_p14["codex"] + 1)
                        or pr.RunResult(exit_code=1, quota_exceeded=True, error_message="HTTP/2 429")
                    ),
                )
            )
            reg_fo_v.register(
                _ScriptedBackend(
                    "claude",
                    handler=lambda _r: (
                        calls_p14.__setitem__("claude", calls_p14["claude"] + 1)
                        or pr.RunResult(
                            exit_code=0,
                            final_text=json.dumps(
                                {"approved": True, "summary": "claude ok", "findings": [], "gap_waivers": []}
                            ),
                        )
                    ),
                )
            )
            cfg_fo_v = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}" if exe in ("agy", "codex", "claude") else None,
                environ={},
            )
            res_fo1 = lp.verify_plan_workspace(run_dir=vp_dir, workspace=vp_repo, registry=reg_fo_v, config=cfg_fo_v)
            self.assertTrue(res_fo1.passed, res_fo1.detail)
            self.assertEqual(1, calls_p14["codex"])
            self.assertEqual(1, calls_p14["claude"])
            st_after_fo = lp.StateStore(vp_dir).load()
            self.assertIn("codex", st_after_fo.spent_backends)
            self.assertEqual("claude", st_after_fo.verifier_backend)
            # Second verify_plan_workspace starts directly on persisted claude without re-hitting spent codex!
            res_fo2 = lp.verify_plan_workspace(run_dir=vp_dir, workspace=vp_repo, registry=reg_fo_v, config=cfg_fo_v)
            self.assertTrue(res_fo2.passed, res_fo2.detail)
            self.assertEqual(1, calls_p14["codex"])
            self.assertEqual(2, calls_p14["claude"])

            # === PR #4611 Run #4 P1-A: Phase-2 read-only Verifier WorktreeError MUST preserve billed Verifier spend! ===
            p2m_repo = tmp / "p2_mut_spend_repo"
            _make_git_repo(p2m_repo, {"README.md": "# Init\n"})
            p2m_dir = tmp / "p2_mut_spend_run"

            def _p2_builder_or_arch(req: Any) -> Any:
                if req.role == "architect":
                    return pr.RunResult(exit_code=0, cost_usd=0.10, final_text=_plan_json(summary="Update README"))
                (req.workspace / "README.md").write_text("# Built\n", encoding="utf-8")
                return pr.RunResult(exit_code=0, cost_usd=0.25, final_text="updated README")

            def _p2_reviewer_or_mut_verifier(req: Any) -> Any:
                if req.role == "plan_reviewer":
                    return pr.RunResult(
                        exit_code=0,
                        cost_usd=0.05,
                        final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []}),
                    )
                (req.workspace / "rogue.txt").write_text("mutated\n", encoding="utf-8")
                return pr.RunResult(exit_code=0, cost_usd=1.25, final_text="{}")

            reg_p2m = pr.BackendRegistry()
            reg_p2m.register(_ScriptedBackend("agy", handler=_p2_builder_or_arch))
            reg_p2m.register(_ScriptedBackend("codex", handler=_p2_reviewer_or_mut_verifier))
            ctrl_p2m = lp.LoopController(run_dir=p2m_dir, registry=reg_p2m, config=cfg)
            s_p2m = ctrl_p2m.start(project_root=p2m_repo, task="Update README", mode="unattended")
            s_p2m = ctrl_p2m.approve_plan(s_p2m.pending_approval_token or "")
            self.assertEqual("STOPPED", s_p2m.status)
            self.assertEqual("worktree_error", s_p2m.stop_reason)
            persisted_p2m = lp.StateStore(p2m_dir).load()
            self.assertIn("verifier", persisted_p2m.usage_by_role)
            self.assertAlmostEqual(1.25, persisted_p2m.usage_by_role["verifier"].cost_usd or 0.0, places=4)

            # === PR #4611 Run #5 R5-P1-1 (_to_command_receipt tail/diags) & R5-P1-7 (Phase-2 BaselineError stop) ===
            rec_conv = lp.controller._to_command_receipt(
                {
                    "exit_code": 2,
                    "tail": "ModuleNotFoundError: No module named 'feat'",
                    "results": {
                        "collection_errors": ["tests.test_feat"],
                        "collection_diagnostics": {"tests.test_feat": "ModuleNotFoundError: No module named 'feat'"},
                        "complete": False,
                    },
                },
                "pytest",
            )
            self.assertIn("No module named 'feat'", rec_conv.tail)
            assert rec_conv.results is not None
            self.assertIn("No module named 'feat'", rec_conv.results.collection_diagnostics["tests.test_feat"])

            # Phase-2 BaselineError/WorktreeError from run_unified_proof MUST stop state.json cleanly (never stuck RUNNING)!
            p2b_repo = tmp / "p2_base_err_repo"
            _make_git_repo(p2b_repo, {"app.py": "x = 1\n"})
            p2b_dir = tmp / "p2_base_err_run"
            reg_p2b = pr.BackendRegistry()
            reg_p2b.register(
                _ScriptedBackend(
                    "agy",
                    handler=lambda r: pr.RunResult(
                        exit_code=0,
                        final_text=_plan_json(summary="Build app") if r.role == "architect" else "built",
                    ),
                )
            )
            reg_p2b.register(
                _ScriptedBackend(
                    "codex",
                    handler=lambda _r: pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []}),
                    ),
                )
            )
            ctrl_p2b = lp.LoopController(run_dir=p2b_dir, registry=reg_p2b, config=cfg)
            s_p2b = ctrl_p2b.start(project_root=p2b_repo, task="Base err test", mode="unattended")
            # Corrupt base_patch_sha256 in state.json to force a Phase-2 BaselineError/WorktreeError during proof!
            st_p2b_mod = lp.StateStore(p2b_dir).load()
            lp.StateStore(p2b_dir).save(
                lp.controller._with_state(st_p2b_mod, base_patch_sha256="deadbeef" * 8),
                event="corrupt_patch_sha",
            )
            with self.assertRaises(wt.WorktreeError):
                ctrl_p2b.approve_plan(s_p2b.pending_approval_token or "")
            # Also test direct BaselineError inside _run_phase2_build_and_verify -> STOPPED (worktree_error)!
            lp.StateStore(p2b_dir).save(
                lp.controller._with_state(st_p2b_mod, base_patch_sha256=None),
                event="restore_patch_sha",
            )
            from unittest import mock as _mock

            with _mock.patch(
                "autocode.loop.controller.run_unified_proof",
                side_effect=lp.controller.BaselineError("corrupt baseline"),
            ):
                s_p2b_done = ctrl_p2b.approve_plan(s_p2b.pending_approval_token or "")
            self.assertEqual("STOPPED", s_p2b_done.status)
            self.assertEqual("worktree_error", s_p2b_done.stop_reason)
            self.assertEqual("STOPPED", lp.StateStore(p2b_dir).load().status)

    def test_large_suite_prompts_stay_bounded_and_preserve_all_gaps(self) -> None:
        """Real repos with 67k+ tests (e.g. expr-lang/expr) must never overflow Verifier/Builder prompt size."""
        lp = _lp()
        pf = importlib.import_module("autocode.proof")
        wt = _wt()

        long_p2p = tuple(f"github.com/expr-lang/expr/ast::TestEval/case_{i:05d}_{'x' * 60}" for i in range(70_000))
        long_f2p = tuple(f"github.com/expr-lang/expr/opt::TestFix/sub_{i:04d}_{'y' * 300}" for i in range(500))
        gap_sha = "a" * 64
        gaps = tuple(
            pf.GapItem(
                gap_id=f"gap-{i:02d}",
                kind="surviving_mutant",
                path="opt/pass.go",
                blob_sha256=gap_sha,
                line=10 + i,
                detail="huge mutant detail " + ("z" * 1000),
            )
            for i in range(8)
        )
        verdict = pf.ProofVerdict(
            status="PASS",
            diff_kind="code",
            guard_only=False,
            fail_to_pass=long_f2p,
            pass_to_pass=long_p2p,
            superseded_matched=tuple(f"pkg::TestOld_{i}" for i in range(200)),
            doc_files=tuple(f"docs/f{i}.md" for i in range(200)),
            notes=tuple("note " + ("n" * 600) for _ in range(100)),
            gap_map=pf.SurvivingMutantMap(gaps=gaps, killed_count=12, survived_count=len(gaps)),
        )
        plan = lp.CanonicalPlan(
            revision=1,
            summary="Fix predicate optimizer",
            milestones=(lp.PlanMilestone("M1", "Fix", "Implement structural compare"),),
        )
        diff = wt.DiffSummary(
            base_commit="1" * 40,
            added=(),
            modified=("opt/pass.go",),
            deleted=(),
            unified_diff="+" + ("d" * 60_000),
        )
        v_prompt = lp.build_verifier_prompt(
            "Fix predicate optimizer",
            plan,
            diff,
            verdict,
            repair_round=1,
            prior_findings=[f"finding {i}: " + ("f" * 1500) for i in range(100)],
        )
        # Must stay vastly below Codex's 1,048,576-char turn limit even when every section saturates
        # (70k tests used to produce >5.5M chars!).
        self.assertLess(len(v_prompt), 120_000)
        self.assertIn('"pass_to_pass_count": 70000', v_prompt)
        self.assertIn('"fail_to_pass_count": 500', v_prompt)
        self.assertIn('"superseded_matched_count": 200', v_prompt)
        self.assertIn('"doc_files_count": 200', v_prompt)
        # Every single gap_id + exact blob_sha256 must remain present so waivers can still validate.
        for g in gaps:
            self.assertIn(g.gap_id, v_prompt)
            self.assertIn(gap_sha, v_prompt)

        b_prompt = lp.build_builder_prompt(
            "Fix predicate optimizer",
            plan,
            plan.milestones[0],
            repair_feedback=[f"err {i}: " + ("e" * 1500) for i in range(100)],
            all_milestones=plan.milestones,
        )
        self.assertLess(len(b_prompt), 50_000)
        self.assertIn("60 additional feedback items omitted", b_prompt)
        # R7-P2-3: notes_count and PRIOR BLOCKING FINDINGS total count are surfaced cleanly.
        self.assertIn('"notes_count": 100', v_prompt)
        self.assertIn("PRIOR BLOCKING FINDINGS (100 total):", v_prompt)
        self.assertIn("60 additional prior findings omitted", v_prompt)

    def test_r7_p1_1_verifier_repair_handoff_no_premature_difflock_and_no_10_item_truncation(self) -> None:
        """Round-0 proof failures must NOT diff-lock Round-1's first Verifier review, and >10 findings must not truncate."""
        lp = _lp()
        pr = _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(
                repo,
                {
                    "app.py": "def val():\n    return 1\n",
                    "tests/__init__.py": "",
                    "tests/test_app.py": (
                        "import unittest, app\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_v(self):\n"
                        "        self.assertEqual(1, app.val())\n"
                    ),
                },
            )
            verifier_prompts: list[str] = []
            builder_calls = 0
            verifier_calls = 0

            def _agy_handler(req: Any) -> Any:
                nonlocal builder_calls
                if req.role == "architect":
                    return pr.RunResult(exit_code=0, final_text=_plan_json(summary="Fix app"))
                builder_calls += 1
                ws = Path(req.workspace)
                if builder_calls == 1:
                    # First build leaves a failing test -> Round 0 deterministic proof FAILS before Verifier ever runs!
                    (ws / "app.py").write_text("def val():\n    return 999\n", encoding="utf-8")
                else:
                    # Repair fixes app.py + adds failing-on-base proving test -> proof PASSES!
                    (ws / "app.py").write_text(
                        "def val():\n    return 1\n\ndef extra():\n    return 2\n", encoding="utf-8"
                    )
                    (ws / "tests" / "test_extra.py").write_text(
                        "import unittest, app\n"
                        "class TExtra(unittest.TestCase):\n"
                        "    def test_extra(self):\n"
                        "        self.assertEqual(2, app.extra())\n",
                        encoding="utf-8",
                    )
                return pr.RunResult(exit_code=0, final_text="built")

            def _codex_handler(req: Any) -> Any:
                nonlocal verifier_calls
                if req.role == "plan_reviewer":
                    return pr.RunResult(
                        exit_code=0, final_text=json.dumps({"approved": True, "summary": "ok", "concerns": []})
                    )
                verifier_calls += 1
                verifier_prompts.append(req.prompt)
                if verifier_calls == 1:
                    # First Verifier review rejects with 12 blocking findings -> ALL 12 must reach Verifier call #2!
                    findings = [
                        {
                            "id": f"F{i:02d}",
                            "severity": "blocking",
                            "path": "app.py",
                            "line": 1,
                            "detail": f"blocking item number {i:02d}",
                            "failing_input": "",
                        }
                        for i in range(1, 13)
                    ]
                    return pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps(
                            {"approved": False, "summary": "12 issues", "findings": findings, "gap_waivers": []}
                        ),
                    )
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps(
                        {"approved": True, "summary": "all 12 resolved", "findings": [], "gap_waivers": []}
                    ),
                )

            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=_agy_handler))
            reg.register(_ScriptedBackend("codex", handler=_codex_handler))
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol"),
                max_repair_rounds=2,
            )
            run_dir = tmp / "run_r7p11"
            ctrl = lp.LoopController(run_dir=run_dir, registry=reg, config=cfg)
            st1 = ctrl.start(project_root=repo, task="Add extra()", mode="unattended")
            st2 = ctrl.approve_plan(st1.pending_approval_token or "")
            self.assertEqual("DONE", st2.status, st2.stop_detail)
            self.assertEqual(2, len(verifier_prompts))
            # Verifier call #1 ran AFTER a Round-0 proof failure, so it MUST NOT be prematurely diff-locked!
            self.assertNotIn("DIFF-LOCKED CHECK", verifier_prompts[0])
            # Verifier call #2 ran AFTER Verifier call #1's 12 findings -> diff-locked with ALL 12 (no [:10] drop!).
            self.assertIn("DIFF-LOCKED CHECK", verifier_prompts[1])
            self.assertIn("PRIOR BLOCKING FINDINGS (12 total):", verifier_prompts[1])
            self.assertIn("[F11]", verifier_prompts[1])
            self.assertIn("[F12]", verifier_prompts[1])

    @unittest.skipUnless(shutil.which("node"), "requires node")
    def test_original_node_suite_display_names_must_be_unique(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "nested"
            path = "tests/legacy.test.js"
            header = "import { describe, test } from 'node:test';\n"
            base = _make_git_repo(
                repo,
                {
                    "package.json": '{"type":"module","scripts":{"test":"node --test"}}',
                    "lib.js": "export const old = 1; export const value = 0;\n",
                    path: header + "import { old } from '../lib.js';\n"
                    "describe('old api', () => { test('first case', () => old); test('second', () => old) });\n"
                    "describe('old', () => test('api second', () => old));\n",
                    "tests/keep.test.js": header + "test('keep', () => {});\n",
                },
            )
            (repo / path).unlink()
            (repo / "lib.js").write_text("export const value = 1;\n")
            (repo / "tests/new.test.js").write_text(
                header + "import { value } from '../lib.js';\ntest('new', () => { if (value !== 1) throw Error(); });\n"
            )
            for title, second, valid in (
                ("api first case", "old api > second", False),
                ("old api first case", "old api second", False),
                ("old api first case", "old api > second", True),
                ("old api > first case", "old api > second", True),
            ):
                plan = lp.CanonicalPlan(
                    1,
                    "Replace old",
                    (lp.PlanMilestone("M1", "Change", "Remove old"),),
                    supersedes=tuple(
                        lp.SupersedesSpec("M1", path, t, "Replaced") for t in (title, second, "old > api second")
                    ),
                )
                result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base, max_total_mutants=1)
                self.assertEqual(valid, result.verdict.status == "PASS", result.verdict)

    @unittest.skipUnless(shutil.which("node"), "requires node")
    def test_deleted_superseded_file_must_account_for_every_original_test(self) -> None:
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "api"
            header = "import { test } from 'node:test';\nimport assert from 'node:assert/strict';\n"
            old = "tests/old.test.js"
            base = _make_git_repo(
                repo,
                {
                    "package.json": '{"type":"module","scripts":{"test":"node --test"}}',
                    "lib.js": "export const old = 1;\nexport const value = 0;\n",
                    old: header + "import { old } from '../lib.js';\n"
                    "test('first', () => assert.equal(old, 1));\ntest('second', () => assert.ok(old));\n",
                    "tests/keep.test.js": header + "import { value } from '../lib.js';\n"
                    "test('keep', () => assert.ok(value >= 0));\n",
                },
            )
            (repo / old).unlink()
            (repo / "lib.js").write_text("export const value = 1;\n")
            (repo / "tests/new.test.js").write_text(
                header + "import { value } from '../lib.js';\ntest('updated', () => assert.equal(value, 1));\n"
            )
            for titles in (("first",), ("first", "second")):
                plan = lp.CanonicalPlan(
                    1,
                    "Remove old",
                    (lp.PlanMilestone("M1", "Update", "Update value"),),
                    supersedes=tuple(lp.SupersedesSpec("M1", old, t, "Removed old") for t in titles),
                )
                result = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base, max_total_mutants=1)
                self.assertEqual(len(titles) == 2, result.verdict.status == "PASS", result.verdict)
            self.assertEqual(2, len(result.verdict.superseded_matched))
            self.assertIn("tests/keep.test.js::keep", result.verdict.pass_to_pass)
            (repo / "tests/keep.test.js").unlink()
            lost = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base, max_total_mutants=1)
            self.assertNotEqual("PASS", lost.verdict.status)
            self.assertIn("tests/keep.test.js::keep", lost.verdict.lost_tests)

    def test_go_compiled_supersedes_stubs_only_approved_test_and_fails_closed_on_other_breaks(self) -> None:
        """Go breaking API rename with approved supersedes compiles & runs all non-superseded original tests."""
        import shutil as _shutil

        if not _shutil.which("go"):
            self.skipTest("go toolchain not installed")
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "go_sup"
            base_sha = _make_git_repo(
                repo,
                {
                    "go.mod": "module example.com/gosup\n\ngo 1.21\n",
                    "lib.go": "package gosup\nfunc OldAPI(n int) int { return n + 1 }\nfunc KeepAPI(n int) int { return n * 2 }\n",
                    "lib_test.go": (
                        'package gosup\nimport ("strings"; "testing")\n'
                        'func TestOldAPI(t *testing.T) {\n\t_ = strings.ToUpper("x")\n\tif OldAPI(1) != 2 { t.Fatal("bad") }\n}\n'
                        'func TestKeepAPI(t *testing.T) {\n\tif KeepAPI(3) != 6 { t.Fatal("bad") }\n}\n'
                    ),
                },
            )
            # Candidate renames OldAPI -> NewAPI and replaces TestOldAPI -> TestNewAPI (keeping KeepAPI intact).
            (repo / "lib.go").write_text(
                "package gosup\nfunc NewAPI(n int) int { return n + 1 }\nfunc KeepAPI(n int) int { return n * 2 }\n",
                encoding="utf-8",
            )
            (repo / "lib_test.go").write_text(
                'package gosup\nimport "testing"\n'
                'func TestNewAPI(t *testing.T) {\n\tif NewAPI(1) != 2 { t.Fatal("bad") }\n}\n'
                'func TestKeepAPI(t *testing.T) {\n\tif KeepAPI(3) != 6 { t.Fatal("bad") }\n}\n',
                encoding="utf-8",
            )
            plan = lp.CanonicalPlan(
                revision=1,
                summary="Rename OldAPI to NewAPI",
                milestones=(lp.PlanMilestone("M1", "Rename", "Rename OldAPI to NewAPI"),),
                supersedes=(lp.SupersedesSpec("C1", "lib_test.go", "TestOldAPI", "Renamed OldAPI to NewAPI"),),
                allow_import_seam=True,
            )
            res = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base_sha, max_mutants_per_file=2)
            self.assertEqual(
                "PASS", res.verdict.status, f"failures={res.verdict.failures} unv={res.verdict.unverified}"
            )
            self.assertTrue(any("TestOldAPI" in s for s in res.verdict.superseded_matched))
            self.assertTrue(any("TestKeepAPI" in s for s in res.verdict.pass_to_pass))

            # Fail-closed: if candidate ALSO breaks non-superseded KeepAPI signature, proof MUST fail!
            (repo / "lib.go").write_text(
                "package gosup\nfunc NewAPI(n int) int { return n + 1 }\nfunc KeepAPI(n int, extra int) int { return n * extra }\n",
                encoding="utf-8",
            )
            (repo / "lib_test.go").write_text(
                'package gosup\nimport "testing"\n'
                'func TestNewAPI(t *testing.T) {\n\tif NewAPI(1) != 2 { t.Fatal("bad") }\n}\n'
                'func TestKeepAPI(t *testing.T) {\n\tif KeepAPI(3, 2) != 6 { t.Fatal("bad") }\n}\n',
                encoding="utf-8",
            )
            res_broken = lp.run_unified_proof(workspace=repo, plan=plan, base_commit=base_sha, max_mutants_per_file=1)
            self.assertNotEqual("PASS", res_broken.verdict.status)

    def test_structured_questions_preserve_choices_without_approving(self) -> None:
        roles = importlib.import_module("autocode.loop.roles")
        question = {"question": "Which mode?", "options": ["fast", "safe"]}
        data = {"status": "needs_input", "questions": [question, "When?"]}
        outcome = roles.parse_architect_output(json.dumps(data), revision=1)
        self.assertEqual(("Which mode?\n- fast\n- safe", "When?"), outcome.questions)
        self.assertIsNone(outcome.plan)
        rich = {
            "id": "Q1",
            "question": "Which mode?",
            "options": [{"label": "Safe", "description": "Slow"}, {"label": "Fast", "description": "Quick"}],
        }
        for item in ({"question": "When?"}, rich):
            outcome = roles.parse_architect_output(json.dumps({**data, "questions": [item]}), revision=1)
            self.assertIsNone(outcome.plan)
            self.assertIn(item["question"], outcome.questions[0])
            if item is rich:
                for value in ("Safe", "Slow", "Fast", "Quick", "Q1"):
                    self.assertIn(value, outcome.questions[0])
        for extra in ({"default": "safe"}, {"options": [None]}, {"question": ""}):
            with self.assertRaises(roles.PlanError):
                roles.parse_architect_output(json.dumps({**data, "questions": [question | extra]}), revision=1)

    def test_prompts_guard_against_preexisting_baseline_limitations_and_repair_spirals(self) -> None:
        lp = _lp()
        pf = importlib.import_module("autocode.proof")
        plan = lp.CanonicalPlan(
            revision=1,
            summary="Fix nested inline table dotted key deletion",
            milestones=(lp.PlanMilestone("M1", "Fix", "Fix nested dotted key deletion"),),
            guards=(
                lp.GuardSpec("G1", command="git diff --exit-code HEAD -- src/"),
                lp.GuardSpec("", test_name="test_keep_public_api"),
            ),
            assumptions=("Target Python 3.11 syntax",),
            constraints=("Preserve the public interface",),
            exclusions=("Changing unrelated parsers",),
        )
        request = "Write the report to review/results.json"
        architect = lp.build_architect_prompt(request)
        self.assertNotIn("runtime_depends_on", architect)
        task = "Produce architecture/components.json with runtime blocks"
        for prompt in (
            lp.build_architect_prompt(task),
            lp.build_plan_reviewer_prompt(task, plan, round_number=1),
            lp.build_builder_prompt(task, plan, plan.milestones[0]),
        ):
            self.assertIn("runtime_depends_on", prompt)
            self.assertIn("PORT", prompt)
        self.assertIn(request, architect)
        for prompt in (architect, lp.build_plan_reviewer_prompt(request, plan, round_number=1)):
            self.assertIn("existing test", prompt)
            self.assertIn("on the unchanged checkout", prompt)
            self.assertIn("new test names", prompt)
        self.assertIn("counterexample", lp.build_builder_prompt(request, plan, plan.milestones[0]))
        self.assertIn("original test files", architect)
        builder = lp.build_builder_prompt(request, plan, plan.milestones[0])
        self.assertIn("focused tests", builder)
        self.assertIn("on disk", builder)
        repaired = lp.build_builder_prompt(
            request,
            plan,
            plan.milestones[0],
            repair_feedback=("no changed files found against effective base",),
            all_milestones=(
                lp.PlanMilestone("M", "Report", "Save it to result.txt", acceptance_criteria=("Check text",)),
            ),
        )
        self.assertIn("Save it to result.txt", repaired)
        self.assertIn("Check text", repaired)
        self.assertIn("No edits reached", repaired)
        self.assertIn("Only the Builder", architect)
        self.assertIn("Never ask for tools, permissions", architect)
        self.assertIn("without requiring answers first", architect)
        self.assertIn("exactly one of test_name or command", architect)
        self.assertIn("report-only", architect)
        self.assertIn("guard_only=true", architect)
        self.assertIn("guard_only=false", architect)
        self.assertIn("candidate-only", architect)
        self.assertIn("one milestone", architect)
        self.assertIn("fresh Builder", architect)
        self.assertIn("do not perform the task", architect)
        pr_prompt = lp.build_plan_reviewer_prompt("Fix bug", plan, round_number=1)
        self.assertIn(plan.canonical_bytes().decode(), pr_prompt)
        self.assertIn("batch", pr_prompt)
        self.assertIn("predetermine findings", pr_prompt)
        self.assertIn("pre-existing baseline architecture", pr_prompt)
        self.assertIn("fresh Builder", pr_prompt)
        self.assertIn("verifiable worktree change", pr_prompt)
        self.assertIn("do not ask to split a single deliverable", pr_prompt)
        pr_round2 = lp.build_plan_reviewer_prompt(
            "Fix bug",
            plan,
            round_number=2,
            prior_plan=plan,
            prior_concerns=(lp.ReviewConcern("C1", "blocking", "Combine read and write", "", "Merge into M1"),),
        )
        self.assertIn("only the affected excerpts", pr_round2)
        self.assertIn("ROUND-2 DIFF-LOCKED CHECK", pr_round2)
        self.assertNotIn("do not ask to split a single deliverable", pr_round2)
        for prompt in (architect, pr_prompt):
            self.assertIn("all candidate changes staged", prompt)
            self.assertIn(":(exclude)", prompt)
            self.assertIn("individual test", prompt)
            self.assertIn("behavior-preserving refactor", prompt)
            self.assertIn("guard_only=true on the plan and each milestone", prompt)
            self.assertIn("one entry per replaced test", prompt)
            self.assertIn("start with 'check: run '", prompt)

        bld_prompt = lp.build_builder_prompt(
            "Fix bug",
            plan,
            plan.milestones[0],
            repair_feedback=("Fix concrete defect X",),
            all_milestones=plan.milestones,
        )
        self.assertIn("unmet requirement for each blocker", bld_prompt)
        self.assertIn("Keep repairs minimal and scoped", bld_prompt)
        for prompt in (bld_prompt, lp.build_builder_prompt("Fix bug", plan, plan.milestones[0])):
            self.assertIn(plan.constraints[0], prompt)
            self.assertIn(plan.exclusions[0], prompt)
            self.assertIn(plan.assumptions[0], prompt)
            self.assertIn("APPROVED PASS-TO-PASS GUARDS", prompt)
            self.assertIn("- [G1] command: git diff --exit-code HEAD -- src/", prompt)
            self.assertIn("- test: test_keep_public_api", prompt)
            self.assertIn("required report files", prompt)
            self.assertIn("No separate JSON self-report is required.", prompt)
            self.assertNotIn("just make the code/test edits", prompt)

        bare_plan = lp.CanonicalPlan(
            revision=1,
            summary="Minimal edit",
            milestones=(lp.PlanMilestone("M1", "Edit", "Update module"),),
        )
        bare_prompt = lp.build_builder_prompt("Minimal edit", bare_plan, bare_plan.milestones[0])
        for header in (
            "APPROVED CONSTRAINTS:",
            "OUT OF SCOPE:",
            "APPROVED ASSUMPTIONS:",
            "APPROVED PASS-TO-PASS GUARDS",
        ):
            self.assertNotIn(header, bare_prompt)

        verdict = pf.ProofVerdict(status="PASS", diff_kind="code", guard_only=False)
        diff_sum = _wt().DiffSummary(
            base_commit="HEAD",
            added=(),
            modified=("x.py",),
            deleted=(),
            unified_diff="--- a/x.py\n+++ b/x.py\n",
        )
        v0 = lp.build_verifier_prompt("Fix bug", plan, diff_sum, verdict, repair_round=0)
        self.assertIn("each blocking claim", v0)
        self.assertIn("permitted interpretation", v0)
        for prompt in (bld_prompt, bare_prompt, v0):
            with self.subTest(role=prompt[:60]):
                self.assertIn("missing guarantee", prompt)
                self.assertIn("choice of remedy", prompt)
                self.assertIn("hypothetical policy", prompt)
        self.assertIn("advisories and questions", v0)
        self.assertIn("runtime_depends_on", lp.build_verifier_prompt(task, plan, diff_sum, verdict))
        self.assertIn("pre-existing codebase limitations outside the approved plan", v0)
        self.assertIn("analogous", v0)

        v1 = lp.build_verifier_prompt(
            "Fix bug",
            plan,
            diff_sum,
            verdict,
            repair_round=1,
            prior_findings=("[f1] x.py:10 real bug",),
        )
        self.assertIn("PASSED on the\n     baseline (or passed before this repair)", v1)
        self.assertIn("pre-existing baseline limitations", v1)

    def test_single_file_report_delivers_approved_boundaries_and_guards_to_builder_and_repair(self) -> None:
        for timeout in (
            "none",
            "edited",
            "unchanged",
            "incomplete",
            "limit",
            "limit_twice",
            "limit_empty",
            "limit_repair",
            "limit_edited",
            "limit_budget",
            "limit_other",
            "limit_zero",
        ):
            with self.subTest(timeout=timeout):
                self._exercise_report_repair(timeout)

    def _exercise_report_repair(self, timeout: str) -> None:
        lp, pr = _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            run_dir = tmp / "run"
            _make_git_repo(
                repo,
                {
                    "src/app.py": "def add(a, b):\n    return a + b\n",
                    "tests/test_app.py": (
                        "import unittest\nfrom src.app import add\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_add(self):\n"
                        "        self.assertEqual(add(1, 2), 3)\n"
                    ),
                },
            )
            plan_payload = json.dumps(
                {
                    "status": "ready",
                    "questions": [],
                    "plan": {
                        "summary": "Inspect src/app.py and write review/results.json",
                        "guard_only": True,
                        "allow_import_seam": False,
                        "milestones": [
                            {
                                "id": "M1",
                                "title": "Inspect and write review/results.json",
                                "description": "Read src/app.py and write findings to review/results.json.",
                                "acceptance_criteria": [
                                    f"check: run {shlex.quote(sys.executable)} -c "
                                    "\"import json; assert json.load(open('review/results.json'))['ok'] is True\""
                                ],
                                "advisory_paths": ["review/results.json"],
                                "guard_only": True,
                            }
                        ],
                        "guards": [{"criterion_id": "G1", "command": "git diff --exit-code HEAD -- src/"}],
                        "supersedes": [],
                        "assumptions": ["No runtime source files change"],
                        "constraints": ["Write valid JSON to review/results.json"],
                        "exclusions": ["Editing src/app.py"],
                    },
                }
            )
            builder_prompts: list[str] = []
            efforts = []
            limit = timeout.startswith("limit")
            exhausted = pr.RunResult(exit_code=0, reasoning_exhausted=True, output_tokens=32000, cost_usd=0.01)
            reviewer_prompts: list[str] = []

            def primary_handler(req: Any) -> Any:
                if req.role == "architect":
                    return pr.RunResult(exit_code=0, cost_usd=0.0, final_text=plan_payload)
                if req.role == "builder":
                    builder_prompts.append(req.prompt)
                    efforts.append(req.route.reasoning_effort)
                    if limit and timeout != "limit_edited" and (len(efforts) == 1 or timeout == "limit_twice"):
                        return exhausted
                    if timeout == "limit_empty":
                        return pr.RunResult(exit_code=0)
                    if timeout == "unchanged":
                        return pr.RunResult(exit_code=-1, timed_out=True, error_message="timeout")
                    out = req.workspace / "review" / "results.json"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    payload = {
                        "ok": len(builder_prompts) > (2 if timeout == "limit_repair" else 1)
                        or timeout == "limit_edited"
                    }
                    out.write_text(json.dumps(payload) + "\n", encoding="utf-8")
                    if timeout == "limit_edited":
                        return exhausted
                    if timeout in ("edited", "incomplete"):
                        return pr.RunResult(exit_code=-1, timed_out=True, error_message="timeout")
                    return pr.RunResult(exit_code=0, final_text="Wrote review/results.json")
                raise AssertionError(req.role)

            def verifier_handler(req: Any) -> Any:
                if req.role == "plan_reviewer":
                    reviewer_prompts.append(req.prompt)
                    return pr.RunResult(
                        exit_code=0,
                        cost_usd=0.0,
                        final_text=json.dumps({"approved": True, "summary": "OK", "concerns": []}),
                    )
                if req.role == "verifier":
                    return pr.RunResult(
                        exit_code=0,
                        final_text=json.dumps({"approved": True, "summary": "OK", "findings": [], "gap_waivers": []}),
                    )
                raise AssertionError(req.role)

            reg = pr.BackendRegistry()
            route = (
                pr.RouteSpec("kilocode", "zai-coding-plan/glm-5.4", "high")
                if limit and timeout != "limit_other"
                else pr.RouteSpec("claude", "claude-sonnet-4-5", "high")
            )
            reg.register(_ScriptedBackend(route.backend, handler=primary_handler))
            reg.register(_ScriptedBackend("codex", handler=verifier_handler))
            cfg = lp.LoopConfig(
                primary_route=route,
                verifier_route=pr.RouteSpec("codex", "gpt-5.4"),
                max_cost_usd=0.01 if timeout == "limit_budget" else 0.0,
                max_repair_rounds=0 if timeout in ("incomplete", "limit_zero") else 2,
            )
            ctrl = lp.LoopController(run_dir=run_dir, registry=reg, config=cfg)
            st = ctrl.start(project_root=repo, task="Audit src/app.py and write review/results.json")
            self.assertEqual("NEEDS_INPUT", st.status)
            done = ctrl.approve_plan(st.pending_approval_token)
            if limit:
                expected = {
                    "limit": ["high", "low"],
                    "limit_twice": ["high", "low"],
                    "limit_empty": ["high", "low"],
                    "limit_other": ["high", "high"],
                    "limit_repair": ["high", "low", "high"],
                }.get(timeout, ["high"])
                events = ctrl.store.read_events()
                self.assertEqual(
                    expected, [e["reasoning_effort"] for e in events if e["event"] == "role_builder_finished"]
                )
                self.assertEqual(expected.count("low"), sum(e["event"] == "builder_reasoning_retry" for e in events))
                self.assertEqual(expected, efforts)
                self.assertEqual(
                    64000 if timeout == "limit_twice" else 32000, done.usage_by_role["builder"].output_tokens
                )
                self.assertEqual(len(efforts), done.usage_by_role["builder"].calls)
                if timeout in ("limit", "limit_edited", "limit_other", "limit_repair"):
                    self.assertEqual("DONE", done.status, done.stop_detail)
                    self.assertEqual(1, done.usage_by_role["verifier"].calls)
                else:
                    self.assertEqual("STOPPED", done.status)
                    self.assertNotIn("verifier", done.usage_by_role)
                    self.assertEqual(
                        "budget_exceeded" if timeout == "limit_budget" else "provider_error", done.stop_reason
                    )
                return
            if timeout == "incomplete":
                self.assertEqual("STOPPED", done.status)
                self.assertEqual("repair_cap_reached", done.stop_reason)
                self.assertEqual(1, len(builder_prompts))
                self.assertNotIn("verifier", done.usage_by_role)
                return
            if timeout == "unchanged":
                self.assertEqual("STOPPED", done.status)
                self.assertEqual(2, len(builder_prompts))
                self.assertNotIn("verifier", done.usage_by_role)
                return
            self.assertEqual("DONE", done.status, f"{done.stop_reason}: {done.stop_detail}")
            self.assertEqual(1, done.usage_by_role["verifier"].calls)
            self.assertEqual(1, done.repair_round)
            self.assertEqual(1, len(reviewer_prompts))
            self.assertIn("fresh Builder", reviewer_prompts[0])
            self.assertEqual(2, len(builder_prompts))
            for prompt in builder_prompts:
                self.assertIn("APPROVED CONSTRAINTS:\n- Write valid JSON to review/results.json", prompt)
                self.assertIn("OUT OF SCOPE:\n- Editing src/app.py", prompt)
                self.assertIn("APPROVED ASSUMPTIONS:\n- No runtime source files change", prompt)
                self.assertIn("- [G1] command: git diff --exit-code HEAD -- src/", prompt)
                self.assertIn("required report files", prompt)
            self.assertIn("CURRENT MILESTONE [M1]:", builder_prompts[0])
            self.assertIn("APPROVED PLAN MILESTONES & ACCEPTANCE CRITERIA:", builder_prompts[1])

    def test_blank_unused_go_imports_handles_aliased_import_diagnostic(self) -> None:
        """P2-1: Go compiler diagnostic '\"pkg\" imported as alias and not used' is blanked cleanly."""
        lp = _lp()
        with tempfile.TemporaryDirectory() as tmp_str:
            tree = Path(tmp_str)
            (tree / "a_test.go").write_text(
                'package p\nimport (\n\tstr "strings"\n\t"testing"\n)\nfunc TestOld(t *testing.T) { t.Fatal("stub") }\n',
                encoding="utf-8",
            )
            changed = lp.controller._blank_unused_go_imports(
                tree,
                ["a_test.go"],
                './a_test.go:3:2: "strings" imported as str and not used\n',
            )
            self.assertTrue(changed)
            updated = (tree / "a_test.go").read_text(encoding="utf-8")
            self.assertIn('_ "strings"', updated)
            self.assertNotIn('str "strings"', updated)

    def test_transient_agy_checker_failure_is_bounded_and_charged(self) -> None:
        lp, pr = _lp(), _pr()
        missing = pr.RunResult(exit_code=1, error_message="NOT_FOUND (code 404): Requested entity was not found.")
        ok = pr.RunResult(exit_code=0, final_text='{"approved":true,"summary":"OK","concerns":[]}')
        for replies, expected in (
            ([missing, ok], "NEEDS_INPUT"),
            ([missing, missing], "STOPPED"),
            ([pr.RunResult(exit_code=1, error_message="unknown model")], "STOPPED"),
        ):
            with self.subTest(expected=expected, calls=len(replies)), tempfile.TemporaryDirectory() as directory:
                tmp = Path(directory)
                _make_git_repo(tmp / "repo", {"app.py": "value = 1\n"})
                reg = pr.BackendRegistry()
                reg.register(
                    _ScriptedBackend("kilocode", handler=lambda _: pr.RunResult(exit_code=0, final_text=_plan_json()))
                )
                responses = iter(replies)
                reviewer = _ScriptedBackend("agy", handler=lambda _: next(responses))
                reg.register(reviewer)
                cfg = lp.LoopConfig(
                    primary_route=pr.RouteSpec("kilocode", "zai-coding-plan/glm-5.4", "high"),
                    verifier_route=pr.RouteSpec("agy", "claude-opus-5-5", "high"),
                    which=lambda exe: f"/usr/bin/{exe}",
                )
                ctrl = lp.LoopController(run_dir=tmp / "run", registry=reg, config=cfg)
                state = ctrl.start(project_root=tmp / "repo", task="Fix pagination", mode="plan_only")
                self.assertEqual(expected, state.status, state.stop_detail)
                self.assertEqual(len(replies), len(reviewer.calls))
                self.assertEqual(len(replies), state.plan_review_calls)
                self.assertEqual(len(replies), state.usage_by_role["plan_reviewer"].calls)

    def test_issue_4612_plan_reviewer_timeout_retries_count_toward_hard_cap(self) -> None:
        """#4612-9: Injecting a timeout before blocking review must never launch more than MAX_PLAN_REVIEW_CALLS times."""
        lp, pr = _lp(), _pr()
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(repo, {"app.py": "def f():\n    return 1\n"})
            reviewer_launches = {"n": 0}

            def arch_handler(_req: Any) -> Any:
                return pr.RunResult(exit_code=0, final_text=_plan_json(summary="Plan draft"))

            def rev_handler(_req: Any) -> Any:
                reviewer_launches["n"] += 1
                # Inject timeout on odd launches (1st, 3rd) and blocking review on even launches (2nd, 4th).
                if reviewer_launches["n"] % 2 == 1:
                    return pr.RunResult(exit_code=124, timed_out=True, error_message="provider timeout")
                return pr.RunResult(
                    exit_code=0,
                    final_text=json.dumps(
                        {
                            "approved": False,
                            "summary": "Still blocking",
                            "concerns": [
                                {
                                    "id": f"C{reviewer_launches['n']}",
                                    "severity": "blocking",
                                    "summary": "Fix plan detail",
                                    "requested_change": "Clarify milestone",
                                }
                            ],
                        }
                    ),
                )

            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=arch_handler))
            reg.register(_ScriptedBackend("codex", handler=rev_handler))
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                which=lambda exe: f"/usr/bin/{exe}",
            )
            run_dir = tmp / "run_timeout_cap"
            ctrl = lp.LoopController(run_dir=run_dir, registry=reg, config=cfg)
            state = ctrl.start(project_root=repo, task="Timeout cap check", mode="plan_only")
            # Total provider launches MUST NEVER exceed MAX_PLAN_REVIEW_CALLS (2)!
            self.assertLessEqual(reviewer_launches["n"], lp.MAX_PLAN_REVIEW_CALLS)
            self.assertEqual(reviewer_launches["n"], state.plan_review_calls)
            self.assertEqual(lp.MAX_PLAN_REVIEW_CALLS, state.plan_review_calls)
            self.assertEqual("NEEDS_INPUT", state.status)
            self.assertEqual("plan_approval_at_cap", state.needs_input_kind)

    def test_issue_4612_repair_cap_exhaustion_avoids_noop_resume_and_allows_edited_reverify(self) -> None:
        """#4612-12: After repair_cap_reached on max_repair_rounds=0, do not recommend or run a no-op resume."""
        lp, pr = _lp(), _pr()
        bd = importlib.import_module("autocode.board")
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            repo = tmp / "repo"
            _make_git_repo(
                repo,
                {
                    "mathx.py": "def clamp(x):\n    return x\n",
                    "test_mathx.py": (
                        "import unittest, mathx\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_zero(self):\n"
                        "        self.assertEqual(0, mathx.clamp(0))\n"
                    ),
                },
            )
            builder_calls = {"n": 0}

            def primary_handler(req: Any) -> Any:
                if req.role == "architect":
                    return pr.RunResult(exit_code=0, final_text=_plan_json(summary="Fix clamp"))
                builder_calls["n"] += 1
                return pr.RunResult(exit_code=0, final_text="No edits made")

            ok_reply = json.dumps(
                {"approved": True, "summary": "OK", "concerns": [], "findings": [], "gap_waivers": []}
            )
            reg = pr.BackendRegistry()
            reg.register(_ScriptedBackend("agy", handler=primary_handler))
            reg.register(_ScriptedBackend("codex", handler=lambda _r: pr.RunResult(exit_code=0, final_text=ok_reply)))
            cfg = lp.LoopConfig(
                primary_route=pr.RouteSpec("agy", "gemini-4-carbon", "medium"),
                verifier_route=pr.RouteSpec("codex", "gpt-6.2-sol", "medium"),
                max_repair_rounds=0,
                which=lambda exe: f"/usr/bin/{exe}",
            )
            run_dir = tmp / "run repair exhausted"
            ctrl = lp.LoopController(run_dir=run_dir, registry=reg, config=cfg)
            ctrl.start(project_root=repo, task="Fix clamp", mode="unattended")
            stopped = ctrl.approve_plan(lp.load_plan(run_dir, revision=1).approval_token())
            self.assertEqual("STOPPED", stopped.status)
            self.assertEqual("repair_cap_reached", stopped.stop_reason)
            self.assertEqual(1, builder_calls["n"])

            # Recommended command MUST NOT offer a no-op `autocode resume`!
            self.assertNotIn("autocode resume", stopped.recovery_command)
            summary = bd.load_run_summary(run_dir)
            self.assertNotIn("autocode resume", summary.next_command)

            with self.subTest("inspection command"):
                state = importlib.import_module("autocode.loop.state")
                self.assertEqual(
                    ["autocode", "agent-step", "changes", "--run-dir", str(run_dir)],
                    shlex.split(state.inspect_changes_command(run_dir)),
                )
            reader = importlib.import_module("autocode.board.v1_reader")
            fallback = reader._next_command_v2(
                run_dir, status="STOPPED", needs_kind=None, stop_reason=stopped.stop_reason, recovery_command=""
            )
            for command in (stopped.recovery_command, summary.next_command, fallback):
                with self.subTest(command=command):
                    args = shlex.split(command)
                    self.assertEqual(["autocode", "agent-step", "changes", "--run-dir", str(run_dir)], args)
                    result = subprocess.run(
                        [sys.executable, "-m", "autocode", *args[1:]],
                        env={**os.environ, "PYTHONPATH": str(SRC_DIR)},
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertTrue(json.loads(result.stdout))

            # Calling resume() on unchanged inputs MUST fail closed without looping or calling Builder!
            with self.assertRaisesRegex(lp.StateTransitionError, "autocode agent-step changes") as raised:
                ctrl.resume()
            for detail in (stopped.stop_detail, str(raised.exception)):
                with self.subTest(detail=detail):
                    command = detail.split("`autocode verify ", 1)[1].split("`", 1)[0]
                    self.assertEqual(["--plan", str(run_dir), "--workspace", stopped.workspace], shlex.split(command))
            self.assertEqual(1, builder_calls["n"])
            self.assertEqual(0, lp.StateStore(run_dir).load().max_repair_rounds)

            # Once the operator actually edits the worktree with a valid fix, resume() re-verifies & finishes!
            ws = Path(stopped.workspace)
            (ws / "mathx.py").write_text("def clamp(x):\n    return max(0, x)\n", encoding="utf-8")
            (ws / "test_mathx.py").write_text(
                "import unittest, mathx\n"
                "class T(unittest.TestCase):\n"
                "    def test_zero(self):\n"
                "        self.assertEqual(0, mathx.clamp(0))\n"
                "    def test_neg(self):\n"
                "        self.assertEqual(0, mathx.clamp(-3))\n",
                encoding="utf-8",
            )
            done = ctrl.resume()
            self.assertEqual("DONE", done.status)
            self.assertEqual(1, builder_calls["n"])
            self.assertEqual(0, done.max_repair_rounds)


if __name__ == "__main__":
    unittest.main()
