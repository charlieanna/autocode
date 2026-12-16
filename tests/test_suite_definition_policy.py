"""Pure package policy controls for #652's false refusals."""

import json
import shlex
import unittest
from contextlib import nullcontext
from unittest import mock

import autocode_suite_definition_policy as policy
import autocode_suite_definition_scan as scan
import autocode_verify as verify


class ShellSourceTests(unittest.TestCase):
    def test_a_statement_that_sources_a_literal_path_names_that_file(self):
        script = (
            '#!/bin/sh\n. ./pager.sh\nsource lib/round.sh\n  . "./quoted.sh"  # helpers\n'
            '. "$DIR/computed.sh"\necho . ./echoed.sh\n# . ./commented.sh\n. /etc/profile\n. ../outside.sh\n'
            "true && . ./chained.sh\n. ./two.sh ./words.sh\n"
        )
        self.assertEqual(["pager.sh", "lib/round.sh", "quoted.sh"], scan.shell_sources("tests/test_pager.sh", script))
        self.assertEqual([], scan.shell_sources("tests/pager.test.js", ". ./pager.sh\n"))
        self.assertEqual(["pager.sh"], scan.shell_sources("tests/check", "#!/usr/bin/env bash\n. ./pager.sh\n"))

    def test_what_the_tests_source_is_followed_and_never_holds_a_test_or_a_missing_file(self):
        files = {
            "tests/test_pager.sh": ". ./pager.sh\n. ./tests/helpers.sh\n. ./missing.sh\nsh ./run.sh\n",
            "tests/helpers.sh": ". ./assert.sh\n",
            "pager.sh": ". ./lib/round.sh\n",
            "lib/round.sh": "round() { :; }\n",
            "assert.sh": "",
            "run.sh": ". ./selector.sh\n",
            "selector.sh": "",
        }
        tests = {"tests/test_pager.sh", "tests/helpers.sh"}
        self.assertEqual(
            {"pager.sh", "lib/round.sh", "assert.sh"}, scan.sourced_product(tests, set(files), files.__getitem__)
        )

    def test_the_definition_keeps_a_sourced_file_and_says_it_is_sourced(self):
        files = {"tests/test_pager.sh": ". ./pager.sh\n", "pager.sh": "page_count() { :; }\n"}
        entries = {path: ("100644", "object") for path in files}
        with mock.patch.object(
            verify, "_effective_base", return_value=nullcontext((entries, files.__getitem__, set()))
        ):
            found = verify._base_suite_definition("unused-workspace", "base", "sh tests/test_pager.sh")
        self.assertEqual("", found.boundary)
        self.assertEqual({"tests/test_pager.sh", "pager.sh"}, found.paths)
        self.assertEqual({"pager.sh"}, found.sourced)


