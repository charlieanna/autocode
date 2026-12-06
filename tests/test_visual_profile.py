"""Owned-file structural controls, not model/transport/visual acceptance claims."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_contract_identity as contract
import autocode_provider_launch as provider_launch
import autocode_tool_containment as containment
import autocode_util as util
import autocode_visual_profile as profile
import autocode_visual_runtime as visual
import goal_fixtures
from autocode_taskrun import TaskRun
from providers import opencode

from tests.visual_capture_fixtures import make_capture, png


class VisualProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="visual-profile-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.run = self.root / ".autocode" / "runs" / "owned"
        self.directory = self.run / "sol.visual"
        self.directory.mkdir(parents=True)
        self.sdk = self.root / ".autocode" / "visual-sdk"
        self.sdk.mkdir()
        self.executable = self.root / ".autocode" / "opencode"
        self.executable.write_text("#!/bin/sh\nexit 99\n")
        self.executable.chmod(0o700)
        dependencies = {"@opencode-ai/plugin": "1.18.33"}
        (self.sdk / "package.json").write_text(json.dumps({"private": True, "dependencies": dependencies}))
        packages = {"": {"dependencies": dependencies}}
        for name in ("plugin", "sdk"):
            key = "node_modules/@opencode-ai/" + name
            directory = self.sdk / key
            (directory / "dist").mkdir(parents=True)
            (directory / "package.json").write_text(json.dumps({"name": "@opencode-ai/" + name, "version": "1.18.33"}))
            (directory / "dist" / "index.js").write_text("// structural fixture; no model or SDK implementation\n")
            packages[key] = {
                "version": "1.18.33",
                "resolved": "https://registry.npmjs.org/" + name,
                "integrity": "sha512-structural-test-not-a-real-package",
            }
        (self.sdk / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": packages}))
        self.manifest()
        control = self.root / ".autocode" / ("tool-containment-" + "a" * 32)
        control.mkdir()
        (control / "scratch").mkdir()
        (control / "shell").write_text("#!/bin/sh\nexit 99\n")
        (control / "policy.sb").write_text(containment.policy(self.root, control / "scratch"))
        (control / "conformance.json").write_text('{"test_only_structural_fixture":true}\n')
        self.boundary = {
            "version": 1,
            "platform": "darwin",
            "native_version": "1.18.33",
            "workspace": str(self.root),
            "allow_write": False,
            "tools": ["bash"],
            "scratch": str(control / "scratch"),
        }
        for name, filename in (("shell", "shell"), ("profile", "policy.sb"), ("conformance", "conformance.json")):
            path = control / filename
            path.chmod(0o500 if name == "shell" else 0o400)
            self.boundary[name] = str(path)
            self.boundary[name + "_sha256"] = util.file_hash(path)
        self.activity = Path(profile.__file__).resolve().parent / "providers" / "opencode_activity.mjs"
        self.plugin = self.directory / "image-delivery.mjs"
        self.plugin.write_bytes(Path(profile.__file__).with_name("autocode_image_delivery.mjs").read_bytes())
        self.images = []
        for kind in ("reference", "candidate"):
            path = self.directory / (kind + ".png")
            png(path, 2, 1)
            self.images.append(
                {
                    "case_id": "one",
                    "kind": kind,
                    "path": str(path),
                    "sha256": util.file_hash(path),
                    "mime": "image/png",
                    "width": 2,
                    "height": 1,
                    "bytes": path.stat().st_size,
                }
            )
        self.permissions = {
            "*": "deny",
            "bash": {"*": "allow", "git *": "deny", "npm *": "ask"},
            "external_directory": "deny",
        }
        self.config = {
            "$schema": "https://opencode.ai/config.json",
            "share": "disabled",
            "autoupdate": False,
            "shell": self.boundary["shell"],
            "plugin": [self.activity.as_uri(), self.plugin.as_uri()],
            "agent": {
                "autocode_tester": {
                    "mode": "primary",
                    "model": "openai/gpt-6-sol",
                    "permission": deepcopy(self.permissions),
                }
            },
        }
        self.env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/original-home-not-opened",
            "XDG_CONFIG_HOME": "/original-config-not-opened",
            "XDG_DATA_HOME": "/original-data-not-opened",
            "XDG_CACHE_HOME": "/original-cache-not-opened",
            "XDG_STATE_HOME": "/original-state-not-opened",
            "OPENCODE_TEST_MANAGED_CONFIG_DIR": "/original-managed-not-opened",
            "OPENCODE_CONFIG_CONTENT": json.dumps(self.config),
            "SHELL": self.boundary["shell"],
            "AUTOCODE_TOOL_CONTAINMENT": json.dumps(self.boundary),
            "NODE_OPTIONS": "--require malicious.js",
            "UNRELATED_SECRET": "must-not-survive",
            "AUTOCODE_IMAGE_AUDIT": json.dumps(
                {
                    "path": str(self.directory / "delivery.jsonl"),
                    "attempt_id": "owned-attempt",
                    "binding_sha256": "b" * 64,
                }
            ),
        }
        self.base = [
            str(self.executable),
            "run",
            "--dir",
            str(self.root),
            "--format",
            "json",
            "--agent",
            "autocode_tester",
            "--model",
            "openai/gpt-6-sol",
            "--variant",
            "high",
            "--title",
            "owned visual review",
        ]
        self.command = [*self.base, *(value for row in self.images for value in ("--file", row["path"]))]
        identity = {
            "engine": "opencode",
            "version": "1.18.33",
            "identity_version": 2,
            "executable": str(self.executable),
            "config_hashes": {
                "/original-config-not-opened/opencode/opencode.json": None,
                str(self.activity): util.file_hash(self.activity),
            },
            "environment_config_hashes": {"OPENCODE_CONFIG_CONTENT": None, "OPENCODE_CONFIG_DIR": None},
        }
        self.declaration = {
            "version": 1,
            "mode": "isolated-builtin-openai",
            "opencode_version": "1.18.33",
            "model": "openai/gpt-6-sol",
            "reasoning_effort": "high",
            "sdk_path": ".autocode/visual-sdk",
            "sdk_manifest_sha256": util.file_hash(self.sdk / profile.MANIFEST),
            "transport_identity_sha256": util.digest(identity),
            "executable_sha256": util.file_hash(self.executable),
            "max_requests": 2,
            "image_limits": {"width": 2, "height": 1, "pixels": 2, "bytes": 4096},
        }
        self.state = {
            "workspace": str(self.root),
            "settings": {
                "engine": "opencode",
                "provider": "opencode",
                "roles": {"tester": {"engine": "opencode", "model": "openai/gpt-6-sol", "reasoning_effort": "high"}},
                "transport_identity": identity,
            },
            "goal_contract": {
                "task_id": "one",
                "revision": 1,
                "approval_status": "approved",
                "body": {"constraints": [], "open_blocking_questions": []},
            },
        }
        self.approve()
        self.worker = {
            "engine": "opencode",
            "provider": "opencode",
            "configured": False,
            "role": "tester",
            "model": "openai/gpt-6-sol",
            "planning": False,
            "provider_session": None,
            "command": self.base,
            "environment": deepcopy(self.env),
            "tool_containment": self.boundary,
        }
        self.worker["environment"]["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            {**self.config, "plugin": [self.activity.as_uri()]}
        )
        # Platform selection only: no mocked authority callback or model receipt.
        self.host_platform = sys.platform
        self.platform = patch.object(containment, "sys", SimpleNamespace(platform="darwin"))
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def manifest(self):
        path = self.sdk / profile.MANIFEST
        if path.exists():
            path.chmod(0o600)
        files = {
            item.relative_to(self.sdk).as_posix(): util.file_hash(item)
            for item in self.sdk.rglob("*")
            if item.is_file() and item.name != profile.MANIFEST
        }
        path.write_text(json.dumps({"version": 1, "files": files}, sort_keys=True))
        path.chmod(0o400)

    def approve(self, *, constraints=None):
        saved = self.state["goal_contract"]
        saved["body"]["constraints"] = (
            constraints if constraints is not None else [profile.MARKER + json.dumps(self.declaration)]
        )
        saved["hash"] = util.digest({key: saved[key] for key in ("task_id", "revision", "body")})
        saved["approval_event"] = {"actor": "user_cli", "token": contract.token(saved)}
        self.state["user_events"] = [deepcopy(saved["approval_event"])]

    def launch(self, callback=None):
        callback = callback or profile.authority(self.state, self.worker, self.root, self.run)
        return callback(
            command=self.command,
            env=self.env,
            plugin_path=self.plugin,
            directory=self.directory,
            images=self.images,
            reviewer={"provider": "opencode", "model": "openai/gpt-6-sol"},
        )

    def test_owned_prebootstrap_prepares_pinned_isolation_without_mutating_inputs(self):
        before = deepcopy((self.command, self.env, self.state, self.worker))
        original_read = Path.open
        opened = []

        def only_owned(path, *args, **kwargs):
            opened.append(str(path))
            self.assertFalse(str(path).startswith("/original-"))
            self.assertNotEqual("auth.json", path.name)
            return original_read(path, *args, **kwargs)

        with patch.object(Path, "open", only_owned):
            result = self.launch()
        self.assertTrue(opened)
        self.assertEqual(before, (self.command, self.env, self.state, self.worker))
        self.assertEqual(self.command, result["command"])
        child = result["environment"]
        self.assertNotIn("NODE_OPTIONS", child)
        self.assertNotIn("UNRELATED_SECRET", child)
        self.assertNotIn("OPENCODE_CONFIG_DIR", child)
        self.assertEqual("/original-data-not-opened", child["XDG_DATA_HOME"])
        for key in (
            "HOME",
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
            "OPENCODE_TEST_MANAGED_CONFIG_DIR",
            "TMPDIR",
        ):
            self.assertTrue(Path(child[key]).is_relative_to(self.directory))
            self.assertEqual(0o700, Path(child[key]).stat().st_mode & 0o777)
        config = json.loads(child["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(self.permissions, config["agent"]["autocode_tester"]["permission"])
        self.assertEqual(list(self.permissions["bash"]), list(config["agent"]["autocode_tester"]["permission"]["bash"]))
        self.assertEqual(self.boundary["shell"], config["shell"])
        staged_activity = self.directory / "activity.mjs"
        self.assertEqual([staged_activity.as_uri(), self.plugin.as_uri()], config["plugin"])
        self.assertEqual(self.activity.read_bytes(), staged_activity.read_bytes())
        self.assertEqual(0o400, staged_activity.stat().st_mode & 0o777)
        self.assertEqual(["openai"], config["enabled_providers"])
        self.assertEqual(child["OPENCODE_CONFIG_CONTENT"] + "\n", (self.directory / "opencode-final.json").read_text())
        audit = json.loads(child["AUTOCODE_IMAGE_AUDIT"])
        self.assertEqual(2, audit["max_requests"])
        self.assertEqual(
            {"provider": "opencode", "model": "openai/gpt-6-sol", "agent": "autocode_tester"}, audit["reviewer"]
        )
        self.assertFalse(Path(audit["path"]).exists())
        self.assertEqual(util.digest(child), result["child_identity"]["environment_sha256"])
        for path, expected in result["evidence_hashes"].items():
            self.assertTrue(Path(path).is_relative_to(self.run))
            self.assertEqual(expected, util.file_hash(path))
        proof = json.loads((self.directory / "profile.json").read_bytes())
        self.assertFalse(proof["globally_wider_permissions"])
        self.assertEqual("NOT_VERIFIED", proof["visual_acceptance"])

    def test_real_saved_profile_caps_are_preserved_by_runtime_preparation(self):
        # Structural owned-file authority only: no SDK process, provider call,
        # native containment receipt or visual acceptance is fabricated.
        (self.root / "greet.py").write_text('print("operator supplied source")\n')
        snapshot_body = {"head": "owned-profile-fixture", "files": {"greet.py": util.file_hash(self.root / "greet.py")}}
        snapshot = {**snapshot_body, "revision": util.digest(snapshot_body)}
        exports = self.root / ".autocode" / "design-inputs" / "owned"
        exports.mkdir(parents=True)
        png(exports / "reference.png", 2, 1)
        (exports / "context.json").write_text('{"owned_fixture":true}')
        case = {
            "id": "one",
            "file_key": "Fixture",
            "node_id": "1:2",
            "state": "ready",
            "route": "/one",
            "implementation_paths": ["greet.py"],
            "viewport": {"width": 2, "height": 1, "device_scale_factor": 1},
            "export_scale": 1,
            "artifacts": {
                kind: {"path": name, "sha256": util.file_hash(exports / name)}
                for kind, name in (("screenshot", "reference.png"), ("design_context", "context.json"))
            },
        }
        manifest = {"version": 1, "files": [{"key": "Fixture", "nodes": ["1:2"]}], "cases": [case]}
        body = goal_fixtures.body()
        initial = {
            "kind": "validate",
            "objective": "Validate supplied source",
            "affected_paths": ["greet.py"],
            "milestone_id": "M1",
            "requirements": body["required_behaviors"],
            "acceptance_criteria": ["C1"],
            "validation_plan": ["Inspect supplied rendered state"],
        }
        body["initial_task"] = initial
        self.state["goal_contract"]["body"] = body
        self.state.update(
            current_task={**deepcopy(initial), "id": "T1", "criterion_ids": ["C1"]},
            acceptance_criteria=deepcopy(body["acceptance_criteria"]),
            stages=[],
        )
        self.state["settings"]["design_manifest"] = {
            "root": str(exports),
            "body": manifest,
            "manifest_hash": util.digest(manifest),
        }
        with patch.object(util, "snapshot", return_value=snapshot):
            make_capture(self.root, util.digest(manifest), case)
            for cap in (1, profile.MAX_REQUESTS):
                with self.subTest(saved_cap=cap):
                    self.declaration["max_requests"] = cap
                    self.approve(
                        constraints=[
                            profile.MARKER + json.dumps(self.declaration),
                            'VISUAL_CASE_CRITERIA={"one":["C1"]}',
                        ]
                    )
                    before = deepcopy((self.state, self.worker))
                    context, command, environment, _ = visual.prepare(
                        self.state,
                        "tester",
                        self.root,
                        self.run,
                        self.run / ("validator-" + str(cap)),
                        self.base,
                        self.worker["environment"],
                        "Inspect the supplied source",
                        current_snapshot=snapshot,
                        launch_authority=profile.authority(self.state, self.worker, self.root, self.run),
                    )
                    self.assertEqual("READY", context["status"], context)
                    self.assertEqual(before, (self.state, self.worker))
                    self.assertEqual(cap, context["audit_options"]["max_requests"])
                    self.assertEqual(cap, json.loads(environment["AUTOCODE_IMAGE_AUDIT"])["max_requests"])
                    self.assertEqual(
                        self.permissions,
                        json.loads(environment["OPENCODE_CONFIG_CONTENT"])["agent"]["autocode_tester"]["permission"],
                    )
                    visual.verify_prelaunch(
                        context,
                        self.state,
                        run_dir=self.run,
                        current_snapshot=snapshot,
                        command=command,
                        env=environment,
                    )
                    self.assertFalse(visual.completion_allowed(self.state, current_snapshot=snapshot))
                    self.assertFalse(Path(context["audit_path"]).exists())

    def production_client(self):
        script = r"""
