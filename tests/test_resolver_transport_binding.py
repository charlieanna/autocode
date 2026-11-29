"""A Resolver whose route comes from a role on another tool keeps its recovery admissible.

A run that gives the task planner its own tool (``--role-transport task_planner=TOOL``) derives the
Resolver's route and tool binding from it at the Resolver's first launch (``units.autoresolver``).
The recovery packet bound before that launch already counted the route as derived; it must count the
tool binding the same way, or the launch it was made for is refused as a stale handoff and the run
pauses for a person (PAUSED_STALE_HANDOFF) instead of resolving.
"""

import copy
import unittest

import autocode_quota_route as quota_route
import autocode_resolver_recovery as recovery
import autocode_role_transport as role_transport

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


if __name__ == "__main__":
    unittest.main()
