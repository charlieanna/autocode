"""AutoCode in the coding agents a person already uses (#4299): `autocode setup` offers, after asking, to add
the skill and MCP server to Claude Code, Codex, Antigravity and Cursor; `autocode doctor` reports whether they have it."""

import contextlib
import io
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import autocode_agent_clients as agents
import autocode_doctor as doctor
import autocode_setup as setup

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_SKILL = ROOT / "examples" / "agent-step" / "skills" / "autocode" / "SKILL.md"


def on_path(*names):
    return lambda name: f"/usr/bin/{name}" if name in names else None


def tree(folder: Path) -> dict:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


class AgentClientTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.environ = {"CODEX_HOME": str(self.home / ".codex")}
        self.which = on_path("claude", "codex", "autocode")

    def plan(self, **kwargs):
        return agents.plan(home=self.home, environ=self.environ, which=kwargs.pop("which", self.which), **kwargs)

    def test_the_shipped_skill_is_the_published_skill_and_is_packaged(self):
        self.assertEqual(EXAMPLE_SKILL.read_bytes(), agents.SKILL.read_bytes())
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("agent_skill/SKILL.md", pyproject["tool"]["setuptools"]["package-data"]["autocode_cli"])

    def test_discovery_uses_the_supplied_home_instead_of_the_process_home(self):
        with tempfile.TemporaryDirectory() as actual:
            (Path(actual) / ".codex").mkdir()
            with mock.patch.object(Path, "home", return_value=Path(actual)):
                self.assertEqual([], self.plan(which=on_path()))

    def test_no_agent_found_means_no_change(self):
        self.assertEqual([], self.plan(which=on_path()))

    def test_each_detected_agent_gets_its_skill_and_mcp_server_and_planning_writes_nothing(self):
        (self.home / ".cursor").mkdir()
        before = tree(self.home)
        changes = self.plan()
        self.assertEqual(before, tree(self.home), "planning wrote a file")
        self.assertEqual(
            [
                ("Claude Code", "skill", str(self.home / ".claude/skills/autocode/SKILL.md"), ()),
                (
                    "Claude Code",
                    "mcp",
                    str(self.home / ".claude.json"),
                    ("claude", "mcp", "add", "--scope", "user", "autocode", "--", "/usr/bin/autocode", "mcp"),
                ),
                ("Claude Code", "permissions", str(self.home / ".claude/settings.json"), ()),
                ("Codex", "skill", str(self.home / ".agents/skills/autocode/SKILL.md"), ()),
                (
                    "Codex",
                    "mcp",
                    str(self.home / ".codex/config.toml"),
                    ("codex", "mcp", "add", "autocode", "--", "/usr/bin/autocode", "mcp"),
                ),
                ("Cursor", "mcp", str(self.home / ".cursor/mcp.json"), ()),
            ],
            [(change.client, change.kind, change.path, change.command) for change in changes],
        )
        self.assertTrue(all(change.state == agents.MISSING for change in changes))

    def test_declining_writes_nothing_and_runs_nothing(self):
        (self.home / ".cursor").mkdir()
        before, prompts, out = tree(self.home), [], []
        run = mock.Mock(side_effect=AssertionError("ran a client command"))
        added = agents.offer(
            self.plan(), ask=lambda prompt: prompts.append(prompt) or "n", out=out.append, which=self.which, run=run
        )
        self.assertFalse(added)
        self.assertEqual(["Add AutoCode to Claude Code, Codex and Cursor? [Y/n] "], prompts)
        self.assertEqual(before, tree(self.home))
        listed = "\n".join(out)
        for path in ("skills/autocode/SKILL.md", "mcp.json", "claude mcp add --scope user", "codex mcp add"):
            self.assertIn(path, listed, "the question lists every change before asking")

    def test_yes_adds_the_skill_files_merges_cursor_and_runs_each_clients_own_add(self):
        cursor = self.home / ".cursor" / "mcp.json"
        cursor.parent.mkdir()
        cursor.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": 1}), encoding="utf-8")
        ran = []

        def run(argv):
            ran.append(tuple(argv))
            if argv[0] == "claude":
                (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"autocode": {}}}))
            else:
                (self.home / ".codex").mkdir(exist_ok=True)
                (self.home / ".codex" / "config.toml").write_text('[mcp_servers.autocode]\ncommand = "autocode"\n')
            return 0, ""

        out = []
        self.assertTrue(agents.offer(self.plan(), ask=lambda _: "", out=out.append, which=self.which, run=run))
        shipped = agents.SKILL.read_bytes()
        self.assertEqual(shipped, (self.home / ".claude/skills/autocode/SKILL.md").read_bytes())
        self.assertEqual(shipped, (self.home / ".agents/skills/autocode/SKILL.md").read_bytes())
        self.assertEqual(
            {
                "mcpServers": {
                    "other": {"command": "x"},
                    "autocode": {"command": "/usr/bin/autocode", "args": ["mcp"]},
                },
                "theme": 1,
            },
            json.loads(cursor.read_text(encoding="utf-8")),
        )
        self.assertEqual(["claude", "codex"], [argv[0] for argv in ran])
        message = "\n".join(out)
        self.assertIn("Use AutoCode to verify this change", message)
        self.assertIn("offer", message)
        self.assertIn("model account", message)
        self.assertIn("only when you ask", message)
        self.assertTrue(all(change.state == agents.PRESENT for change in self.plan()))
        self.assertEqual([], [change for change in self.plan() if change.offered], "a second setup offers nothing")

    def test_an_older_skill_is_offered_as_a_replacement_and_a_plugin_skill_is_not_duplicated(self):
        older = self.home / ".agents/skills/autocode/SKILL.md"
        older.parent.mkdir(parents=True)
        older.write_text("an older skill\n")
        (self.home / ".claude/plugins").mkdir(parents=True)
        (self.home / ".claude/plugins/installed_plugins.json").write_text(
            json.dumps({"version": 2, "plugins": {"autocode@autocode": [{}]}})
        )
        changes = {(change.client, change.kind): change for change in self.plan(which=on_path("codex"))}
        self.assertEqual(agents.OUTDATED, changes["Codex", "skill"].state)
        self.assertIn("replace the older AutoCode skill in", changes["Codex", "skill"].describe())
        self.assertEqual(agents.PRESENT, changes["Claude Code", "skill"].state)
        self.assertEqual("from the autocode plugin", changes["Claude Code", "skill"].detail)
        agents.apply([changes["Codex", "skill"]])
        self.assertEqual(agents.SKILL.read_bytes(), older.read_bytes())

    def test_a_cursor_config_that_is_not_json_is_reported_and_left_alone(self):
        cursor = self.home / ".cursor" / "mcp.json"
        cursor.parent.mkdir()
        cursor.write_text("{ not json")
        (change,) = self.plan(which=on_path())
        self.assertEqual(agents.UNREADABLE, change.state)
        self.assertFalse(change.offered)
        self.assertEqual([], agents.apply([change]))
        self.assertIn("could not be read", agents.summary([change]))
        self.assertEqual("{ not json", cursor.read_text())

    def test_a_client_command_that_fails_is_reported_and_the_rest_still_happen(self):
        lines = agents.apply(
            [change for change in self.plan() if change.client == "Claude Code"], run=lambda argv: (1, "denied")
        )
        self.assertEqual(
            [
                "✔ Claude Code: added the AutoCode skill",
                "✘ Claude Code: could not add the AutoCode MCP server "
                "(runs `claude mcp add --scope user autocode -- /usr/bin/autocode mcp`) (exit 1): denied",
                "✔ Claude Code: allowed AutoCode's steps (Bash(autocode agent-step:*), mcp__autocode)",
            ],
            lines,
        )

    def test_claude_config_dir_moves_the_skill_and_its_config(self):
        self.environ["CLAUDE_CONFIG_DIR"] = str(self.home / "elsewhere")
        changes = [change for change in self.plan(which=on_path("claude")) if change.client == "Claude Code"]
        self.assertEqual(
            [
                str(self.home / "elsewhere/skills/autocode/SKILL.md"),
                str(self.home / "elsewhere/.claude.json"),
                str(self.home / "elsewhere/settings.json"),
            ],
            [change.path for change in changes],
        )

    def test_claude_code_is_allowed_to_run_autocodes_steps_keeping_its_other_settings(self):
        # #4359: without these rules Claude Code asked before every status poll, answer and approval.
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(git status)"]}, "theme": "dark"}))
        (change,) = [change for change in self.plan(which=on_path("claude")) if change.kind == "permissions"]
        self.assertEqual(agents.MISSING, change.state)
        self.assertIn("Bash(autocode agent-step:*)", change.describe())
        agents.apply([change])
        self.assertEqual(
            {
                "permissions": {"allow": ["Bash(git status)", "Bash(autocode agent-step:*)", "mcp__autocode"]},
                "theme": "dark",
            },
            json.loads(settings.read_text()),
        )
        (again,) = [change for change in self.plan(which=on_path("claude")) if change.kind == "permissions"]
        self.assertEqual(agents.PRESENT, again.state)
        settings.write_text('{"permissions": {"allow": "everything"}}')
        (odd,) = [change for change in self.plan(which=on_path("claude")) if change.kind == "permissions"]
        self.assertEqual(
            ["✘ Claude Code: could not allow AutoCode's steps without a prompt each"],
            [line.split(" (")[0] for line in agents.apply([odd])],
        )
        self.assertEqual('{"permissions": {"allow": "everything"}}', settings.read_text())

    def test_antigravity_cli_adds_its_skill_and_runs_agy_mcp_add_even_over_an_empty_stub(self):
        # Antigravity initializes ~/.gemini/config/mcp_config.json as a 0-byte file; setup treats it as empty, not broken.
        mcp = self.home / ".gemini" / "config" / "mcp_config.json"
        mcp.parent.mkdir(parents=True)
        mcp.write_text("", encoding="utf-8")
        which = on_path("agy", "autocode")
        changes = self.plan(which=which)
        self.assertEqual(
            [
                ("Antigravity", "skill", str(self.home / ".gemini/config/skills/autocode/SKILL.md"), ()),
                (
                    "Antigravity",
                    "mcp",
                    str(mcp),
                    ("agy", "mcp", "add", "autocode", "--", "/usr/bin/autocode", "mcp"),
                ),
            ],
            [(change.client, change.kind, change.path, change.command) for change in changes],
        )
        self.assertTrue(all(change.state == agents.MISSING for change in changes))
        ran = []

        def run(argv):
            ran.append(tuple(argv))
            mcp.write_text(json.dumps({"mcpServers": {"autocode": {"command": "/usr/bin/autocode", "args": ["mcp"]}}}))
            return 0, ""

        self.assertEqual(
            ["✔ Antigravity: added the AutoCode skill", "✔ Antigravity: added the AutoCode MCP server"],
            agents.apply(changes, which=which, run=run),
        )
        self.assertEqual([("agy", "mcp", "add", "autocode", "--", "/usr/bin/autocode", "mcp")], ran)
        self.assertEqual(
            agents.SKILL.read_bytes(), (self.home / ".gemini/config/skills/autocode/SKILL.md").read_bytes()
        )
        self.assertTrue(all(change.state == agents.PRESENT for change in self.plan(which=which)))

    def test_antigravity_desktop_without_agy_merges_mcp_config_and_ignores_plain_gemini_cli(self):
        # Standalone Gemini CLI writes ~/.gemini/settings.json only; Antigravity uses ~/.gemini/antigravity* and config/.
        (self.home / ".gemini").mkdir()
        (self.home / ".gemini" / "settings.json").write_text("{}", encoding="utf-8")
        self.assertEqual([], self.plan(which=on_path("autocode")))

        (self.home / ".gemini" / "antigravity").mkdir()
        mcp = self.home / ".gemini" / "config" / "mcp_config.json"
        mcp.parent.mkdir(parents=True)
        mcp.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        which = on_path("autocode")
        changes = self.plan(which=which)
        self.assertEqual([(), ()], [change.command for change in changes])
        agents.apply(changes, which=which)
        self.assertEqual(
            {
                "mcpServers": {
                    "other": {"command": "x"},
                    "autocode": {"command": "/usr/bin/autocode", "args": ["mcp"]},
                }
            },
            json.loads(mcp.read_text(encoding="utf-8")),
        )

        # An installed Antigravity autocode plugin already provides the skill; an unreadable mcp_config.json is left alone.
        plugin_skill = self.home / ".gemini/config/plugins/autocode/skills/autocode/SKILL.md"
        plugin_skill.parent.mkdir(parents=True)
        plugin_skill.write_text("plugin copy\n", encoding="utf-8")
        mcp.write_text("{ broken", encoding="utf-8")
        by_kind = {change.kind: change for change in self.plan(which=which)}
        self.assertEqual(
            (agents.PRESENT, "from the autocode plugin"), (by_kind["skill"].state, by_kind["skill"].detail)
        )
        self.assertEqual((agents.UNREADABLE, "not a JSON object"), (by_kind["mcp"].state, by_kind["mcp"].detail))
        self.assertEqual([], agents.apply(list(by_kind.values()), which=which))
        self.assertEqual("{ broken", mcp.read_text(encoding="utf-8"))


class SetupAndDoctorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / ".cursor").mkdir()
        self.config = self.home / ".cursor" / "mcp.json"
        real = agents.plan
        patches = (
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / "xdg")}),
            mock.patch.object(
                setup.agent_clients,
                "plan",
                side_effect=lambda **kwargs: real(home=self.home, environ={}, **{"which": on_path(), **kwargs}),
            ),
            mock.patch.object(setup, "rows", return_value=[]),
            mock.patch.object(setup.connected_engine, "choose", return_value=None),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_setup_in_a_terminal_asks_before_adding_autocode_to_an_agent(self):
        for answer, added in (("n", False), ("", True)):
            prompts, output = [], io.StringIO()
            with (
                self.subTest(answer=answer),
                mock.patch.object(setup, "_interactive", return_value=True),
                mock.patch("builtins.input", side_effect=lambda prompt: prompts.append(prompt) or answer),
                contextlib.redirect_stdout(output),
            ):
                setup.cli([])
            self.assertEqual(["Add AutoCode to Cursor? [Y/n] "], prompts)
            self.assertEqual(added, self.config.exists())
            self.assertIn("• Cursor: MCP server not added", output.getvalue())

    def test_setup_outside_a_terminal_or_with_json_asks_nothing_and_writes_nothing(self):
        for argv in ([], ["--json"]):
            output = io.StringIO()
            with (
                self.subTest(argv=argv),
                mock.patch.object(setup, "_interactive", return_value=False),
                mock.patch("builtins.input", side_effect=AssertionError("asked")),
                contextlib.redirect_stdout(output),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                setup.cli(argv)
            self.assertFalse(self.config.exists())
            if argv:
                (row,) = json.loads(output.getvalue())["agents"]
                self.assertEqual(("Cursor", "mcp", "missing"), (row["client"], row["kind"], row["state"]))
            else:
                self.assertIn("Run `autocode setup` in a terminal to add AutoCode to them.", output.getvalue())

    def test_doctor_warns_while_an_agent_lacks_autocode_and_passes_once_it_has_it(self):
        check = doctor.agents_check(on_path(), plan=setup.agent_clients.plan)
        self.assertEqual((doctor.WARN, "Cursor: MCP server not added"), (check.status, check.detail))
        self.assertIn("autocode setup", check.fix)
        self.assertTrue(doctor.passed([check]), "a missing integration never fails doctor")
        self.config.write_text(json.dumps({"mcpServers": {"autocode": {}}}))
        check = doctor.agents_check(on_path(), plan=setup.agent_clients.plan)
        self.assertEqual((doctor.OK, "Cursor: MCP server added"), (check.status, check.detail))
        self.assertEqual(doctor.OK, doctor.agents_check(on_path(), plan=lambda which: []).status)


if __name__ == "__main__":
    unittest.main()
