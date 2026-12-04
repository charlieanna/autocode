"""A Resolver whose route comes from a role on another tool keeps its recovery admissible.

A run that gives the task planner its own tool (``--role-transport task_planner=TOOL``) derives the
Resolver's route and tool binding from it at the Resolver's first launch (``units.autoresolver``).
The recovery packet bound before that launch already counted the route as derived; it must count the
tool binding the same way, or the launch it was made for is refused as a stale handoff and the run
pauses for a person (PAUSED_STALE_HANDOFF) instead of resolving.
"""

import copy
import unittest

import autocode_launch_binding as launch_binding
import autocode_quota_route as quota_route
import autocode_resolver_recovery as recovery
import autocode_role_transport as role_transport
import autocode_tool_update as tool_update

IDENTITY = {"provider": "fixture_command", "identity": {"engine": "fixture_command", "config_sha256": "a" * 64}}


def state():
    return {
        "goal_contract": {"hash": "contract", "revision": 3},
        "current_task": {"id": "task-1"},
        "settings": {
            "engine": "opencode",
            "provider": "opencode",
            "roles": {
                "builder": {"model": "glm", "engine": "opencode"},
                "task_planner": {"model": "fixture", "engine": "opencode", "provider": "fixture_command"},
            },
            "transport_identities": {"role:task_planner": copy.deepcopy(IDENTITY)},
        },
    }


def launch_resolver(run):
    """What the Resolver's preparation does to the settings before it launches (units.autoresolver)."""
    roles = run["settings"]["roles"]
    roles.setdefault("resolver", copy.deepcopy(roles["task_planner"]))
    role_transport.inherit(run["settings"], "resolver", "task_planner")


class ResolverTransportBindingTests(unittest.TestCase):
    def test_the_resolvers_first_launch_keeps_the_recovery_it_was_bound_for(self):
        run = state()
        saved = recovery._binding(run, "revision")
        launch_resolver(run)
        self.assertIn("role:resolver", run["settings"]["transport_identities"], "the launch derives a binding")
        self.assertTrue(recovery._holds(saved, run, "revision"))

    def test_a_resolver_already_launched_binds_the_same(self):
        run = state()
        launched = state()
        launch_resolver(launched)
        self.assertEqual(recovery._binding(run, "revision"), recovery._binding(launched, "revision"))

    def test_a_changed_tool_binding_still_stales_the_recovery(self):
        run = state()
        saved = recovery._binding(run, "revision")
        launch_resolver(run)
        run["settings"]["transport_identities"]["role:resolver"]["identity"]["config_sha256"] = "b" * 64
        self.assertFalse(recovery._holds(saved, run, "revision"))
        other = state()
        other["settings"]["transport_identities"]["role:task_planner"]["identity"]["config_sha256"] = "c" * 64
        self.assertFalse(recovery._holds(saved, other, "revision"))

    def test_a_run_on_one_tool_is_unchanged(self):
        run = state()
        del run["settings"]["roles"]["task_planner"]["provider"]
        run["settings"]["transport_identities"] = {}
        saved = recovery._binding(run, "revision")
        launch_resolver(run)
        self.assertTrue(recovery._holds(saved, run, "revision"))