import hashlib, json, os, pathlib, subprocess, sys
args = sys.argv[1:]
if args == ['--version']:
    print('1.18.33')
elif args[:2] == ['debug', 'agent']:
    config = json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])
    permission = config['agent'][args[2]]['permission']
    rules = [
        {'permission': 'bash', 'pattern': '*', 'action': 'allow'}]
    for name, value in permission.items():
        for pattern, action in (value.items() if isinstance(value, dict) else [('*', value)]):
            rules.append({'permission': name, 'pattern': pattern, 'action': action})
    if '--tool' not in args:
        print(json.dumps({'permission': rules, 'tools': {'bash': True, 'read': False, 'edit': False}}))
    else:
        assert args[args.index('--tool') + 1] == 'bash'
        params = json.loads(args[args.index('--params') + 1])
        actual = subprocess.run([os.environ['SHELL'], '-c', params['command']],
                                cwd=params['workdir'], capture_output=True, text=True, timeout=10)
        print(json.dumps({'input': params, 'result': {'metadata': {'exit': actual.returncode},
                                                    'output': actual.stdout + actual.stderr}}))
elif args and args[0] == 'run':
    # No SDK imports, endpoint or model call. Observe only the actual child config.
    config = json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])
    plugins = config['plugin']
    assert len(plugins) == 2 and all(uri.startswith('file://') for uri in plugins)
    from urllib.parse import unquote, urlparse
    paths = [pathlib.Path(unquote(urlparse(uri).path)) for uri in plugins]
    assert all(path.stat().st_mode & 0o222 == 0 for path in paths)
    print(json.dumps({'test_only_launch_probe': True, 'plugins': plugins,
        'hashes': [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths],
        'model': args[args.index('--model') + 1], 'effort': args[args.index('--variant') + 1],
        'audit_cap': json.loads(os.environ['AUTOCODE_IMAGE_AUDIT'])['max_requests']}))
