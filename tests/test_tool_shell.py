"""Bash selection stays fixed and temporary input stays inside the tool boundary."""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import autocode_tool_shell as shell


@unittest.skipUnless(os.name == "posix", "Native Bash tool boundaries require a supported POSIX host")
class ToolShellTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.prefix = self.root / "brew"
        self.binary = self.prefix / "Cellar/bash/9/bin/bash"
        self.binary.parent.mkdir(parents=True)
        self.binary.write_bytes(b"qualified fixture")
        self.entry = self.prefix / "opt/bash"
        self.entry.parent.mkdir(parents=True)
        self.entry.symlink_to(self.binary.parent.parent, target_is_directory=True)
        self.enterContext(patch.object(shell, "HOMEBREW_PREFIXES", (self.prefix,)))

    def test_mac_selects_the_fixed_homebrew_installation_and_ignores_path_shims(self):
        with patch.object(shell.sys, "platform", "darwin"), patch.dict(os.environ, {"PATH": str(self.root)}):
            self.assertEqual(self.binary, shell.executable())
            with patch.object(shell.macho, "dependencies", return_value={self.binary}) as dependencies:
                runtime = shell.runtime()
        dependencies.assert_called_once_with(self.binary)
        self.assertEqual(str(self.binary), runtime["path"])
        self.assertEqual([str(self.binary)], runtime["read_roots"])
        self.assertEqual(hashlib.sha256(self.binary.read_bytes()).hexdigest(), runtime["sha256"])
        self.assertTrue(shell.unchanged(runtime))
        self.binary.write_bytes(b"replaced")
        self.assertFalse(shell.unchanged(runtime))
        for malformed in ({}, {"path": 1, "sha256": "bad"}, None):
            self.assertFalse(shell.unchanged(malformed))

    def test_a_homebrew_alias_outside_its_bash_cellar_does_not_select_a_foreign_executable(self):
        self.entry.unlink()
        foreign = self.root / "foreign"
        (foreign / "bin").mkdir(parents=True)
        (foreign / "bin/bash").write_bytes(b"foreign")
        self.entry.symlink_to(foreign, target_is_directory=True)
        with patch.object(shell.sys, "platform", "darwin"):
            self.assertEqual(Path("/bin/bash").resolve(), shell.executable())

    def test_linux_keeps_the_native_system_bash_and_its_observed_loader_closure(self):
        with (
            patch.object(shell.sys, "platform", "linux"),
            patch.object(shell.elf, "dependencies", return_value={Path("/bin/bash").resolve()}) as dependencies,
        ):
            runtime = shell.runtime()
        dependencies.assert_called_once_with(Path("/bin/bash").resolve())
        self.assertEqual(str(Path("/bin/bash").resolve()), runtime["path"])

    def test_ac18_tool_shell_carries_the_marker(self):
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        original = {"PATH": "/bin:/usr/bin"}
        scratch = self.root / "scratch"
        with_marker = shell.environment(runtime, scratch, "control", {**original, "AUTOCODE_STAGE": "1"}, None)
        ordinary = shell.environment(runtime, scratch, "control", original, None)
        self.assertNotIn("AUTOCODE_STAGE", ordinary)
        self.assertEqual("1", with_marker.get("AUTOCODE_STAGE"))

    def test_environment_keeps_scratch_and_selected_runtime_without_ambient_credentials(self):
        scratch = self.root / "scratch"
        context = {"attempt": "attempt", "nonce": "nonce", "source_revision": "revision"}
        original = {
            "PATH": "/bin:/usr/bin",
            "OPENAI_API_KEY": "never-copy",
            "AUTOCODE_CAPTURE_CONTEXT": json.dumps(context),
        }
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        verification = {"manifest": "copy.json", "sha256": "copy-hash"}
        safe = shell.environment(runtime, scratch, "control", original, verification)
        for name in ("HOME", "TMPDIR", "TMP", "TEMP"):
            self.assertEqual(str(scratch), safe[name])
        self.assertEqual(str(self.binary), safe["SHELL"])
        self.assertEqual(str(self.root / "shell-bin") + os.pathsep + original["PATH"], safe["PATH"])
        self.assertEqual("copy.json", safe["AUTOCODE_VERIFICATION_COPY"])
        self.assertEqual("copy-hash", safe["AUTOCODE_VERIFICATION_COPY_SHA256"])
        self.assertEqual(context, json.loads(safe["AUTOCODE_CAPTURE_CONTEXT"]))
        self.assertNotIn("OPENAI_API_KEY", safe)
        plain = shell.environment(runtime, scratch, "control", {}, None)
        self.assertNotIn("AUTOCODE_VERIFICATION_COPY", plain)
        self.assertNotIn("AUTOCODE_CAPTURE_CONTEXT", plain)
        for malformed in ("[]", "{}", '{"attempt":1}'):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                shell.environment(runtime, scratch, "control", {"AUTOCODE_CAPTURE_CONTEXT": malformed}, None)

    def test_rustup_uses_writable_owned_metadata_and_readonly_selected_toolchains(self):
        rustup = self.root / "original-rustup"
        (rustup / "toolchains" / "selected").mkdir(parents=True)
        (rustup / "toolchains" / "selected" / "rustc").write_text("toolchain")
        (rustup / "settings.toml").write_text('default_toolchain = "selected"\n')
        (rustup / "unrelated-secret").write_text("private")
        scratch = self.root / "scratch"
        scratch.mkdir()
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        safe = shell.environment(
            runtime,
            scratch,
            "control",
            {},
            None,
            {"RUSTUP_HOME": str(rustup), "RUSTUP_TOOLCHAIN": "selected-fixture-toolchain"},
        )
        self.assertEqual("selected-fixture-toolchain", safe["RUSTUP_TOOLCHAIN"])
        isolated = Path(safe["RUSTUP_HOME"])
        self.assertTrue(isolated.is_relative_to(scratch))
        self.assertNotEqual(rustup, isolated)
        self.assertEqual((rustup / "toolchains").resolve(), (isolated / "toolchains").resolve())
        self.assertEqual((rustup / "settings.toml").read_bytes(), (isolated / "settings.toml").read_bytes())
        (isolated / "settings.toml").write_text("modified copy")
        (isolated / "update-hashes").mkdir()
        self.assertEqual('default_toolchain = "selected"\n', (rustup / "settings.toml").read_text())
        self.assertFalse((rustup / "update-hashes").exists())
        self.assertFalse((isolated / "unrelated-secret").exists())
        with self.assertRaises(FileExistsError):
            shell.environment(runtime, scratch, "control", {}, None, {"RUSTUP_HOME": str(rustup)})
        self.assertEqual("modified copy", (isolated / "settings.toml").read_text())

    def test_linked_rustup_toolchains_use_the_selected_resolved_target(self):
        source = self.root / "rustup"
        source.mkdir()
        target = self.root / "selected-toolchains"
        target.mkdir()
        (source / "toolchains").symlink_to(target, target_is_directory=True)
        scratch = self.root / "scratch"
        scratch.mkdir()
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        safe = shell.environment(runtime, scratch, "control", {}, None, {"RUSTUP_HOME": str(source)})
        self.assertEqual(target, (Path(safe["RUSTUP_HOME"]) / "toolchains").readlink())

    def test_rustup_refuses_unavailable_or_relative_toolchains(self):
        scratch = self.root / "scratch"
        scratch.mkdir()
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        for home in ("relative", str(self.root / "missing")):
            with self.subTest(home=home), self.assertRaisesRegex(ValueError, "toolchains are unavailable"):
                shell.environment(runtime, scratch, "control", {}, None, {"RUSTUP_HOME": home})
        empty = self.root / "selected"
        (empty / "toolchains").mkdir(parents=True)
        result = shell.environment(runtime, scratch, "control", {}, None, {"RUSTUP_HOME": str(empty)})
        self.assertFalse((Path(result["RUSTUP_HOME"]) / "settings.toml").exists())

    def test_rustup_refuses_symlinked_hardlinked_or_unbounded_settings(self):
        source = self.root / "rustup"
        (source / "toolchains").mkdir(parents=True)
        secret = self.root / "secret"
        secret.write_text("private host bytes")
        settings = source / "settings.toml"
        scratch = self.root / "scratch"
        scratch.mkdir()
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        for kind in ("symlink", "hardlink", "large"):
            if kind == "symlink":
                settings.symlink_to(secret)
            elif kind == "hardlink":
                os.link(secret, settings)
            else:
                settings.write_bytes(b"x" * (1024 * 1024 + 1))
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "rustup settings"):
                shell.environment(runtime, scratch, "control", {}, None, {"RUSTUP_HOME": str(source)})
            self.assertFalse((scratch / "rustup-home").exists())
            self.assertEqual("private host bytes", secret.read_text())
            settings.unlink()

    def test_rustup_aliases_keep_path_position_and_never_hide_unrelated_tools(self):
        early, selected = self.root / "early", self.root / "selected"
        early.mkdir()
        selected.mkdir()
        proxy = selected / "cargo"
        proxy.write_text("verified proxy")
        proxy.chmod(0o700)
        (early / "rustdoc").write_text("earlier unrelated tool")
        (early / "rustdoc").chmod(0o700)
        (selected / "other-tool").write_text("unrelated tool")
        (selected / "other-tool").chmod(0o700)
        scratch = self.root / "scratch"
        scratch.mkdir()
        path = str(early) + os.pathsep + str(selected)
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        aliases = [{"index": 1, "path": path, "proxy": str(proxy), "names": ["cargo", "rustc", "rustdoc"]}]
        safe = shell.environment(runtime, scratch, "control", {"PATH": path}, None, aliases=aliases)
        self.assertEqual(str(early / "rustdoc"), shutil.which("rustdoc", path=safe["PATH"]))
        self.assertEqual(str(selected / "other-tool"), shutil.which("other-tool", path=safe["PATH"]))
        cargo = Path(shutil.which("cargo", path=safe["PATH"]))
        self.assertTrue(cargo.is_relative_to(scratch))
        self.assertEqual(proxy, cargo.readlink())
        self.assertEqual(proxy, (cargo.parent / "rustc").readlink())

    def test_rustup_aliases_refuse_unbound_path_and_unsafe_names(self):
        scratch = self.root / "scratch"
        scratch.mkdir()
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        valid = {"index": 0, "path": "/bin", "proxy": str(self.binary), "names": ["rustc"]}
        invalid = (
            {**valid, "path": "/other"},
            {**valid, "index": -1},
            {**valid, "index": True},
            {**valid, "proxy": "relative"},
            {**valid, "names": ["../secret"]},
            {**valid, "names": ["bad\0name"]},
            {**valid, "names": ["rustc", "rustc"]},
        )
        for group in invalid:
            with self.subTest(group=group), self.assertRaisesRegex(ValueError, "aliases"):
                shell.environment(runtime, scratch, "control", {"PATH": "/bin"}, None, aliases=[group])
            self.assertFalse(any(scratch.iterdir()))

    def test_rustup_fallback_settings_accepts_regular_file_and_rejects_unsafe_paths(self):
        etc = self.root / "etc/rustup"
        etc.mkdir(parents=True)
        fallback = etc / "settings.toml"
        fallback.write_text('default_toolchain = "stable"\n')
        wrong_name = etc / "other.toml"
        wrong_name.write_text('default_toolchain = "stable"\n')
        sym_dir = self.root / "sym-dir"
        sym_dir.mkdir()
        sym = sym_dir / "settings.toml"
        sym.symlink_to(fallback)
        hard_dir = self.root / "hard-dir"
        hard_dir.mkdir()
        hard_src = self.root / "secret.toml"
        hard_src.write_text("secret\n")
        hard = hard_dir / "settings.toml"
        os.link(hard_src, hard)
        huge_dir = self.root / "huge-dir"
        huge_dir.mkdir()
        huge = huge_dir / "settings.toml"
        huge.write_bytes(b"x" * (1024 * 1024 + 1))
        runtime = {"path": str(self.binary), "alias": str(self.root / "shell-bin/bash")}
        scratch = self.root / "scratch-ok"
        scratch.mkdir()
        safe = shell.environment(
            runtime, scratch, "control", {}, None, {"RUSTUP_OVERRIDE_UNIX_FALLBACK_SETTINGS": str(fallback)}
        )
        self.assertEqual(str(fallback), safe["RUSTUP_OVERRIDE_UNIX_FALLBACK_SETTINGS"])
        bad_paths = (
            "settings.toml",
            str(self.root / "missing/settings.toml"),
            str(wrong_name),
            str(sym),
            str(hard),
            str(huge),
            f"{etc}/../rustup/settings.toml",
            f"{fallback}\nEXTRA=1",
            f"{fallback}\0bad",
        )
        for index, bad in enumerate(bad_paths):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "rustup settings"):
                s = self.root / f"scratch-bad-{index}"
                s.mkdir()
                try:
                    shell.environment(runtime, s, "control", {}, None, {"RUSTUP_OVERRIDE_UNIX_FALLBACK_SETTINGS": bad})
                finally:
                    self.assertFalse(any(s.iterdir()))

    def test_selecting_bash_preserves_every_other_tools_path_precedence(self):
        selected = self.root / "selected/bin"
        selected.mkdir(parents=True)
        alias = self.root / "control/shell-bin/bash"
        alias.parent.mkdir(parents=True)
        self.binary.chmod(0o700)
        alias.symlink_to(self.binary)
        for name in ("python3", "git", "node", "custom-tool"):
            for directory in (self.binary.parent, selected):
                tool = directory / name
                tool.write_text("controlled executable")
                tool.chmod(0o700)
        runtime = {"path": str(self.binary), "alias": str(alias)}
        original = {"PATH": str(selected) + os.pathsep + str(self.binary.parent)}
        safe = shell.environment(runtime, alias.parent.parent / "scratch", "control", original, None)
        for name in ("python3", "git", "node", "custom-tool"):
            with self.subTest(tool=name):
                self.assertEqual(str(selected / name), shutil.which(name, path=safe["PATH"]))
        self.assertEqual(str(alias), shutil.which("bash", path=safe["PATH"]))

    def test_private_alias_identity_refuses_retargeting_and_extra_path_commands(self):
        control = self.root / "control"
        control.mkdir()
        runtime = shell.install_alias(
            {"path": str(self.binary), "sha256": hashlib.sha256(self.binary.read_bytes()).hexdigest()}, control
        )
        alias = Path(runtime["alias"])
        self.assertTrue(shell.unchanged(runtime, control=control))
        self.assertFalse(shell.unchanged(runtime, control=self.root / "foreign"))
        self.assertFalse(shell.unchanged({**runtime, "alias": None}))
        extra = alias.parent / "python3"
        extra.write_text("not an authorized PATH entry")
        self.assertFalse(shell.unchanged(runtime, control=control))
        extra.unlink()
        moved = self.root / "moved-bin"
        alias.parent.rename(moved)
        alias.parent.symlink_to(moved, target_is_directory=True)
        self.assertFalse(shell.unchanged(runtime, control=control))
        alias.parent.unlink()
        moved.rename(alias.parent)
        alias.unlink()
        alias.symlink_to(self.root / "foreign-bash")
        self.assertFalse(shell.unchanged(runtime, control=control))
        alias.unlink()
        alias.parent.rmdir()
        self.assertFalse(shell.unchanged(runtime, control=control))


if __name__ == "__main__":
    unittest.main()