class ResolverAfterAModelChangeTests(unittest.TestCase):
    """A model named for the Task Planner (``--stage-model``, a quota stop) before the Resolver first launches.

    The binding undoes the named model, so the Resolver it derives is the old one; the launch copies the
    Task Planner's actual route, the new one. Bound as it stood, that copy staled the very repair the
    packet was held for (PAUSED_STALE_HANDOFF, seen in a live run that changed the Task Planner's model).
    """

    def run_state(self):
        return {
            "goal_contract": {"hash": "contract", "revision": 3},
            "current_task": {"id": "task-1"},
            "settings": {
                "engine": "opencode",
                "roles": {
                    "builder": {"engine": "opencode", "model": "haiku", "reasoning_effort": "medium"},
                    "task_planner": {"engine": "opencode", "model": "opus", "reasoning_effort": "medium"},
                },
            },
        }

    def assigned(self):
        run = self.run_state()
        quota_route.assign(run, "task_planner", "sonnet", at="t", via="stage_models")
        self.assertEqual("sonnet", run["settings"]["roles"]["task_planner"]["model"])
        return run

    def test_the_resolvers_first_launch_after_a_model_change_keeps_the_recovery(self):
        run = self.assigned()
        saved = recovery._binding(run, "revision")
        launch_resolver(run)
        self.assertEqual("sonnet", run["settings"]["roles"]["resolver"]["model"], "the launch copies the new model")
        self.assertEqual(saved, recovery._binding(run, "revision"))
        self.assertTrue(recovery._holds(saved, run, "revision"))

    def test_a_resolver_on_its_own_model_still_stales_the_recovery(self):
        run = self.assigned()
        saved = recovery._binding(run, "revision")
        launch_resolver(run)
        run["settings"]["roles"]["resolver"]["model"] = "haiku"
        self.assertFalse(recovery._holds(saved, run, "revision"))
        other = self.assigned()
        launch_resolver(other)
        other["settings"]["roles"]["task_planner"]["model"] = "haiku"  # not a named change
        self.assertFalse(recovery._holds(saved, other, "revision"))

    def test_a_binding_saved_with_the_copy_as_it_stood_still_holds(self):
        run = self.assigned()
        launch_resolver(run)
        saved = {**recovery._binding(run, "revision")}
        saved["settings_hash"] = recovery.util.digest(recovery._bound_settings(run, recovery._CEILINGS, copied=False))
        self.assertNotEqual(saved, recovery._binding(run, "revision"))
        self.assertTrue(recovery._holds(saved, run, "revision"))

    def test_a_runner_quota_switch_on_a_resolver_with_null_provider_keeps_the_recovery(self):
        # Live dogfood run 20261203-131318-agent-5afdab: roles['resolver'] was copied from task_planner with
        # 'provider': None, a recovery packet was sealed, 003/resolver-01 hit Claude quota and moved to agy,
        # and _undo_transport popped 'provider': None so 003/resolver-02 paused PAUSED_STALE_HANDOFF (settings).
        agy_id = {
            "engine": "agy",
            "identity_version": 2,
            "executable": "/opt/homebrew/bin/agy",
            "launch_policy_sha256": "a" * 64,
            "version": "1.5.24",
        }
        run = {
            "goal_contract": {"hash": "contract", "revision": 3},
            "current_task": {"id": "task-1"},
            "settings": {
                "engine": "opencode",
                "provider": "claude",
                "roles": {
                    "builder": {"engine": "opencode", "model": "claude-sonnet-5-5", "provider": None},
                    "task_planner": {"engine": "opencode", "model": "claude-opus-5-5", "provider": None},
                },
                "transport_identities": {},
            },
        }
        launch_resolver(run)
        saved = recovery._binding(run, "revision")
        quota_route.assign(
            run,
            "resolver",
            "gemini-4-neon",
            at="2026-12-04T08:23:05Z",
            via="runner",
            actor="runner",
            tool={"provider": "agy", "identity": agy_id},
        )
        self.assertTrue(recovery._holds(saved, run, "revision"))
        # Also verify already-saved pre-fix route_assignment records that lacked transport.from_present.
        legacy = copy.deepcopy(run)
        legacy["user_events"][-1]["transport"].pop("from_present", None)
        self.assertTrue(recovery._holds(saved, legacy, "revision"))

    def test_a_version_only_tool_update_keeps_held_recovery_and_launch_bindings(self):
        # #4473 + #4485: adopting a background tool self-update (1.5.23 -> 1.5.24) must not invalidate
        # an already-sealed recovery packet or launch_binding, even when another role later switches to it.
        agy_23 = {
            "engine": "agy",
            "identity_version": 2,
            "executable": "/opt/homebrew/bin/agy",
            "launch_policy_sha256": "a" * 64,
            "version": "1.5.23",
        }
        agy_24 = {**agy_23, "version": "1.5.24"}
        run = {
            "goal_contract": {"hash": "contract", "revision": 3},
            "current_task": {"id": "task-1"},
            "settings": {
                "engine": "opencode",
                "provider": "claude",
                "roles": {
                    "builder": {"engine": "opencode", "model": "claude-sonnet-5-5", "provider": None},
                    "task_planner": {"engine": "opencode", "model": "claude-opus-5-5", "provider": None},
                    "tester": {"engine": "opencode", "model": "claude-opus-5-5", "provider": None},
                },
                "transport_identities": {},
            },
        }
        quota_route.assign(
            run,
            "tester",
            "gemini-4-neon",
            at="2026-12-04T00:05:00Z",
            via="runner",
            actor="runner",
            tool={"provider": "agy", "identity": agy_23},
        )
        launch_resolver(run)
        before_update_packet = recovery._binding(run, "revision")
        stage_record: dict = {}
        launch_binding.capture_launch_binding(run, stage_record, {"revision": "revision"})

        # Background tool update 1.5.23 -> 1.5.24 (#4473) happens while the packet and launch_binding stand.
        saved_tester = run["settings"]["transport_identities"]["role:tester"]["identity"]
        self.assertTrue(tool_update.adopt(run["settings"], saved_tester, agy_24, binding="role:tester"))
        run["settings"]["tool_updates"][-1]["at"] = "2026-12-04T08:15:18Z"
        self.assertTrue(recovery._holds(before_update_packet, run, "revision"))
        self.assertEqual([], launch_binding._drift(stage_record["launch_binding"], run, {"revision": "revision"}))

        # A packet sealed AFTER the tool update, followed by a runner quota switch onto the updated tool, also holds.
        after_update_packet = recovery._binding(run, "revision")
        quota_route.assign(
            run,
            "resolver",
            "gemini-4-neon",
            at="2026-12-04T08:23:05Z",
            via="runner",
            actor="runner",
            tool={"provider": "agy", "identity": agy_24},
        )
        self.assertTrue(recovery._holds(before_update_packet, run, "revision"))
        self.assertTrue(recovery._holds(after_update_packet, run, "revision"))

        # Any unrecorded non-version drift still invalidates the binding.
        tampered = copy.deepcopy(run)
        tampered["settings"]["transport_identities"]["role:tester"]["identity"]["launch_policy_sha256"] = "b" * 64
        tampered["user_events"][0]["transport"]["to"]["identity"]["identity"]["launch_policy_sha256"] = "b" * 64
        self.assertFalse(recovery._holds(after_update_packet, tampered, "revision"))


if __name__ == "__main__":
    unittest.main()