else:
    raise SystemExit('The offline fixture refuses unsupported provider operations')
"""
        self.executable.write_text("#!" + sys.executable + "\n" + script)
        self.executable.chmod(0o700)

    def test_owned_client_keeps_native_defaults_before_explicit_shell_restrictions(self):
        import fnmatch

        self.production_client()
        cases = (
            ({}, {"echo hello": "allow"}),
            ({"bash": {"git push *": "deny"}}, {"echo hello": "allow", "git push origin": "deny"}),
            ({"bash": {"*": "deny", "echo safe": "allow"}}, {"echo safe": "allow", "echo other": "deny"}),
            ({"bash": {"echo *": "ask"}}, {"echo hello": "ask", "git status": "allow"}),
            ({"*": "deny", "bash": {"echo safe": "allow"}}, {"echo safe": "allow", "git status": "deny"}),
        )
        for permission, expected in cases:
            with self.subTest(permission=permission):
                config = {"agent": {"fixture": {"permission": permission}}}
                result = subprocess.run(
                    [sys.executable, str(self.executable), "debug", "agent", "fixture"],
                    env={**os.environ, "OPENCODE_CONFIG_CONTENT": json.dumps(config)},
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=True,
                )
                rules = json.loads(result.stdout)["permission"]
                for command, wanted in expected.items():
                    effective = None
                    for rule in rules:
                        if rule["permission"] in ("bash", "*") and fnmatch.fnmatchcase(command, rule["pattern"]):
                            effective = rule["action"]
                    self.assertEqual(wanted, effective, (command, rules))

    def test_real_production_worker_preserves_activity_and_image_order_at_dispatch(self):
        import autocode_tool_containment as containment

        if os.uname().sysname != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            self.skipTest("Production read-only containment requires real macOS Seatbelt")
        if problem := containment.sandbox_problem():
            self.skipTest(problem)
        # The owned executable only implements version/debug and a launch probe.
        # The actual adapter, worker builder, kernel policy and visual authority
        # run unchanged. This is not native SDK or model/image acceptance proof.
        self.production_client()
        clean = {
            "PATH": str(self.executable.parent) + ":/usr/bin:/bin",
            "HOME": str(self.root / ".autocode" / "production-home"),
            "XDG_CONFIG_HOME": str(self.root / ".autocode" / "production-config"),
            "XDG_DATA_HOME": str(self.root / ".autocode" / "production-data"),
        }
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, env=clean)
        (self.root / "greet.py").write_text('print("operator supplied source")\n')
        subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "add", "greet.py"],
            cwd=self.root,
            check=True,
            env=clean,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "Owned fixture",
            ],
            cwd=self.root,
            check=True,
            env=clean,
        )
        identity = opencode.local_settings(self.root, env=clean)
        self.assertEqual(
            {str(self.activity): util.file_hash(self.activity)},
            {key: value for key, value in identity["config_hashes"].items() if value is not None},
        )
        self.state["settings"]["transport_identity"] = identity
        self.declaration.update(
            transport_identity_sha256=util.digest(identity), executable_sha256=util.file_hash(self.executable)
        )
        with patch.dict(os.environ, clean, clear=True):
            command, environment, _, worker = provider_launch.prepare(
                engine="opencode",
                adapter=opencode,
                role="tester",
                route_role="tester",
                workspace=self.root,
                run_dir=self.run,
                session=None,
                model="openai/gpt-6-sol",
                effort="high",
                allow_write=False,
                planning=False,
                report=self.run / "validator.json",
                schema=self.run / "schema.json",
                prompt_file=self.run / "prompt.txt",
                sandbox="read-only",
                transport_args=[],
                chatgpt=False,
                provider="opencode",
            )
        original = deepcopy((command, environment, worker))
        self.assertEqual([self.activity.as_uri()], json.loads(environment["OPENCODE_CONFIG_CONTENT"])["plugin"])
        provider_launch.verify_containment(worker)
        self.assertFalse(worker["tool_containment"]["allow_write"])
        exports = self.root / ".autocode" / "design-inputs" / "owned-production"
        exports.mkdir(parents=True)
        png(exports / "reference.png", 2, 1)
        (exports / "context.json").write_text('{"owned_fixture":true}')
        case = {
            "id": "one",
            "file_key": "Fixture",
            "node_id": "1:2",
            "state": "ready",
            "route": "/one",
            "implementation_paths": ["greet.py"],
            "viewport": {"width": 2, "height": 1, "device_scale_factor": 1},
            "export_scale": 1,
            "artifacts": {
                kind: {"path": name, "sha256": util.file_hash(exports / name)}
                for kind, name in (("screenshot", "reference.png"), ("design_context", "context.json"))
            },
        }
        manifest = {"version": 1, "files": [{"key": "Fixture", "nodes": ["1:2"]}], "cases": [case]}
        body = goal_fixtures.body()
        initial = {
            "kind": "validate",
            "objective": "Validate supplied source",
            "affected_paths": ["greet.py"],
            "milestone_id": "M1",
            "requirements": body["required_behaviors"],
            "acceptance_criteria": ["C1"],
            "validation_plan": ["Inspect supplied rendered state"],
        }
        body["initial_task"] = initial
        self.state["goal_contract"]["body"] = body
        self.state.update(
            current_task={**deepcopy(initial), "id": "T1", "criterion_ids": ["C1"]},
            acceptance_criteria=deepcopy(body["acceptance_criteria"]),
            stages=[],
        )
        self.state["settings"]["design_manifest"] = {
            "root": str(exports),
            "body": manifest,
            "manifest_hash": util.digest(manifest),
        }
        self.approve(constraints=[profile.MARKER + json.dumps(self.declaration), 'VISUAL_CASE_CRITERIA={"one":["C1"]}'])
        make_capture(self.root, util.digest(manifest), case)
        snapshot = util.snapshot(self.root)
        context, actual_command, actual_env, _ = visual.prepare(
            self.state,
            "tester",
            self.root,
            self.run,
            self.run / "production-validator",
            command,
            environment,
            "Inspect the supplied source",
            current_snapshot=snapshot,
            launch_authority=profile.authority(self.state, worker, self.root, self.run),
        )
        self.assertEqual("READY", context["status"], context)
        self.assertEqual(original, (command, environment, worker))
        visual.verify_prelaunch(
            context, self.state, run_dir=self.run, current_snapshot=snapshot, command=actual_command, env=actual_env
        )
        dispatched = subprocess.run(
            actual_command, cwd=self.root, env=actual_env, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(0, dispatched.returncode, dispatched.stderr)
        probe = json.loads(dispatched.stdout)
        self.assertTrue(probe["test_only_launch_probe"])
        staged = Path(context["plugin_path"]).parent / "activity.mjs"
        self.assertEqual([staged.as_uri(), Path(context["plugin_path"]).as_uri()], probe["plugins"])
        self.assertEqual([util.file_hash(self.activity), context["plugin_sha256"]], probe["hashes"])
        self.assertEqual(("openai/gpt-6-sol", "high", 2), (probe["model"], probe["effort"], probe["audit_cap"]))
        self.assertFalse(visual.completion_allowed(self.state, current_snapshot=snapshot))
        self.assertFalse(Path(context["audit_path"]).exists())
        staged.chmod(0o600)
        staged.write_text("// changed staged activity")
        with self.assertRaisesRegex(util.Paused, "Sealed visual evidence changed"):
            visual.verify_prelaunch(
                context, self.state, run_dir=self.run, current_snapshot=snapshot, command=actual_command, env=actual_env
            )

    def test_changed_bundled_activity_is_refused_before_staging(self):
        # Change a test-owned installed runtime copy, never the shared source.
        runtime = self.root / ".autocode" / "owned-runtime"
        (runtime / "providers").mkdir(parents=True)
        copied_profile = runtime / "autocode_visual_profile.py"
        copied_profile.write_bytes(Path(profile.__file__).read_bytes())
        (runtime / "autocode_image_delivery.mjs").write_bytes(
            Path(profile.__file__).with_name("autocode_image_delivery.mjs").read_bytes()
        )
        activity = runtime / "providers" / "opencode_activity.mjs"
        activity.write_bytes(self.activity.read_bytes())
        identity = self.state["settings"]["transport_identity"]
        del identity["config_hashes"][str(self.activity)]
        identity["config_hashes"][str(activity)] = util.file_hash(activity)
        self.declaration["transport_identity_sha256"] = util.digest(identity)
        self.approve()
        self.worker["environment"]["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            {**self.config, "plugin": [activity.as_uri()]}
        )
        self.env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            {**self.config, "plugin": [activity.as_uri(), self.plugin.as_uri()]}
        )
        activity.write_text("// substituted activity implementation\n")
        with (
            patch.object(profile, "__file__", str(copied_profile)),
            self.assertRaisesRegex(ValueError, "Bundled activity plugin changed"),
        ):
            self.launch()
        self.assertFalse((self.directory / "home").exists())

    def test_public_cli_pinned_sol_route_reaches_visual_profile(self):
        # Public configuration/status only; this client refuses any model launch.
        self.executable.write_text(
            "#!"
            + sys.executable
            + "\n"
            + """import sys
