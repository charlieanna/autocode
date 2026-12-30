"""Kilo's whole-client Seatbelt policy and the verification copy it must keep from being written (#3812)."""

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autocode_kilo_isolation as isolation
import autocode_tool_containment as containment
import autocode_util as util
import autocode_verification_copy as copies

SEATBELT_PROBLEM = containment.sandbox_problem() if sys.platform == "darwin" else f"not macOS ({sys.platform})"
SEATBELT = SEATBELT_PROBLEM is None


class ClientPolicyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.target = self.root / ".autocode/runs/fake/native-kilo-owned"
        self.target.mkdir(parents=True)
        self.control = self.root / ".autocode/tool-containment-owned"
        self.scratch = self.control / "scratch"
        self.tree = self.scratch / "verification"
        (self.tree / "src").mkdir(parents=True)
        self.source = self.tree / "src/input.py"
        self.source.write_bytes(b"protected copied source\n")
        self.grant = '(allow file-write* (subpath "' + str(self.scratch) + '"))'

    def boundary(self, **manifest):
        value = {
            "version": 1,
            "workspace": str(self.root),
            "tree": str(self.tree),
            "files": {"src/input.py": util.file_hash(self.source)},
            "directories": ["src"],
            **manifest,
        }
        path = self.control / "verification-copy.json"
        path.write_text(json.dumps(value))
        return {
            "workspace": str(self.root),
            "profile": str(self.control / "policy.sb"),
            "scratch": str(self.scratch),
            "verification_copy": str(path),
            "verification_copy_sha256": util.file_hash(path),
        }

    def policy(self, boundary):
        environment = {}
        if not (self.scratch / "kilo-runtime").exists():
            isolation._relocate_client_runtime(boundary, environment)
        else:
            for key, name in isolation.MUTABLE_DIRECTORIES.items():
                environment[key] = str(self.scratch / "kilo-runtime" / name)
        request = {"read_roots": [], "protected_paths": []}
        return isolation.whole_client_policy(
            self.root, self.target, boundary, request, environment, str(self.root / "source.sock")
        )

    def literal(self, path):
        return '(deny file-write* (literal "' + str(path) + '"))'

    def test_a_sealed_copy_is_denied_by_one_rule_written_after_the_scratch_grant(self):
        boundary = self.boundary(seal=copies.SEAL)
        lines = self.policy(boundary).splitlines()
        rule = containment.sealed_rule(self.tree)
        self.assertEqual([self.literal(self.tree), rule], isolation._verification_denials(boundary))
        # Seatbelt takes the last matching rule and the copy lives in the granted scratch, so a denial
        # written before the grant is undone by it.
        self.assertEqual(1, lines.count(self.grant))
        for denial in (self.literal(self.tree), rule):
            self.assertEqual(1, lines.count(denial))
            self.assertGreater(lines.index(denial), lines.index(self.grant))
        # One rule for the whole copy: no line names a path inside it.
        self.assertEqual([], [line for line in lines if str(self.tree) + "/" in line])
        self.assertTrue(isolation._verification_inputs_denied("\n".join(lines), boundary))

    def test_an_unsealed_copy_keeps_a_denial_for_each_path_after_the_scratch_grant(self):
        boundary = self.boundary()
        lines = self.policy(boundary).splitlines()
        expected = [self.literal(path) for path in (self.tree, self.tree / "src", self.source)]
        self.assertEqual(expected, isolation._verification_denials(boundary))
        for denial in expected:
            self.assertGreater(lines.index(denial), lines.index(self.grant))
        self.assertNotIn("file-mode", "\n".join(lines))

    def test_a_policy_whose_denials_precede_the_grant_or_are_missing_is_refused(self):
        boundary = self.boundary(seal=copies.SEAL)
        text = self.policy(boundary)
        rule = containment.sealed_rule(self.tree)
        moved = [line for line in text.splitlines() if line != rule]
        moved.insert(moved.index(self.grant), rule)
        for name, weakened in {
            "the rule before the grant": "\n".join(moved),
            "the rule missing": text.replace(rule + "\n", ""),
            "a later grant over the scratch": text + self.grant + "\n",
        }.items():
            with self.subTest(name):
                self.assertFalse(isolation._verification_inputs_denied(weakened, boundary))
        self.assertTrue(isolation._verification_inputs_denied(text, boundary))

    def test_the_run_denial_leaves_the_handoffs_context_artifacts_readable(self):
        # #3907: a reviewer's handoff names a context artifact in its run and tells it to read it;
        # the client policy denies the rest of .autocode, sibling runs and this run's state included.
        lines = self.policy(self.boundary()).splitlines()
        run = self.target.parent
        denials = [line for line in lines if line.startswith('(deny file-read* (require-all (subpath "')]
        self.assertEqual(1, len(denials))
        self.assertTrue(
            denials[0].startswith('(deny file-read* (require-all (subpath "' + str(self.root / ".autocode"))
        )
        exceptions = ['(require-not (subpath "' + str(path) + '"))' for path in (self.target, self.control)]
        self.assertIn('(require-not (subpath "' + str(run / "context") + '"))', denials[0])
        for exception in exceptions:
            self.assertIn(exception, denials[0])
        # Nothing else in the run, nor the run itself, is excepted.
        self.assertEqual(3, denials[0].count("(require-not"))
        self.assertNotIn('(subpath "' + str(run) + '"))', denials[0])

    def test_a_manifest_with_another_seal_is_refused(self):
        boundary = self.boundary(seal="unknown")
        with self.assertRaisesRegex(ValueError, "verification copy seal changed"):
            isolation._verification_denials(boundary)

    def test_verification_shell_and_kilo_share_only_the_private_socket_directory(self):
        boundary = self.boundary(seal=copies.SEAL)
        rules = containment.verification_socket_rules(self.scratch)
        self.assertIn(rules, self.policy(boundary))
        del boundary["verification_copy"], boundary["verification_copy_sha256"]
        self.assertNotIn(rules, self.policy(boundary))

    def test_a_boundary_without_a_copy_adds_no_denial(self):
        boundary = self.boundary()
        del boundary["verification_copy"], boundary["verification_copy_sha256"]
        self.assertEqual([], isolation._verification_denials(boundary))
        self.assertEqual([], isolation._verification_protected_paths(boundary))

    def test_native_configuration_uses_discovered_roots_and_links(self):
        owner = isolation.KiloRoleIsolation.__new__(isolation.KiloRoleIsolation)
        owner._root = self.root
        owner._prepared = {"target": self.target}
        request = {"read_roots": ["/existing"], "protected_paths": [], "tool_commands": ["python -V"]}
        selected = {
            "read_roots": ["/runtime"],
            "links": [["/alias", "/runtime"]],
            "probes": ["python -V"],
            "environment": {"RUSTUP_HOME": "/rustup"},
            "tool_aliases": [{"index": 0, "path": "/bin", "proxy": "/proxy", "names": ["rustc"]}],
        }
        with (
            patch.object(isolation.toolchain, "discover", return_value=selected) as discover,
            patch.object(containment, "prepare", side_effect=RuntimeError("observed")) as prepare,
            self.assertRaisesRegex(RuntimeError, "observed"),
        ):
            owner._configure([], {"PATH": "/bin"}, request)
        discover.assert_called_once_with(self.root, ["python -V"], {"PATH": "/bin"})
        self.assertEqual(["/existing", "/runtime"], prepare.call_args.kwargs["read_roots"])
        self.assertEqual(selected["links"], prepare.call_args.kwargs["links"])
        self.assertEqual(selected, prepare.call_args.kwargs["tool_setup"])
        self.assertEqual(["/existing"], request["read_roots"])

    def test_native_client_receives_the_same_discovered_roots_as_the_shell(self):
        owner = isolation.KiloRoleIsolation.__new__(isolation.KiloRoleIsolation)
        owner._root = self.root
        owner._prepared = {
            "target": self.target,
            "agent": "fixture",
            "files": {},
            "prompt_file": None,
            "os_readonly_inputs": (),
        }
        owner._source = SimpleNamespace(socket_path=self.root / "source.sock")
        owner._image_preparation = None
        shell = self.control / "shell"
        shell.write_text("fixture")
        fake_boundary = {"shell": str(shell), "profile": str(self.control / "policy.sb")}
        selected = {"read_roots": ["/runtime"], "links": [["/alias", "/runtime"]], "probes": ["python -V"]}
        request = {"read_roots": ["/existing"], "protected_paths": []}
        child = {"PATH": "/bin", isolation.CONFIG: json.dumps({"agent": {"fixture": {}}})}
        with (
            patch.object(isolation.toolchain, "discover", return_value=selected),
            patch.object(containment, "prepare", return_value=fake_boundary) as prepare,
            patch.object(isolation, "_relocate_client_runtime", return_value=self.scratch),
            patch.object(owner, "_prepare_derivation_policy"),
            patch.object(isolation, "_inherited_shell_body", return_value=b"fixture"),
            patch.object(isolation, "_write"),
            patch.object(isolation, "whole_client_policy", side_effect=RuntimeError("observed")) as client,
            self.assertRaisesRegex(RuntimeError, "observed"),
        ):
            owner._configure([], child, request)
        client_request = client.call_args.args[3]
        self.assertEqual(prepare.call_args.kwargs["read_roots"], client_request["read_roots"])
        self.assertEqual(selected["links"], client_request["runtime_links"])

    def test_failed_native_toolchain_probe_stops_before_client_conformance(self):
        owner = isolation.KiloRoleIsolation.__new__(isolation.KiloRoleIsolation)
        owner._root = self.root
        owner._prepared = {
            "target": self.target,
            "agent": "fixture",
            "files": {},
            "prompt_file": None,
            "os_readonly_inputs": (),
        }
        owner._source = SimpleNamespace(socket_path=self.root / "source.sock")
        owner._image_preparation = None
        shell = self.control / "shell"
        shell.write_text("fixture")
        fake_boundary = {"shell": str(shell), "profile": str(self.control / "policy.sb"), "scratch": str(self.scratch)}
        selected = {"read_roots": ["/runtime"], "links": [], "probes": ["python -V"]}
        request = {"read_roots": [], "protected_paths": []}
        child = {"PATH": "/bin", isolation.CONFIG: json.dumps({"agent": {"fixture": {}}})}
        response = json.dumps({"permission": {}, "result": {"metadata": {"exit": 0}}}).encode()

        def run(argv, **_kwargs):
            return isolation.rules.VERSION.encode() if argv[-1] == "--version" else response

        with (
            patch.object(isolation.sys, "platform", "linux"),
            patch.object(isolation.toolchain, "discover", return_value=selected),
            patch.object(containment, "prepare", return_value=fake_boundary),
            patch.object(isolation, "_relocate_client_runtime", return_value=self.scratch),
            patch.object(owner, "_prepare_derivation_policy"),
            patch.object(isolation, "_inherited_shell_body", return_value=b"fixture"),
            patch.object(isolation, "_write"),
            patch.object(isolation, "whole_client_policy", return_value="fixture"),
            patch.object(isolation.linux_boundary, "policy", return_value={}),
            patch.object(isolation.linux_boundary, "write", return_value=self.control / "filter"),
            patch.object(isolation.linux_boundary, "prefix", return_value=[]),
            patch.object(isolation.util, "file_hash", return_value="fixture-hash"),
            patch.object(isolation, "_run", side_effect=run),
            patch.object(containment, "shell_permissions", return_value={"bash": {"*": "allow"}}),
            patch.object(owner, "_observe", return_value={}),
            patch.object(containment, "_check_kernel_receipt", return_value={}),
            patch.object(containment, "_toolchain_checks", side_effect=RuntimeError("probe failed")) as probes,
            patch.object(owner, "_client_probe") as client,
            self.assertRaisesRegex(RuntimeError, "probe failed"),
        ):
            owner._configure(["fixture-kilo"], child, request)
        self.assertEqual(selected["probes"], probes.call_args.args[2])
        client.assert_not_called()


