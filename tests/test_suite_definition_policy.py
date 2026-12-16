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

    def definition(self, files, command="npm test"):
        entries = {path: ("100644", "object") for path in files}
        with mock.patch.object(
            verify, "_effective_base", return_value=nullcontext((entries, files.__getitem__, set()))
        ):
            return verify._base_suite_definition("unused-workspace", "base", command)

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

    def dual_language_sources(self):
        polyglot_py = (
            "#!/bin/sh\n"
            "'''exec' python3 \"$0\" \"$@\" # '''\n"
            '# Do not trigger JS scans on Python comments: import (dynamic), require(x), exec("x")\n'
            "import sys\n"
            "import unittest\n"
            "import test_calc\n"
            "\n"
            'if __name__ == "__main__":\n'
            "    suite = unittest.defaultTestLoader.loadTestsFromModule(test_calc)\n"
            "    result = unittest.TextTestRunner().run(suite)\n"
            "    sys.exit(0 if result.wasSuccessful() else 1)\n"
        )
        return {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "runner.py": polyglot_py,
            "sub/test/runner.py": polyglot_py,
            "sub/test/run tests.py": polyglot_py,
            "sub/test/test_calc.py": (
                "import unittest\n"
                "from calc import add\n"
                "class CalcTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
            ),
            "polyglot.js": (
                "#!/bin/sh\n//'''exec' node \"$0\" \"$@\" # '''\nfs.readFileSync(\"scripts/cases.json\");\n"
            ),
            "polyglot_dynamic.js": ("#!/bin/sh\n//'''exec' node \"$0\" \"$@\" # '''\nimport(`./${name}.js`);\n"),
            "polyglot.rb": ('#!/bin/sh\nexec ruby -x "$0" "$@"\n#!ruby\nputs \'don\\\'t\'\n'),
            "plain.rb": "#!ruby\nputs 'ok'\n",
            "plain.pl": '#!perl\nprint "ok\\n";\n',
            "commented.sh": "#!/bin/sh\n# example: sh -c 'cd $NONEXISTENT && node x.js'\nnode scripts/runner.js\n",
            "runner.sh": "#!/bin/sh\nnode scripts/runner.js\n",
            "sub/runner.sh": "#!/bin/sh\nnode ../scripts/runner.js\n",
            "scripts/run_all": "node scripts/runner.js\n",
            "helper.sh": "#!/bin/sh\nnode scripts/runner.js\n",
            "broken.sh": "#!/bin/sh\necho 'unterminated\n",
            "scripts/runner.js": 'fs.readFileSync(path.join(__dirname, "cases.json"));\n',
            "scripts/cases.json": "[]",
        }

    def test_explicit_python_through_shell_wrapper_scans_dual_language_runner_as_python(self):
        files = self.dual_language_sources()
        cases = (
            ("sh -c 'cd sub/test && python3 runner.py'", "sub/test/runner.py"),
            ("sh -c 'cd sub/test; python3 runner.py'", "sub/test/runner.py"),
            ("sh -c 'python3 sub/test/runner.py'", "sub/test/runner.py"),
            ("sh -c 'cd sub/test && python3 \"run tests.py\"'", "sub/test/run tests.py"),
            ("bash -lc 'cd sub/test && python3 runner.py'", "sub/test/runner.py"),
            ("sh -e -c 'cd sub/test && /usr/bin/python3 -B -W default runner.py'", "sub/test/runner.py"),
            ("cd sub/test && python3 runner.py", "sub/test/runner.py"),
            ("env PYTHONPATH=. python3 sub/test/runner.py", "sub/test/runner.py"),
            ("timeout 120 python3 sub/test/runner.py", "sub/test/runner.py"),
        )
        for command, expected_runner in cases:
            with self.subTest(command=command):
                found = self.definition(files, command)
                self.assertEqual("", found.boundary)
                self.assertIn(expected_runner, found.paths)
                self.assertIn("sub/test/test_calc.py", found.paths)
                self.assertNotIn("calc.py", found.paths)

    def test_direct_python_and_other_explicit_interpreters_override_polyglot_shebang(self):
        files = self.dual_language_sources()
        for command, expected_runner in (
            ("python3 runner.py", "runner.py"),
            ("python3 sub/test/runner.py", "sub/test/runner.py"),
            ("/opt/venv/bin/python3 runner.py", "runner.py"),
            ("/usr/bin/python3.12 -uB -Wdefault sub/test/runner.py", "sub/test/runner.py"),
            ("ruby polyglot.rb", "polyglot.rb"),
        ):
            with self.subTest(command=command):
                found = self.definition(files, command)
                self.assertEqual("", found.boundary)
                self.assertIn(expected_runner, found.paths)
                self.assertIn("sub/test/test_calc.py", found.paths)
                self.assertNotIn("calc.py", found.paths)

        # Explicit `node` overrides a polyglot `#!/bin/sh` shebang AND still scans JS inputs.
        found_js = self.definition(files, "node polyglot.js")
        self.assertEqual("", found_js.boundary)
        self.assertTrue({"polyglot.js", "scripts/cases.json"} <= found_js.paths)

        # Direct _shell_script API respects an explicit interpreter and fails closed on computed ones.
        polyglot = files["sub/test/runner.py"]
        self.assertFalse(verify._shell_script("sub/test/runner.py", polyglot, interpreter="python3"))
        self.assertTrue(verify._shell_script("scripts/run_all", "node list.js\n", interpreter="sh"))
        self.assertTrue(verify._shell_script("sub/test/runner.py", polyglot, interpreter="$PYTHON"))
        self.assertFalse(
            verify._shell_script("sub/test/runner.py", "#!/usr/bin/env python3\n# import (x)\n", interpreter=None)
        )

    def test_genuine_shell_scripts_stay_scanned_as_shell_and_protected(self):
        files = self.dual_language_sources()
        for command, expected_script in (
            ("sh runner.sh", "runner.sh"),
            ("./runner.sh", "runner.sh"),
            ("sh -c 'cd sub && ./runner.sh'", "sub/runner.sh"),
            ("sh scripts/run_all", "scripts/run_all"),
            ("python3 sub/test/runner.py helper.sh", "helper.sh"),
        ):
            with self.subTest(command=command):
                found = self.definition(files, command)
                self.assertEqual("", found.boundary)
                self.assertTrue({expected_script, "scripts/runner.js", "scripts/cases.json"} <= found.paths)

        # Dual invocation: invoking a polyglot file as Python AND as shell must still scan it as shell.
        dual = self.definition(files, "python3 sub/test/runner.py && sh sub/test/runner.py")
        self.assertIn("could not be parsed", dual.boundary)
        broken = self.definition(files, "sh broken.sh")
        self.assertIn("could not be parsed", broken.boundary)

    def test_unresolved_and_computed_invocations_still_fail_closed(self):
        files = self.dual_language_sources()
        for command, fragment in (
            ("$PYTHON sub/test/runner.py", "could not be parsed"),
            ("$DIR/python3 sub/test/runner.py", "could not be parsed"),
            ("cd $DIR && python3 runner.py", "computed"),
            ("sh -c 'cd $DIR && python3 runner.py'", "computed"),
            ("./sub/test/runner.py", "could not be parsed"),
            ("sh sub/test/runner.py", "could not be parsed"),
            ("python3 --unknown-flag sub/test/runner.py", "could not be parsed"),
            ("node polyglot_dynamic.js", "computed path"),
        ):
            with self.subTest(command=command):
                found = self.definition(files, command)
                self.assertIn(fragment, found.boundary)

    def test_shell_c_trailing_args_comments_and_option_forms_stay_sound(self):
        files = self.dual_language_sources()
        # Trailing $0/$1 args after `sh -c <cmd>` must never be parsed as a fresh command or `cd`.
        for command in (
            "sh -c 'sh \"$1\"' python3 helper.sh",
            "sh -c 'sh \"$2\"' env python3 helper.sh",
            "sh -c 'echo ok' cd /etc && node scripts/runner.js",
            "sh commented.sh",
            "sh -c -- 'node scripts/runner.js'",
            "sh -c -e 'node scripts/runner.js'",
            "bash -eo pipefail -c 'node scripts/runner.js'",
            "bash -ceo pipefail 'node scripts/runner.js'",
            "sh -c -o errexit 'node scripts/runner.js'",
            "time sh -c 'node scripts/runner.js'",
            "nice sh -c 'node scripts/runner.js'",
            "if true; then sh -c 'node scripts/runner.js' ; fi",
            "! sh -c 'node scripts/runner.js'",
            "> out.txt sh -c 'node scripts/runner.js'",
            "time sh -c 'sh \"$1\"' python3 helper.sh",
        ):
            with self.subTest(command=command):
                found = self.definition(files, command)
                self.assertEqual("", found.boundary)
                self.assertTrue({"scripts/runner.js", "scripts/cases.json"} <= found.paths)

        # Arguments to an already-recognized non-shell interpreter are not expanded as `sh -c`.
        py_with_sh_c_arg = self.definition(files, "python3 sub/test/runner.py sh -c 'cd $BAD'")
        self.assertEqual("", py_with_sh_c_arg.boundary)
        self.assertIn("sub/test/runner.py", py_with_sh_c_arg.paths)

        # Unsupported or malformed options around `-c` (or unrecognized wrapper flags before `-c`)
        # must fail closed rather than leave the script unparsed.
        for command in (
            "bash --rcfile foo -c 'node scripts/runner.js'",
            "bash -c --rcfile foo 'node scripts/runner.js'",
            "sh -Z -c 'node scripts/runner.js'",
            "sh -c",
            "sh -c --",
            "timeout -sTERM 60 sh -c 'node scripts/runner.js'",
            "env -C scripts sh -c 'node runner.js'",
            "nice env -C scripts sh -c 'node runner.js'",
        ):
            with self.subTest(fail_closed=command):
                found = self.definition(files, command)
                self.assertIn("could not be parsed", found.boundary)

    def test_optional_exit_unknown_and_post_wrapper_assignment_flags_fail_closed(self):
        files = self.dual_language_sources()
        # Optional-arg, cwd-changing, exit-only, unknown --flag=val, and post-wrapper assignments
        # must never advance onto and mask a shell script argument (`helper.sh`).
        for command in (
            "ruby -x plain.rb helper.sh",
            "perl -x plain.pl helper.sh",
            "perl -d plain.pl helper.sh",
            "ruby -W plain.rb helper.sh",
            "ruby -K plain.rb helper.sh",
            "ruby -T plain.rb helper.sh",
            "ruby -F , helper.sh",
            "ruby -C sub helper.sh",
            "ruby --enable=yjit helper.sh",
            "php -S 127.0.0.1:8000 helper.sh",
            "python3 --unknown=1 helper.sh",
            "node --unknown=1 helper.sh",
            "python3 -V helper.sh",
            "python3 --version helper.sh",
            "python3 -h helper.sh",
            "python3 --help helper.sh",
            "node -v helper.sh",
            "node --version helper.sh",
            "perl -v helper.sh",
            "exec FOO=1 python3 helper.sh",
            "command FOO=1 python3 helper.sh",
            "timeout 60 FOO=1 python3 helper.sh",
        ):
            with self.subTest(command=command):
                found = self.definition(files, command)
                self.assertEqual("", found.boundary)
                self.assertTrue({"helper.sh", "scripts/runner.js", "scripts/cases.json"} <= found.paths)

        # Same forms targeting the polyglot runner must fail closed (not trust the unverified invocation).
        for command in (
            "python3 --unknown=1 sub/test/runner.py",
            "python3 -V sub/test/runner.py",
            "python3 --version sub/test/runner.py",
            "exec FOO=1 python3 sub/test/runner.py",
            "command FOO=1 python3 sub/test/runner.py",
            "timeout 60 FOO=1 python3 sub/test/runner.py",
            "ruby -C sub polyglot.rb",
        ):
            with self.subTest(polyglot_fail_closed=command):
                found = self.definition(files, command)
                self.assertIn("could not be parsed", found.boundary)

        # Valid assignments before `exec` or after `env` still work.
        for command in (
            "FOO=1 exec python3 sub/test/runner.py",
            "exec env FOO=1 python3 sub/test/runner.py",
            "timeout 60 env FOO=1 python3 sub/test/runner.py",
        ):
            with self.subTest(valid_wrapper=command):
                found = self.definition(files, command)
                self.assertEqual("", found.boundary)
                self.assertIn("sub/test/runner.py", found.paths)

    def test_script_relative_cd_idioms_and_shell_comments(self):
        base_files = {
            **self.dual_language_sources(),
            "runner.js": 'console.log("root");\n',
            "root_runner.js": 'console.log("root");\n',
        }
        # Script-relative `cd` inside a subdirectory script resolves to that script's directory,
        # pinning `scripts/runner.js` rather than root `./runner.js`.
        for idiom in (
            'cd "$(dirname "$0")"',
            'cd "$(dirname -- "$0")"',
            'cd "`dirname "$0"`"',
            'cd "$(dirname "${BASH_SOURCE[0]}")"',
            'cd "$(cd "$(dirname "$0")" && pwd)"',
            'cd -- "$(dirname "$0")"',
        ):
            with self.subTest(subdir_idiom=idiom):
                files = {**base_files, "scripts/run_tests.sh": f"#!/bin/sh\nset -e\n{idiom}\nnode runner.js\n"}
                found = self.definition(files, "sh scripts/run_tests.sh")
                self.assertEqual("", found.boundary)
                self.assertTrue({"scripts/run_tests.sh", "scripts/runner.js", "scripts/cases.json"} <= found.paths)
                self.assertNotIn("runner.js", found.paths)

        # Repo-root script and relative subpath suffixes (`..` and `scripts`).
        root_script = {
            **base_files,
            "run_tests.sh": '#!/bin/sh\nset -e\ncd "$(dirname "$0")"\nnode root_runner.js\n',
        }
        found_root = self.definition(root_script, "sh run_tests.sh")
        self.assertEqual("", found_root.boundary)
        self.assertTrue({"run_tests.sh", "root_runner.js"} <= found_root.paths)

        parent_script = {
            **base_files,
            "scripts/run_parent.sh": '#!/bin/sh\nset -e\ncd "$(dirname "$0")/.."\nnode root_runner.js\n',
        }
        found_parent = self.definition(parent_script, "sh scripts/run_parent.sh")
        self.assertEqual("", found_parent.boundary)
        self.assertTrue({"scripts/run_parent.sh", "root_runner.js"} <= found_parent.paths)
        self.assertNotIn("scripts/runner.js", found_parent.paths)

        subpath_script = {
            **base_files,
            "run_sub.sh": '#!/bin/sh\nset -e\ncd "$(dirname "$0")/scripts"\nnode runner.js\n',
        }
        found_sub = self.definition(subpath_script, "sh run_sub.sh")
        self.assertEqual("", found_sub.boundary)
        self.assertTrue({"run_sub.sh", "scripts/runner.js", "scripts/cases.json"} <= found_sub.paths)

        mixed_subpath_script = {
            **base_files,
            "run_mixed.sh": '#!/bin/sh\nset -e\ncd "$(dirname "$0")"\'/scripts\'\nnode runner.js\n',
        }
        found_mixed = self.definition(mixed_subpath_script, "sh run_mixed.sh")
        self.assertEqual("", found_mixed.boundary)
        self.assertTrue({"run_mixed.sh", "scripts/runner.js", "scripts/cases.json"} <= found_mixed.paths)

        # Top-level `suite_command` and nested `sh -c` have no tracked `$0` script, so they fail closed.
        for command in (
            'cd "$(dirname "$0")" && node root_runner.js',
            'sh -c \'cd "$(dirname "$0")" && node root_runner.js\'',
        ):
            with self.subTest(top_level_fail_closed=command):
                found = self.definition(base_files, command)
                self.assertIn("computed", found.boundary)

        nested_sh_c = {
            **base_files,
            "scripts/nested.sh": '#!/bin/sh\nsh -c \'cd "$(dirname "$0")" && node runner.js\'\n',
        }
        self.assertIn("computed", self.definition(nested_sh_c, "sh scripts/nested.sh").boundary)

        # Genuinely computed or escaping `cd` targets inside a tracked script still fail closed.
        for script_path, cd_line, fragment in (
            ("scripts/bad.sh", 'cd "$COMPUTED"', "computed"),
            ("scripts/bad.sh", 'cd "$(dirname "$0")/$VAR"', "computed"),
            ("scripts/bad.sh", 'cd "$(mktemp -d)"', "computed"),
            ("scripts/bad.sh", 'cd "$(dirname "$0")/foo" extra', "computed"),
            ("scripts/bad.sh", "cd '$(dirname $0)'", "computed"),
            ("scripts/bad.sh", "cd '`dirname $0`'", "computed"),
            ("scripts/bad.sh", "cd '$(dirname ${BASH_SOURCE[0]})'", "computed"),
            ("scripts/bad.sh", "cd '$(cd $(dirname $0) && pwd)'", "computed"),
            ("scripts/bad.sh", "cd '$(dirname $0)'/sub", "computed"),
            ("scripts/bad.sh", "cd \"$(dirname '$0')\"", "computed"),
            ("scripts/bad.sh", 'cd "\\$(dirname \\$0)"', "computed"),
            ("root_escape.sh", 'cd "$(dirname "$0")/.."', "does not name a directory"),
            ("scripts/bad_sub.sh", 'cd "$(dirname "$0")/missing"', "does not name a directory"),
        ):
            with self.subTest(bad_cd=cd_line, script=script_path):
                files = {**base_files, script_path: f"#!/bin/sh\n{cd_line}\nnode runner.js\n"}
                found = self.definition(files, f"sh {script_path}")
                self.assertIn(fragment, found.boundary)

        # Word-initial `#` comments containing `;`, `|`, `cd "$BAD"` never trigger false failures,
        # while quoted, escaped, and mid-word `#` never swallow following commands.
        for label, body in (
            ("semicolon_cd", '#!/bin/sh\n# comment; cd "$BAD"\nnode scripts/runner.js\n'),
            ("pipe_sh_c", "#!/bin/sh\n# echo a | sh -c bad\nnode scripts/runner.js\n"),
            ("inline_trailing", '#!/bin/sh\nnode scripts/runner.js # trailing; cd "$BAD"\n'),
            ("double_quoted_hash", '#!/bin/sh\necho "#bypass" && node scripts/runner.js\n'),
            ("single_quoted_hash", "#!/bin/sh\necho '#bypass' && node scripts/runner.js\n"),
            ("escaped_hash", "#!/bin/sh\necho \\#bypass && node scripts/runner.js\n"),
            ("mid_word_hash", "#!/bin/sh\necho foo#bar && node scripts/runner.js\n"),
            ("cmdsub_nested_dquote", '#!/bin/sh\necho "$(echo "x #")" && node scripts/runner.js\n'),
            ("backtick_nested_dquote", '#!/bin/sh\necho "`echo "x #"`" && node scripts/runner.js\n'),
            ("param_nested_dquote", '#!/bin/sh\necho "${FOO:-"x #"}" && node scripts/runner.js\n'),
            (
                "multiline_cmdsub_nested_dquote",
                '#!/bin/sh\necho "$(echo "x\n# inside nested quote\n")" && node scripts/runner.js\n',
            ),
            (
                "multiline_cmdsub_closing_line",
                '#!/bin/sh\necho "$(echo "x\n# inside nested quote")" && node scripts/runner.js\n',
            ),
            (
                "multiline_case_in_cmdsub",
                '#!/bin/sh\necho "$(case x in\nx) echo "a\n# inside" ;; esac)" && node scripts/runner.js\n',
            ),
        ):
            with self.subTest(comment_case=label):
                files = {**base_files, "scripts/comment_check.sh": body}
                found = self.definition(files, "sh scripts/comment_check.sh")
                self.assertEqual("", found.boundary)
                self.assertTrue({"scripts/comment_check.sh", "scripts/runner.js", "scripts/cases.json"} <= found.paths)

        # ANSI-C `$'...'` containing `#` must never strip trailing commands into a false empty boundary.
        for label, body in (
            ("ansi_c_unbalanced_shlex", "#!/bin/sh\necho $'a\\' # ' && node scripts/runner.js\n"),
            ("ansi_c_escaped_trailing", "#!/bin/sh\necho $'a\\' # \\'' && node scripts/runner.js\n"),
        ):
            with self.subTest(ansi_case=label):
                files = {**base_files, "scripts/ansi_check.sh": body}
                found = self.definition(files, "sh scripts/ansi_check.sh")
                # Must either fail closed OR retain scripts/runner.js — never drop scripts/runner.js silently.
                self.assertTrue(
                    bool(found.boundary) or {"scripts/runner.js", "scripts/cases.json"} <= found.paths,
                    found,
                )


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