args = sys.argv[1:]
if args == ['--version']:
    print('1.18.33')
elif args == ['models']:
    print('openai/gpt-6-sol\\nopenai/gpt-6-astra\\nzai-coding-plan/glm-5.3')
elif args == ['auth', 'list']:
    print('● OpenAI oauth')
else:
    raise SystemExit('Configuration fixture refuses provider execution')
"""
        )
        clean = {
            "PATH": str(self.executable.parent) + ":/usr/bin:/bin",
            "HOME": str(self.root / ".autocode" / "cli-home"),
            "XDG_CONFIG_HOME": str(self.root / ".autocode" / "cli-config"),
            "XDG_DATA_HOME": str(self.root / ".autocode" / "cli-data"),
            "AUTOCODE_HOME": str(self.root / ".autocode" / "cli-registry"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, env=clean)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--allow-empty",
                "-qm",
                "Owned fixture",
            ],
            cwd=self.root,
            check=True,
            env=clean,
        )
        repository = Path(profile.__file__).resolve().parents[1]
        # The public CLI run supervises real host processes, so it sees the real platform.
        with patch.dict(os.environ, clean, clear=True), patch.object(sys, "platform", self.host_platform):
            run = TaskRun.start(
                self.root,
                "Validate operator supplied source",
                command=(sys.executable, str(repository / "tools" / "autocode.py")),
                options=(
                    "--engine",
                    "opencode",
                    "--provider",
                    "opencode",
                    "--workflow",
                    "build",
                    "--tester-model",
                    "openai/gpt-6-sol",
                    "--tester-reasoning-effort",
                    "high",
                    "--pin-model-role",
                    "tester",
                    # Configuration/status only: the fixture client refuses every model launch.
                    "--allow-uncontained-tools",
                ),
                env=clean,
                timeout=30,
            )
            status = subprocess.run(
                [*run.command, "--workspace", str(self.root), "--run-dir", str(run.run_dir), "--status"],
                cwd=self.root,
                env=clean,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
        route = json.loads(status.stdout)["settings"]["roles"]["tester"]
        self.assertIs(route["model_pinned"], True)
        self.assertEqual(("openai/gpt-6-sol", "high"), (route["model"], route["reasoning_effort"]))
        self.state["settings"]["roles"]["tester"] = route
        self.declaration["executable_sha256"] = util.file_hash(self.executable)
        self.approve()
        result = self.launch()
        self.assertEqual(route, self.state["settings"]["roles"]["tester"])
        self.assertEqual("high", result["command"][result["command"].index("--variant") + 1])

    def test_pin_metadata_cannot_change_or_extend_the_approved_route(self):
        original = deepcopy(self.state["settings"]["roles"]["tester"])
        for change in (
            {"model_pinned": "true"},
            {"model_pinned": 1},
            {"model_pinned": None},
            {"model_pinned": True, "reasoning_effort": "max"},
            {"model_pinned": True, "model": "openai/another"},
            {"model_pinned": True, "custom_route": True},
        ):
            with self.subTest(change=change):
                self.state["settings"]["roles"]["tester"] = {**original, **change}
                with self.assertRaises(ValueError):
                    self.launch()
                self.assertFalse((self.directory / "home").exists())

    def test_arbitrary_inherited_plugins_and_changed_order_are_refused(self):
        untrusted = self.root / ".autocode" / "untrusted.mjs"
        untrusted.write_text("// arbitrary inherited plugin\n")
        for original, prepared in (
            (
                [untrusted.as_uri(), self.activity.as_uri()],
                [untrusted.as_uri(), self.activity.as_uri(), self.plugin.as_uri()],
            ),
            ([self.activity.as_uri()], [self.plugin.as_uri(), self.activity.as_uri()]),
            (
                [self.activity.as_uri(), self.activity.as_uri()],
                [self.activity.as_uri(), self.activity.as_uri(), self.plugin.as_uri()],
            ),
            ([], [self.plugin.as_uri()]),
        ):
            with self.subTest(original=original, prepared=prepared):
                self.worker["environment"]["OPENCODE_CONFIG_CONTENT"] = json.dumps({**self.config, "plugin": original})
                self.env["OPENCODE_CONFIG_CONTENT"] = json.dumps({**self.config, "plugin": prepared})
                with self.assertRaises(ValueError):
                    self.launch()
                self.assertFalse((self.directory / "home").exists())

    def test_profile_requires_unique_strict_json_and_operator_approval(self):
        for constraints in (
            [],
            [profile.MARKER + "{}"] * 2,
            [profile.MARKER + '{"version":1,"version":1}'],
            [profile.MARKER + '{"version":NaN}'],
            [profile.MARKER + "[]"],
            [profile.MARKER + json.dumps({**self.declaration, "provider": "custom"})],
        ):
            with self.subTest(constraints=constraints):
                self.approve(constraints=constraints)
                with self.assertRaises(ValueError):
                    self.launch()
        self.approve()
        self.state["user_events"] = []
        with self.assertRaisesRegex(ValueError, "operator contract approval"):
            self.launch()

    def test_profile_mutation_needs_new_approval_even_after_authority_creation(self):
        callback = profile.authority(self.state, self.worker, self.root, self.run)
        self.declaration["max_requests"] = 1
        self.state["goal_contract"]["body"]["constraints"] = [profile.MARKER + json.dumps(self.declaration)]
        with self.assertRaisesRegex(ValueError, "operator contract approval"):
            self.launch(callback)
        self.state["goal_contract"]["revision"] += 1
        self.approve()
        self.assertEqual(1, json.loads(self.launch(callback)["environment"]["AUTOCODE_IMAGE_AUDIT"])["max_requests"])

    def test_wrong_model_effort_provider_and_unapproved_request_caps(self):
        original = deepcopy(self.declaration)
        for key, value in (
            ("model", "openai/another"),
            ("reasoning_effort", "medium"),
            ("model", "custom/reviewer"),
            ("mode", "custom"),
            ("opencode_version", "1.18.34"),
            ("max_requests", 9),
            ("max_requests", 0),
            ("max_requests", -1),
            ("max_requests", True),
            ("max_requests", 1.5),
        ):
            with self.subTest(key=key, value=value):
                self.declaration = {**original, key: value}
                self.approve()
                with self.assertRaises(ValueError):
                    self.launch()

    def test_source_sdk_mutation_missing_bootstrap_and_writable_manifest_decline(self):
        path = self.sdk / "node_modules/@opencode-ai/plugin/dist/index.js"
        path.write_text("mutated dependency")
        with self.assertRaisesRegex(ValueError, "dependency bytes changed"):
            self.launch()
        self.manifest()
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.launch()
        self.declaration["sdk_manifest_sha256"] = util.file_hash(self.sdk / profile.MANIFEST)
        self.approve()
        (self.sdk / profile.MANIFEST).chmod(0o600)
        with self.assertRaisesRegex(ValueError, "read-only prebootstrap"):
            self.launch()
        (self.sdk / profile.MANIFEST).unlink()
        with self.assertRaisesRegex(ValueError, "read-only prebootstrap"):
            self.launch()

    def test_reapproved_sdk_contents_are_copied_without_refreshing_old_authority(self):
        path = self.sdk / "node_modules/@opencode-ai/plugin/dist/index.js"
        path.write_text("// explicitly approved replacement structural fixture\n")
        self.manifest()
        with self.assertRaisesRegex(ValueError, "manifest changed"):
            self.launch()
        self.declaration["sdk_manifest_sha256"] = util.file_hash(self.sdk / profile.MANIFEST)
        self.state["goal_contract"]["revision"] += 1
        self.approve()
        result = self.launch()
        copied = self.directory / "config/opencode/node_modules/@opencode-ai/plugin/dist/index.js"
        self.assertEqual(util.file_hash(path), result["evidence_hashes"][str(copied)])

    def test_unpinned_or_wrong_dependency_lock_declines_even_with_fresh_manifest(self):
        package = self.sdk / "package.json"
        package.write_text('{"dependencies":{"@opencode-ai/plugin":"^1.18.33"}}')
        self.manifest()
        self.declaration["sdk_manifest_sha256"] = util.file_hash(self.sdk / profile.MANIFEST)
        self.approve()
        with self.assertRaisesRegex(ValueError, "pin exactly"):
            self.launch()

    def test_sdk_is_owned_and_does_not_follow_external_or_credential_links(self):
        self.declaration["sdk_path"] = "/external/sdk"
        self.approve()
        with self.assertRaisesRegex(ValueError, "workspace-owned"):
            self.launch()
        self.declaration["sdk_path"] = ".autocode/linked-sdk"
        (self.root / self.declaration["sdk_path"]).symlink_to(self.sdk, target_is_directory=True)
        self.approve()
        with self.assertRaisesRegex(ValueError, "symlinked"):
            self.launch()
        self.declaration["sdk_path"] = ".autocode/visual-sdk"
        self.approve()
        path = self.sdk / "node_modules/@opencode-ai/plugin/dist/index.js"
        path.unlink()
        path.symlink_to(self.executable)
        with self.assertRaisesRegex(ValueError, "escapes"):
            self.launch()

    def test_unpinned_dependency_and_auth_named_file_rejected_before_read(self):
        path = self.sdk / "node_modules/auth.json"
        path.write_text("DO NOT READ")
        read_bytes = Path.read_bytes

        def no_auth(candidate):
            self.assertNotEqual(path, candidate)
            return read_bytes(candidate)

        with patch.object(Path, "read_bytes", no_auth), self.assertRaisesRegex(ValueError, "credential/config"):
            self.launch()
        path.unlink()
        (self.sdk / "node_modules/unpinned.js").write_text("unpinned")
        with self.assertRaisesRegex(ValueError, "Unpinned SDK"):
            self.launch()

    def test_custom_configs_credentials_and_tools_decline_without_reading_them(self):
        original = deepcopy(self.env)
        for key, value in (
            ("OPENAI_API_KEY", "secret"),
            ("OPENAI_BASE_URL", "https://custom.invalid"),
            ("OPENCODE_CONFIG", "/external/config.json"),
            ("OPENCODE_CONFIG_DIR", "/external"),
            ("OPENCODE_PERMISSION", '{"*":"allow"}'),
        ):
            with self.subTest(key=key):
                self.env = {**original, key: value}
                with self.assertRaises(ValueError):
                    self.launch()
        self.env = original
        for addition in (
            {"provider": {"openai": {"options": {"apiKey": "secret"}}}},
            {"mcp": {}},
            {"tools": {"edit": True}},
        ):
            with self.subTest(addition=addition):
                self.env["OPENCODE_CONFIG_CONTENT"] = json.dumps({**self.config, **addition})
                with self.assertRaises(ValueError):
                    self.launch()

    def test_saved_external_config_or_settings_auth_fields_are_unsupported(self):
        self.state["settings"]["roles"]["tester"]["apiKey"] = "secret"
        with self.assertRaisesRegex(ValueError, "Credential/endpoint"):
            self.launch()
        del self.state["settings"]["roles"]["tester"]["apiKey"]
        identity = self.state["settings"]["transport_identity"]
        identity["config_hashes"]["/do-not-open/global.json"] = "c" * 64
        self.declaration["transport_identity_sha256"] = util.digest(identity)
        self.approve()
        with self.assertRaisesRegex(ValueError, "custom/global configuration"):
            self.launch()

    def test_actual_command_is_fresh_exact_route_and_owned_attachments(self):
        original = self.command[:]
        for suffix in (["--session", "old"], ["--model", "openai/other"], ["--agent", "other"], ["--auto"]):
            with self.subTest(suffix=suffix):
                self.command = [*self.base, *suffix, *original[len(self.base) :]]
                with self.assertRaises(ValueError):
                    self.launch()
        self.command = original
        self.executable.write_text("#!/bin/sh\nexit 0\n")
        with self.assertRaisesRegex(ValueError, "executable changed"):
            self.launch()

    def test_image_and_audit_caps_are_checked_before_creating_private_config(self):
        audit = json.loads(self.env["AUTOCODE_IMAGE_AUDIT"])
        for cap in (3, 9, 0, True):
            with self.subTest(cap=cap):
                self.env["AUTOCODE_IMAGE_AUDIT"] = json.dumps({**audit, "max_requests": cap})
                with self.assertRaisesRegex(ValueError, "cap exceeds"):
                    self.launch()
                self.assertFalse((self.directory / "home").exists())
        self.env["AUTOCODE_IMAGE_AUDIT"] = json.dumps(audit)
        self.images[0]["width"] = 3
        with self.assertRaisesRegex(ValueError, "no-transform bounds"):
            self.launch()

    def test_contained_denies_cannot_be_replaced_by_mutated_stage_configuration(self):
        changed = deepcopy(self.config)
        changed["agent"]["autocode_tester"]["permission"]["bash"] = {"*": "allow"}
        self.env["OPENCODE_CONFIG_CONTENT"] = json.dumps(changed)
        with self.assertRaisesRegex(ValueError, "differs from the actual contained worker"):
            self.launch()

    def test_approved_cap_replaces_the_unqualified_runtime_default(self):
        audit = json.loads(self.env["AUTOCODE_IMAGE_AUDIT"])
        self.env["AUTOCODE_IMAGE_AUDIT"] = json.dumps({**audit, "max_requests": 1})
        result = self.launch()
        self.assertEqual(2, json.loads(result["environment"]["AUTOCODE_IMAGE_AUDIT"])["max_requests"])

    def test_prepared_cap_stops_helper_before_second_fetch_without_network(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is unavailable; no install is performed")
        self.declaration["max_requests"] = 1
        self.approve()
        result = self.launch()
        script = """