def committed_project(case):
    parent = Path(__file__).resolve().parents[1] / ".autocode"
    parent.mkdir(exist_ok=True)
    directory = tempfile.TemporaryDirectory(prefix="kilo-isolation-tests-", dir=parent)
    case.addCleanup(directory.cleanup)
    root = Path(directory.name).resolve() / "project"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg/module.py").write_text("VALUE = 1\n")
    (root / "alias.py").symlink_to("pkg/module.py")
    git = ["/usr/bin/git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
    for arguments in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
        subprocess.run([*git, *arguments], check=True, capture_output=True)
    return root


@unittest.skipUnless(SEATBELT, f"requires real macOS Seatbelt enforcement: {SEATBELT_PROBLEM}")
class ClientPolicyKernelTests(unittest.TestCase):
    """What the kernel does under the client policy: Kilo's own Bash child runs under this profile alone."""

    def setUp(self):
        self.root = committed_project(self)
        roots = [Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()]
        environment = {**os.environ, "PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin"}
        request = {"read_roots": roots, "protected_paths": [], "runtime_links": []}
        if hasattr(isolation, "runtime_request"):
            request = isolation.runtime_request(self.root, request, environment)
        self.boundary = containment.prepare(
            self.root,
            read_roots=request["read_roots"],
            links=request["runtime_links"],
            environment=environment,
            verification_copy=True,
        )
        self.scratch = Path(self.boundary["scratch"])
        self.tree = self.scratch / "verification"
        target = self.root / ".autocode/runs/fake/native-kilo-owned"
        target.mkdir(parents=True)
        child = {}
        isolation._relocate_client_runtime(self.boundary, child)
        text = isolation.whole_client_policy(
            self.root, target, self.boundary, request, child, str(self.root / "source.sock")
        )
        self.profile = target / "client.sb"
        self.profile.write_text(text)

    def run_under_policy(self, command):
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-f", str(self.profile), "/bin/sh", "-c", command],
            cwd=self.tree,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_verification_child_socket_is_private_to_its_temporary_directory(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as directory, socket.socket(socket.AF_UNIX) as outside:
            address = str(Path(directory) / "other")
            outside.bind(address)
            outside.listen()
            program = """
import os, socket, sys, tempfile
path = tempfile.mkdtemp() + '/child'
with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
    server.bind(path)
    server.listen()
    client.connect(path)
    peer, _ = server.accept()
    peer.sendall(b'ok')
    assert client.recv(2) == b'ok'
os.symlink(sys.argv[1], path + '-link')
for family, endpoint, action in [
    (socket.AF_UNIX, sys.argv[1], 'connect'),
    (socket.AF_UNIX, path + '-link', 'connect'),
    (socket.AF_INET, ('127.0.0.1', 0), 'bind'),
]:
    with socket.socket(family) as s:
        try:
            getattr(s, action)(endpoint)
        except PermissionError:
            continue
        raise AssertionError(endpoint)
"""
            command = shlex.join([sys.executable, "-c", program, address])
            shell = Path(self.boundary["shell"])
            result = subprocess.run([shell, "-c", command], cwd=self.tree, capture_output=True, text=True, timeout=30)
            self.assertEqual(0, result.returncode, result.stderr)
            inherited = self.profile.parent / "inherited-shell"
            inherited.write_bytes(isolation._inherited_shell_body(shell.read_bytes(), self.boundary["profile"]))
            inherited.chmod(0o700)
            result = self.run_under_policy(shlex.join([str(inherited), "-c", command]))
            self.assertEqual(0, result.returncode, result.stderr)

    def test_python_can_load_its_runtime_dependencies_in_client_policy(self):
        result = self.run_under_policy(shlex.join([sys.executable, "-c", "import ssl; print('ready')"]))
        self.assertEqual((0, "ready\n"), (result.returncode, result.stdout), result.stderr)

    def test_the_client_policy_refuses_every_change_to_a_copied_input_and_allows_new_outputs(self):
        module, package, alias = self.tree / "pkg/module.py", self.tree / "pkg", self.tree / "alias.py"
        quoted = {name: shlex.quote(str(path)) for name, path in (("m", module), ("p", package), ("a", alias))}
        new = shlex.quote(str(self.tree / "pkg/new.py"))
        changes = [
            "echo changed >> " + quoted["m"],
            ": > " + quoted["m"],
            "mv " + quoted["m"] + " " + quoted["m"] + ".moved",
            "mv " + quoted["p"] + " " + quoted["p"] + ".moved",
            "mv " + quoted["a"] + " " + quoted["a"] + ".moved",
            "chmod 600 " + quoted["m"],
            "touch " + quoted["m"],
            "echo other > " + new + ".tmp && mv " + new + ".tmp " + quoted["m"],
            "mv " + shlex.quote(str(self.tree)) + " " + shlex.quote(str(self.scratch / "moved")),
        ]
        for command in changes:
            with self.subTest(command=command):
                result = self.run_under_policy(command)
                self.assertNotEqual(0, result.returncode, result.stdout)
                self.assertIn("Operation not permitted", result.stderr)
        self.assertEqual("VALUE = 1\n", module.read_text())
        self.assertEqual("pkg/module.py", os.readlink(alias))
        # The copy's manifest still describes it: nothing a capture reads has changed.
        copies.execution(self.boundary["verification_copy"], self.boundary["verification_copy_sha256"], self.root)
        # A check may still make, change and move its own outputs beside the sources.
        for command in (
            "echo built > " + new,
            "echo more >> " + new,
            "mv " + new + " " + new + ".renamed",
            "mkdir " + shlex.quote(str(self.tree / "build")),
            ": > " + shlex.quote(str(self.scratch / "note")),
        ):
            with self.subTest(command=command):
                result = self.run_under_policy(command)
                self.assertEqual(0, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main()


class KiloStageMarkerTests(unittest.TestCase):
    def assert_shell_marker(self, root, shell, expected):
        self.assertTrue(Path(shell).is_file(), shell)
        result = subprocess.run(
            [shell, "-c", 'printf %s "${AUTOCODE_STAGE-unset}"'],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(expected, result.stdout)

    def native_child(self, root, marker):
        class VersionObserved(Exception):
            pass

        owner = isolation.KiloRoleIsolation.__new__(isolation.KiloRoleIsolation)
        owner._root, owner._role = root, "tester"
        owner._prepared = owner._state = owner._identity = owner._source = owner._image_preparation = None
        owner._run = root / ".autocode/runs/fixture"
        owner._sdk = owner._run / "sdk"
        owner._sdk.mkdir(parents=True, exist_ok=True)
        (owner._sdk / isolation.files.MANIFEST).write_text("{}", encoding="utf-8")
        owner._executable = owner._sdk / "kilo"
        owner._files, owner._executables = {}, set()
        model = isolation.rules.MODEL
        adapter = SimpleNamespace(
            _path=owner._sdk / "kilo.toml",
            _config={
                "command": [
                    "kilo",
                    "run",
                    "--dir",
                    str(root),
                    "--format",
                    "json",
                    "--agent",
                    "autocode_tester",
                    "--model",
                    model,
                    "--variant",
                    "high",
                ],
            },
            _fill=lambda part, values: part,
        )
        recorded = {}

        def source(command, child):
            socket_path = owner._prepared["target"] / "source.sock"
            # The real client is stopped at --version. Only its policy needs this path.
            socket_path.touch()
            owner._source = SimpleNamespace(socket_path=socket_path, close=lambda **kwargs: None)

        def run(command, *, environment, **kwargs):
            self.assertEqual("--version", command[-1])
            recorded.update(environment)
            raise VersionObserved

        env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "UNRELATED_SECRET": "x"}
        if marker:
            env["AUTOCODE_STAGE"] = "1"
        with (
            patch.object(isolation, "saved_config", return_value=True),
            patch.object(owner, "_check"),
            patch.object(isolation, "_prepare_config_directory"),
            patch.object(owner, "stage_image"),
            patch.object(owner, "_configure_source", side_effect=source),
            patch.object(isolation, "_run", side_effect=run) as client,
            self.assertRaises(VersionObserved),
        ):
            owner.launch(
                adapter,
                "tester",
                root,
                owner._run,
                None,
                model,
                "high",
                False,
                schema=owner._sdk / isolation.files.MANIFEST,
                env=env,
                containment={"read_roots": [], "protected_paths": []},
                image_preparation=object(),
            )
        client.assert_called_once()
        return recorded

    def ordinary_child(self, root, marker):
        import autocode_captured_process as captured_process
        import autocode_toolchain as toolchain
        from providers import kilocode_policy

        run_metadata = captured_process.run_metadata
        which = shutil.which
        fake_kilo = "/owned/kilo"

        def executable(name, **kwargs):
            return fake_kilo if name == "kilo" else which(name, **kwargs)

        def native(argv, **kwargs):
            if argv[0] != fake_kilo:
                return run_metadata(argv, **kwargs)
            environment = kwargs["env"]
            config = json.loads(environment["KILO_CONFIG_CONTENT"])
            if argv[-1] == "--version":
                return subprocess.CompletedProcess(argv, 0, "7.8.3", "")
            if argv[1:] == ["debug", "config"]:
                value = {"default_agent": "operator-agent"}
            elif argv[1:] == ["debug", "agent", "code"]:
                return subprocess.CompletedProcess(argv, 1, "", "no agent named code")
            elif argv[1:] == ["debug", "agent", "operator-agent"]:
                value = {"permission": [{"permission": "*", "pattern": "*", "action": "allow"}]}
            elif "--params" in argv:
                params = json.loads(argv[-1])
                shell = Path(environment["SHELL"])
                (shell.parent / "scratch/conformance-capture").touch()
                value = {"input": params, "result": {"metadata": {"exit": 0}, "output": "Permission denied"}}
            else:
                definition = config["agent"][argv[3]]
                rules = [
                    {"permission": tool, "pattern": pattern, "action": action}
                    for tool, patterns in definition["permission"].items()
                    for pattern, action in (patterns.items() if isinstance(patterns, dict) else [("*", patterns)])
                ]
                value = {"permission": rules, "tools": {"bash": True, "read": False}}
            return subprocess.CompletedProcess(argv, 0, json.dumps(value), "")

        child = {"PATH": "/bin", "KILO_CONFIG_CONTENT": "{}"}
        if marker:
            child["AUTOCODE_STAGE"] = "1"
        with (
            patch.dict(containment.KILO_VERSIONS, {containment.backend(): ("7.8.3",)}),
            patch.object(shutil, "which", side_effect=executable),
            patch.object(captured_process, "run_metadata", side_effect=native),
            patch.object(containment, "verify"),
            patch.object(toolchain, "discover", return_value={"read_roots": [], "probes": []}),
        ):
            _, prepared = kilocode_policy.restrict(
                ["kilo", "run", "--model", "openai/gpt-6.1-sol", "--variant", "medium", "--session", "old"],
                child,
                root,
                role="tester",
                request={},
            )
        return prepared

    def test_ac19_kilo_isolation_copies_the_marker(self):
        with self.subTest(launch="environment copy"):
            self.assertTrue(hasattr(isolation, "copied_environment"), "Kilo isolation has no environment copier")
            self.assertEqual(
                {"PATH": "/usr/bin:/bin", "AUTOCODE_STAGE": "1"},
                isolation.copied_environment({"PATH": "/usr/bin:/bin", "AUTOCODE_STAGE": "1", "UNRELATED_SECRET": "x"}),
            )
        if containment.sandbox_problem() is None:
            root = committed_project(self)
            launches = (self.native_child, self.ordinary_child) if SEATBELT else (self.ordinary_child,)
            for launch in launches:
                for marker in (True, False):
                    with self.subTest(launch=launch.__name__, marker=marker):
                        child = launch(root, marker)
                        shell = child["SHELL"]
                        if launch == self.native_child:
                            self.assertNotIn("UNRELATED_SECRET", child)
                            self.assertEqual("inherited-shell", Path(shell).name)
                        with self.subTest(observed="shell"):
                            self.assert_shell_marker(root, shell, "1" if marker else "unset")
                        with self.subTest(observed="client"):
                            if marker:
                                self.assertEqual("1", child.get("AUTOCODE_STAGE"))
                            else:
                                self.assertNotIn("AUTOCODE_STAGE", child)