class ScannerConsumerTests(unittest.TestCase):
    def sources(self):
        return {
            "package.json": json.dumps({"scripts": {"test": "sh test/run.sh"}}),
            "test/run.sh": "node scripts/runner.js\n",
            "scripts/runner.js": 'fs.readFileSync(path.join(__dirname, "cases.json"));'
            'execSync("node scripts/child.js");',
            "scripts/cases.json": "[]",
            "scripts/child.js": 'console.log("child");',
            "tests/test.js": 'require("../src/app.js");',
            "src/app.js": "module.exports = {};",
            "policy.json": "[]",
            "unused.js": "module.exports = {};",
        }

    def definition(self, files):
        entries = {path: ("100644", "object") for path in files}
        with mock.patch.object(
            verify, "_effective_base", return_value=nullcontext((entries, files.__getitem__, set()))
        ):
            return verify._base_suite_definition("unused-workspace", "base", "npm test")

    def test_transitive_shell_js_and_data_selectors_retain_only_suite_inputs(self):
        found = self.definition(self.sources())
        self.assertEqual("", found.boundary)
        self.assertEqual(
            {
                "package.json",
                "test/run.sh",
                "scripts/runner.js",
                "scripts/cases.json",
                "scripts/child.js",
                "tests/test.js",
            },
            found.paths,
        )

    def test_computed_runner_import_cannot_establish_the_suite_boundary(self):
        files = self.sources()
        files["scripts/runner.js"] = "import(`./${name}.js`);"
        self.assertIn("computed path", self.definition(files).boundary)

    def test_controller_lookup_still_consumes_its_injected_scanner(self):
        with mock.patch.object(verify, "_read_paths", return_value=[("cwd", "policy.json")]) as reader:
            found = self.definition(self.sources())
        reader.assert_called()
        self.assertIn("policy.json", found.paths)

    def test_truncated_literals_and_eof_escapes_preserve_earlier_dependencies_without_crashing(self):
        truncated_tails = (
            '"\\',
            "'\\",
            "`\\",
            '"',
            "'",
            "`",
            '"./unused.js',
            "'./unused.js",
            "`./unused.js",
            '"./unused.js\\',
            "'./unused.js\\",
            "`./unused.js\\",
            '"./unused.js\\"',
            "'./unused.js\\'",
            "`./unused.js\\`",
            "`${x}\\",
            "`${x}tail",
            "`${",
            'const re = /"\\',
            "// trailing escape \\",
            "/* unterminated \\",
            "/*/",
        )
        for tail in truncated_tails:
            with self.subTest(tail=tail):
                source = f'require("./real.js"); {tail}'
                mask, strings = scan._js_scan(source)
                self.assertEqual(len(source), len(mask))
                self.assertEqual(["./real.js"], [value for _, _, value in strings])
                self.assertEqual([("./real.js", False)], scan._import_sites(source))

        # Unterminated static and dynamic specifiers never resolve to a partial path.
        for tail in (
            'require("./unused.js',
            'require("./unused.js\\',
            "require('./unused.js",
            "require('./unused.js\\",
            "require(`./unused.js",
            "require(`./unused.js\\",
            'require("./unused.js"',
            'require("./unused" + "./js',
            'require("./unused" + ',
            "require(",
        ):
            with self.subTest(call=tail):
                self.assertEqual(
                    [("./real.js", False), (None, False)],
                    scan._import_sites(f'require("./real.js"); {tail}'),
                )
        for tail in (
            'import "./unused.js',
            'import "./unused.js\\',
            "export * from './unused.js",
            "export * from './unused.js\\",
        ):
            with self.subTest(static_import=tail):
                self.assertEqual(
                    [("./real.js", False)],
                    scan._import_sites(f'import "./real.js";\n{tail}'),
                )
        for tail in (
            'execSync("node unused.js',
            'execSync("node unused.js\\',
            "execSync('node unused.js\\",
            "execSync(`node unused.js",
            "execSync(`node unused.js\\",
        ):
            with self.subTest(exec_call=tail):
                self.assertEqual(
                    ["node scripts/child.js"],
                    scan._exec_command_literals(f'execSync("node scripts/child.js"); {tail}'),
                )

    def test_incomplete_file_read_calls_never_crash_or_resolve_partial_paths(self):
        for tail in (
            'fs.readFileSync("unused.js',
            'fs.readFileSync("unused.js\\',
            "fs.readFileSync('unused.js\\",
            "fs.readFileSync(`unused.js",
            "fs.readFileSync(`unused.js\\",
            'fs.readFileSync("unused.js"',
            'fs.readFileSync("unused" + ".js',
            'fs.readFileSync("unused" + ',
            'fs.readFileSync(path.join(__dirname, "unused.js"',
            "fs.readFileSync(",
        ):
            with self.subTest(read_call=tail):
                source = f'fs.readFileSync(path.join(__dirname, "cases.json")); {tail}'
                self.assertEqual([("file", "cases.json")], scan._read_paths(source))
        self.assertEqual(
            [("cwd", "cases.json")],
            scan._read_paths('fs.readFile("cases.json", (err, data) => /[(]/.test(data));'),
        )
        # Direct boundary check on _first_argument_end when _argument_span hits EOF.
        mask, _ = scan._js_scan('fs.readFileSync("unused.js"')
        open_paren = mask.index("(")
        self.assertEqual(len(mask), scan._first_argument_end(mask, open_paren, len(mask)))

    def test_suite_discovery_survives_truncated_ts_fixture_and_incomplete_runner_read(self):
        files = self.sources()
        # Reduced TypeScript compiler fixture: two bytes 22 5c (`"\`).
        files["tests/cases/compiler/unterminatedStringLiteralWithBackslash1.ts"] = b'"\\'.decode("ascii")
        # If the truncated require wrongly resolved "../scripts/cases.json" as product,
        # consider() would stop pinning scripts/cases.json in found.paths.
        files["tests/truncated_import.ts"] = 'require("../src/app.js");\nrequire("../scripts/cases.json'
        files["scripts/runner.js"] = (
            'fs.readFileSync(path.join(__dirname, "cases.json"));'
            'execSync("node scripts/child.js");'
            'fs.readFileSync("unused.js\\'
        )
        found = self.definition(files)
        self.assertEqual("", found.boundary)
        self.assertEqual(
            {
                "package.json",
                "test/run.sh",
                "scripts/runner.js",
                "scripts/cases.json",
                "scripts/child.js",
                "tests/test.js",
                "tests/cases/compiler/unterminatedStringLiteralWithBackslash1.ts",
                "tests/truncated_import.ts",
            },
            found.paths,
        )
        self.assertNotIn("unused.js", found.paths)
        self.assertNotIn("src/app.js", found.paths)