globalThis.fetch = async () => {
  process.stdout.write('stub-fetch\\n');
  return new Response('{}', {status: 503});
};
const plugin = (await import(process.argv[1])).default;
const hooks = await plugin();
const output = {headers: {}};
await hooks['chat.headers']({sessionID: 'structural-session', message: {id: 'structural-user'},
  agent: 'autocode_tester', model: {providerID: 'openai', id: 'gpt-6-sol',
  capabilities: {input: {image: true}}}}, output);
for (let i = 0; i < 2; i++) {
  await fetch('https://not-contacted.invalid/responses', {method: 'POST', headers: output.headers,
    body: JSON.stringify({model: 'gpt-6-sol', input: []})});
}
"""
        completed = subprocess.run(
            [node, "--input-type=module", "-e", script, self.plugin.as_uri()],
            cwd=self.root,
            env=result["environment"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(77, completed.returncode, completed.stderr)
        self.assertEqual("stub-fetch\n", completed.stdout)
        audit = [json.loads(line) for line in (self.directory / "delivery.jsonl").read_text().splitlines()]
        denied = [row for row in audit if row["type"] == "request_denied"]
        self.assertEqual(1, len(denied))
        self.assertEqual("max_requests_exhausted", denied[0]["reason"])
        self.assertEqual(1, denied[0]["admitted_requests"])

    def test_actual_prebootstrapped_sdk_if_available(self):
        source = Path(__file__).resolve().parents[1] / ".scenario-runs/visual-delivery-capped-v2/config/opencode"
        if not (source / "package-lock.json").is_file():
            self.skipTest("Local prebootstrapped native SDK fixture is not available; no install is performed")
        shutil.rmtree(self.sdk)
        self.sdk.mkdir()
        # Only known nonsecret package roots; never copy probe data/HOME/auth.
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(source / name, self.sdk / name)
        shutil.copytree(source / "node_modules", self.sdk / "node_modules", symlinks=True)
        self.manifest()
        self.declaration["sdk_manifest_sha256"] = util.file_hash(self.sdk / profile.MANIFEST)
        self.approve()
        result = self.launch()
        self.assertGreater(len(result["evidence_hashes"]), 100)
        self.assertEqual(
            self.declaration["sdk_manifest_sha256"],
            util.file_hash(self.directory / "config/opencode" / profile.MANIFEST),
        )
        self.assertFalse(any(path.is_symlink() for path in (self.directory / "config/opencode").rglob("*")))


if __name__ == "__main__":
    unittest.main()
