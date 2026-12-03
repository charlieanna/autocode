"""#4478 & #4491: wait for stated subscription quota reset (zero real sleeps via injected clock/sleep)."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import autocode_job_failure as job_failure
import autocode_job_source as job_source
import autocode_quota_fallback as quota_fallback
import autocode_quota_route as quota_route
import autocode_quota_wait as quota_wait
import autocode_route_pool as route_pool
import autocode_route_recovery as route_recovery
import autocode_util as util


class Facade(SimpleNamespace):
    CONFIGURED = True

    def login_check(self, workspace):
        return {}

    def check_models(self, routes, workspace):
        return None

    def check_subscription_routes(self, routes, workspace):
        return None

    def local_settings(self, workspace):
        return {
            "engine": self.name,
            "identity_version": 1,
            "executable": f"/usr/bin/{self.name}",
            "config_sha256": "a" * 64,
        }


class QuotaWaitTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"AUTOCODE_SECOND_VENDOR": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_parse_reset_time_supports_iso_relative_and_wall_clock_with_timezone_and_rejects_past_iso(self):
        now = "2026-12-03T17:00:00Z"
        # Future ISO timestamp + 60s skew buffer
        iso_dt = quota_wait.parse_reset_time("Your limit will reset at 2026-12-03T17:45:00Z.", now)
        self.assertEqual(dt.datetime(2026, 12, 3, 17, 46, 0, tzinfo=dt.UTC), iso_dt)

        # Past explicit calendar date is rejected (never loops on stale historical timestamps)
        self.assertIsNone(quota_wait.parse_reset_time("Your limit will reset at 2026-10-09 10:51:41", now))

        # Relative durations + 60s buffer
        rel_m = quota_wait.parse_reset_time("Quota exceeded; try again in 45 minutes.", now)
        self.assertEqual(dt.datetime(2026, 12, 3, 17, 46, 0, tzinfo=dt.UTC), rel_m)
        rel_hm = quota_wait.parse_reset_time("Usage cap hit, resets in 2h 15m", now)
        self.assertEqual(dt.datetime(2026, 12, 3, 19, 16, 0, tzinfo=dt.UTC), rel_hm)

        # Wall-clock with explicit IANA timezone: 2026-12-03 17:00 UTC is 09:00 PST (UTC-8), so 10pm PST is 2026-12-04 06:00 UTC (+60s)
        pst = quota_wait.parse_reset_time("You've hit your limit · resets 10pm (America/Los_Angeles)", now)
        self.assertEqual(dt.datetime(2026, 12, 4, 6, 1, 0, tzinfo=dt.UTC), pst)

        # Wall-clock rolling forward +1 day when already past in reference tz
        ref_pst = dt.datetime(2026, 12, 3, 10, 30, 0, tzinfo=dt.timezone(dt.timedelta(hours=-8)))
        rolled = quota_wait.parse_reset_time("You’ve hit your usage limit. Try again at 9:45 AM.", ref_pst)
        # Next day 2026-12-04 09:45 PST == 2026-12-04 17:45 UTC + 60s == 17:46 UTC
        self.assertEqual(dt.datetime(2026, 12, 4, 17, 46, 0, tzinfo=dt.UTC), rolled)

    def test_stage_waits_for_earliest_subscription_reset_clears_exhaustion_and_retries_without_real_sleep(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            codex_events = root / "codex-01.jsonl"
            codex_events.write_text(
                json.dumps({"type": "error", "error": {"message": "Usage limit hit. Try again in 20 minutes."}}) + "\n"
            )
            claude_events = root / "claude-02.jsonl"
            claude_events.write_text(
                json.dumps({"type": "error", "error": {"message": "Usage limit hit. Resets in 2 hours."}}) + "\n"
            )
            tools = {
                "claude": Facade(
                    name="claude", DEFAULT_MODELS={"plan_reviewer": "claude-fable-5-2", "planner": "claude-opus-5-5"}
                ),
                "codex": Facade(name="codex", DEFAULT_MODELS={"plan_reviewer": "gpt-6.2-sol"}),
            }
            state = {
                "status": "RUNNING",
                "phase": "PLANNING",
                "next_stage": "review_plan",
                "settings": {
                    "engine": "opencode",
                    "provider": "claude",
                    "limits": {"max_seconds": 7200},
                    "roles": {
                        "planner": {"engine": "opencode", "provider": "claude", "model": "claude-opus-5-5"},
                        "plan_reviewer": {"engine": "opencode", "provider": "claude", "model": "claude-fable-5-2"},
                    },
                },
                "active_stage": {
                    "stage": "review_plan",
                    "role": "plan_reviewer",
                    "route_role": "plan_reviewer",
                    "iteration": 1,
                    "attempt": 2,
                    "attempt_id": "001/review-plan-02",
                    "events": str(claude_events),
                    "pid": 1234,
                    "finished_at": "2026-12-03T17:00:00Z",
                    "exit_code": 1,
                    "model": "claude-fable-5-2",
                },
                "user_events": [
                    {
                        "kind": quota_route.KIND,
                        "actor": "runner",
                        "role": "plan_reviewer",
                        "from": "gpt-6.2-sol",
                        "to": "claude-fable-5-2",
                        "pause_status": quota_route.QUOTA_STATUS,
                        "tool": {"from": "codex", "to": "claude"},
                        "events": str(codex_events),
                    }
                ],
            }
            slept: list[float] = []
            current_time = [dt.datetime(2026, 12, 3, 17, 0, 0, tzinfo=dt.UTC)]

            def fake_clock():
                return current_time[0].isoformat().replace("+00:00", "Z")

            def fake_sleep(seconds: float):
                slept.append(seconds)
                current_time[0] += dt.timedelta(seconds=seconds)

            runtime = SimpleNamespace(
                now=fake_clock,
                native_calls=None,
                opencode=tools["claude"],
                timeout_recovery_guard=mock.Mock(),
                count_automatic_recovery=mock.Mock(),
                abandon_stage=mock.Mock(
                    side_effect=lambda st, *_a, **_kw: st.setdefault("stages", []).append(
                        {**st.pop("active_stage"), "abandoned": True}
                    )
                ),
                write_json=lambda path, val: path.write_text(json.dumps(val)),
            )
            recovered = route_recovery.recover(
                runtime,
                state,
                root,
                root,
                SimpleNamespace(status=quota_route.QUOTA_STATUS),
                offers_fn=lambda _b, _w: [],
                which=lambda name: f"/usr/bin/{name}" if name in ("claude", "codex") else None,
                resolve=lambda name: tools[name],
                clock=fake_clock,
                sleep=fake_sleep,
            )
            self.assertTrue(recovered)
            # Picked earliest reset: codex (20m + 60s = 1260s) rather than claude (2h = 7260s)!
            self.assertAlmostEqual(1260.0, sum(slept), places=2)
            self.assertEqual(
                ("codex", "gpt-6.2-sol"),
                (
                    state["settings"]["roles"]["plan_reviewer"]["provider"],
                    state["settings"]["roles"]["plan_reviewer"]["model"],
                ),
            )
            wait_events = [e for e in state["user_events"] if e.get("kind") == "quota_reset_wait"]
            self.assertEqual(1, len(wait_events))
            self.assertEqual(("codex", "2026-12-03T17:21:00Z"), (wait_events[0]["tool"], wait_events[0]["reset_at"]))
            obs = [o for o in state.get("efficiency_observations", []) if o.get("category") == "waiting"]
            self.assertEqual(1, len(obs))
            self.assertEqual("quota_reset_wait", obs[0]["provenance"]["phase"])
            # Pre-reset codex exhaustion is cleared in spent_tools and active_quota_exhausted_accounts!
            self.assertNotIn("codex", quota_fallback.spent_tools(state, ""))
            self.assertNotIn("codex:openai", route_pool.active_quota_exhausted_accounts(state))

    def test_workflow_job_waits_for_reset_when_within_budget_and_falls_through_when_exceeding_budget_or_interrupted(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp:
            import subprocess

            base = Path(temp)
            root = base / "work"
            run_dir = base / "run"
            root.mkdir()
            run_dir.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "init",
                ],
                cwd=root,
                check=True,
            )
            (root / "mod.py").write_text("v = 1\n")
            events = run_dir / "job-01.jsonl"
            events.write_text(
                json.dumps({"type": "error", "error": {"message": "Usage limit reached. Try again in 15 minutes."}})
                + "\n"
            )
            src_id = util.digest(job_source.identity(root, source_paths=["mod.py"]))
            claude = Facade(name="claude", DEFAULT_MODELS={"tester": "claude-opus-5-5"})

            def make_job_state(max_seconds: int):
                st = {
                    "status": "PAUSED_JOB_FAILURE",
                    "phase": "PAUSED_OR_BLOCKED",
                    "next_stage": "write_acceptance_tests",
                    "settings": {
                        "engine": "opencode",
                        "provider": "claude",
                        "limits": {"max_seconds": max_seconds},
                        "roles": {
                            "builder": {"engine": "opencode", "provider": "claude", "model": "claude-sonnet-5-5"},
                            "acceptance_tester": {
                                "engine": "opencode",
                                "provider": "claude",
                                "model": "claude-opus-5-5",
                            },
                        },
                    },
                    "stages": [],
                    "user_events": [],
                }
                st["job_failure"] = {
                    "stage": "write_acceptance_tests",
                    "attempt_id": "001/job-01",
                    "job_retry_token": "jr:orig",
                    "reason": "Tester: quota used up (Try again in 15 minutes.)",
                    "kind": "quota",
                    "pause_status": quota_route.QUOTA_STATUS,
                    "source_identity": src_id,
                    "source_paths": ["mod.py"],
                    "configuration": job_failure.configuration(st),
                    "archive": str(run_dir),
                    "write_diagnosis": {"restored": [], "deleted": [], "unrestored": []},
                    "unrestored": [],
                    "route": {
                        "id": "route-acceptance_tester",
                        "route_role": "acceptance_tester",
                        "job": "Tester (acceptance tests)",
                        "stopped_model": "claude-opus-5-5",
                        "current_model": "claude-opus-5-5",
                        "engine": "claude",
                        "cause": "quota",
                    },
                }
                st["recovery_context"] = {
                    "kind": "job_failure",
                    "stage": "write_acceptance_tests",
                    "attempt_id": "001/job-01",
                    "events": str(events),
                }
                return st

            runtime = SimpleNamespace(
                now=lambda: "2026-12-03T17:00:00Z",
                native_calls=None,
                opencode=claude,
                dispatch=SimpleNamespace(enforce_cross_model_verification=lambda _s: None),
                timeout_recovery_guard=mock.Mock(),
                count_automatic_recovery=mock.Mock(),
                write_json=lambda path, val: path.write_text(json.dumps(val)),
            )

            # 1) Exceeds remaining run time budget (960s > 300s) -> returns False immediately without sleeping!
            tight = make_job_state(max_seconds=300)
            slept_tight: list[float] = []
            self.assertFalse(
                route_recovery.recover_job(
                    runtime,
                    runtime,
                    tight,
                    run_dir,
                    root,
                    reroute=job_failure.reroute,
                    offers_fn=lambda _b, _w: [],
                    which=lambda name: "/usr/bin/claude" if name == "claude" else None,
                    resolve=lambda _name: claude,
                    clock=lambda: "2026-12-03T17:00:00Z",
                    sleep=slept_tight.append,
                )
            )
            self.assertEqual([], slept_tight)

            # 2) Interrupted mid-wait by pause-requested -> returns False cleanly!
            interrupted = make_job_state(max_seconds=3600)
            ticks = [0]

            def interrupt_sleep(_s: float):
                ticks[0] += 1
                (run_dir / "pause-requested").write_text("1")

            self.assertFalse(
                route_recovery.recover_job(
                    runtime,
                    runtime,
                    interrupted,
                    run_dir,
                    root,
                    reroute=job_failure.reroute,
                    offers_fn=lambda _b, _w: [],
                    which=lambda name: "/usr/bin/claude" if name == "claude" else None,
                    resolve=lambda _name: claude,
                    clock=lambda: "2026-12-03T17:00:00Z",
                    sleep=interrupt_sleep,
                )
            )
            (run_dir / "pause-requested").unlink()
            self.assertEqual(1, ticks[0])
            self.assertEqual("PAUSED_JOB_FAILURE", interrupted["status"])

            # 3) Within budget (960s <= 3600s) -> sleeps 960s via fake sleep and authorizes exact retry!
            ok_state = make_job_state(max_seconds=3600)
            slept_ok: list[float] = []
            self.assertTrue(
                route_recovery.recover_job(
                    runtime,
                    runtime,
                    ok_state,
                    run_dir,
                    root,
                    reroute=job_failure.reroute,
                    offers_fn=lambda _b, _w: [],
                    which=lambda name: "/usr/bin/claude" if name == "claude" else None,
                    resolve=lambda _name: claude,
                    clock=lambda: "2026-12-03T17:00:00Z",
                    sleep=slept_ok.append,
                )
            )
            self.assertAlmostEqual(960.0, sum(slept_ok), places=2)
            self.assertEqual("RUNNING", ok_state["status"])
            self.assertEqual("jr:orig", ok_state["job_retry_authorization"]["token"])
            job_failure.admit(
                ok_state,
                {
                    "stage": "write_acceptance_tests",
                    "job_source": {"before_identity": src_id, "source_paths": ["mod.py"]},
                },
                root,
            )
            self.assertTrue(ok_state["job_retry_authorization"]["consumed"])


if __name__ == "__main__":
    unittest.main()