class PackagePolicyTests(unittest.TestCase):
    def test_template_literals_distinguish_static_and_computed_inputs(self):
        self.assertEqual([("./calc.js", False)], verify._import_sites("import(`./calc.js`);"))
        self.assertEqual([(None, False)], verify._import_sites("import(`./${name}.js`);"))
        self.assertEqual(
            [(None, False), ("./visible.js", False)],
            verify._import_sites('import(`./${`nested-${name}`}.js`); require("./visible.js");'),
        )

    def roots(self, command, packages=None, directory="."):
        packages = packages or {"package.json": {"scripts": {"test": "node --test", "start": "cd $APP"}}}
        return list(
            policy.script_roots(
                [(word, directory) for word in shlex.split(command)],
                {path: json.dumps(package) for path, package in packages.items()},
            )
        )

    def test_wrappers_and_package_directory_flags_select_only_the_invoked_script(self):
        for command in (
            "npm test --silent",
            "yarn test",
            "pnpm run test",
            "bun run test",
            "node --run test",
            "node --run=test",
            "timeout 120 npm test",
            "env CI=1 npm test",
            "npm --prefix . test",
            "npm --prefix=. test",
            "pnpm -C . test",
        ):
            with self.subTest(command=command):
                self.assertEqual([("package.json", "test", "node --test")], self.roots(command))

    def test_workspace_flags_before_and_after_the_script_reach_member_scripts(self):
        packages = {"package.json": {"scripts": {"start": "bad"}}, "web/package.json": {"scripts": {"test": "ok"}}}
        for command in ("pnpm -r test", "npm test --workspaces", "npm --workspace web test", "npm run test -w web"):
            with self.subTest(command=command):
                self.assertEqual([("web/package.json", "test", "ok")], self.roots(command, packages))

    def test_hooks_and_nearest_package_are_reached(self):
        packages = {
            "package.json": {"scripts": {"test": "unused"}},
            "web/package.json": {
                "scripts": {"test": "run", "pretest": "before", "posttest": "after", "start": "unused"}
            },
        }
        self.assertEqual(
            [
                ("web/package.json", name, body)
                for name, body in (("pretest", "before"), ("test", "run"), ("posttest", "after"))
            ],
            self.roots("npm test", packages, "web/subdir"),
        )
        self.assertEqual("web/package.json", self.roots("npm --prefix web test", packages)[0][0])

    def test_computed_script_names_conservatively_retain_every_script(self):
        self.assertEqual({"test", "start"}, {name for _, name, _ in self.roots("npm run $SUITE")})
        with self.assertRaises(ValueError):
            self.roots("npm --prefix $ROOT test")

    def test_unparsed_workspace_commands_keep_member_runner_inputs(self):
        packages = {"package.json": {"scripts": {"test": "root"}}, "web/package.json": {"scripts": {"test": "member"}}}
        for command in ("yarn workspace web test", "yarn workspaces foreach -A run test", "npm -wweb test"):
            with self.subTest(command=command):
                self.assertEqual({"root", "member"}, {body for _, _, body in self.roots(command, packages)})

    def test_product_loading_fields_merge_but_all_suite_policy_stays_on_base(self):
        before = {
            "name": "pkg",
            "scripts": {"test": "old"},
            "config": {"tests": "old"},
            "files": ["old"],
            "workspaces": ["old"],
            "jest": {"testMatch": ["old"]},
            "imports": {"#old": "./old.js"},
            "type": "commonjs",
            "main": "old.js",
            "module": "old.mjs",
        }
        after = {
            "name": "other",
            "scripts": {"test": "new", "pretest": "evil"},
            "config": {},
            "workspaces": [],
            "imports": {"#new": "./new.js"},
            "exports": {".": "./new.js"},
            "type": "module",
            "main": "new.js",
            "module": "new.mjs",
        }
        merged = json.loads(policy.merged_manifest(json.dumps(before), json.dumps(after)))
        self.assertEqual({**before, "imports": after["imports"], "exports": after["exports"]}, merged)

    def test_new_manifest_can_only_introduce_product_loading_fields(self):
        self.assertEqual('{"imports":{}}', policy.merged_manifest(None, '{"imports":{}}'))
        self.assertIsNone(policy.merged_manifest(None, '{"type":"module"}'))
        self.assertIsNone(policy.merged_manifest(None, '{"scripts":{"test":"true"}}'))
        self.assertEqual("{}", policy.merged_manifest("{}", "invalid"))
        self.assertEqual("{}", policy.merged_manifest("{}", "[]"))


if __name__ == "__main__":
    unittest.main()
