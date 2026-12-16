"""Real-command controls for #652 G9, G10 and G11."""

import os
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest import mock

import autocode_verify as verify

from tests.test_base_definition_proof import CALC, CALC_TEST, FIXED, LABEL, OTHER_TEST, change, manifest, seed
from tests.test_verify import Project


@unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "Node and npm are required")
class DefinitionRefusalTests(unittest.TestCase):
    def project(self, files, candidate):
        project = Project(files)
        self.addCleanup(project.close)
        project.write(candidate)
        return project

    def verify(self, project, *, suite="npm test --silent", **options):
        framework = verify.detect_framework(project.root)
        base = verify.baseline(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=suite,
            timeout=120,
        )
        self.assertEqual("passing", base["health"], base)
        return verify.verify(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=suite,
            base_suite=base,
            timeout=120,
            **options,
        )

    def test_g9_unrelated_scripts_do_not_refuse_a_correct_feature(self):
        scripts = {
            "start": "node app.js",
            "build": "cd dist && node build.js",
            "deploy": "cd $DEST && node deploy.js",
            "description": "echo don't",
        }
        files = {
            **seed({"test": "node --test", **scripts}),
            "app.js": "require('./unused.js'); require(process.env.APP); import(`./${process.env.APP}.js`);\n",
            "unused.js": "module.exports = 42;\n",
        }
        project = self.project(files, change(FIXED))
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.PASS, result["verdict"], result)

    def test_g9_unrelated_workspace_package_scripts_are_not_roots(self):
        project = self.project(
            {**seed(), "unused/package.json": manifest({"test": "cd $DEST && node run.js"})},
            change(FIXED),
        )
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.PASS, result["verdict"], result)

    def test_g10_product_import_and_export_maps_work_under_the_base_tests(self):
        for field, specifier, value in (
            ("imports", "#ops", {"#ops": "./ops.js"}),
            ("exports", "calc/ops", {"./ops": "./ops.js"}),
        ):
            with self.subTest(field=field):
                candidate = change(
                    "exports.add = require('" + specifier + "').add;\nexports.mul = (a, b) => a * b;\n",
                    **{"ops.js": CALC, "package.json": manifest({"test": "node --test"}, **{field: value})},
                )
                project = self.project(seed({"test": "node --test test/calc.test.js"}), candidate)
                result = self.verify(project, new_behavior=True)
                self.assertEqual(verify.PASS, result["verdict"], result)
                self.assertEqual(0, result["checks"][LABEL]["exit_code"], result)

    def test_g11_unchanged_definition_does_not_execute_a_third_suite(self):
        project = self.project(seed(), {"calc.js": CALC + "// unchanged behavior\n"})
        result = self.verify(project, preserve_only=True)
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertNotIn(LABEL, result["checks"], result)

    def test_g11_an_already_failed_regression_does_not_run_an_extra_suite(self):
        project = self.project(seed(), {"calc.js": FIXED, "test/calc.test.js": CALC_TEST + "// same test\n"})
        result = self.verify(project)
        self.assertEqual(verify.FAIL, result["verdict"], result)
        self.assertNotIn(LABEL, result["checks"], result)

    def test_g10_loading_maps_cannot_redirect_the_base_runner_selector(self):
        runner = (
            "require('child_process').execSync('node --test ' + require('#selector').join(' '), {stdio:'inherit'});\n"
        )
        project = self.project(
            {
                **seed({"test": "node run.js"}, imports={"#selector": "./old-list.js"}),
                "run.js": runner,
                "old-list.js": "module.exports = ['test/calc.test.js'];\n",
            },
            change(
                **{
                    "package.json": manifest({"test": "node run.js"}, imports={"#selector": "./new-list.js"}),
                    "new-list.js": "module.exports = ['test/feature.test.js'];\n",
                }
            ),
        )
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.UNVERIFIED, result["verdict"], result)
        self.assertTrue(any("loading fields" in reason for reason in result["unverified"]), result)

    def test_g10_loading_maps_cannot_redirect_indirect_runner_selectors(self):
        dispatch = "require('child_process').execSync('node --test ' + list.join(' '), {stdio:'inherit'});\n"
        variable = "const target = '#selector'; const list = require(target);\n" + dispatch
        runners = {
            "variable": variable,
            "alias": "const load = require; const list = load('#selector');\n" + dispatch,
            "createRequire": "const load = require('node:module').createRequire(__filename); const list = load('#selector');\n"
            + dispatch,
            "resolve": "require('child_process').execSync('node --test ' + require.resolve('#old-test'), {stdio:'inherit'});\n",
            "inline": variable,
        }
        for name, runner in runners.items():
            with self.subTest(runner=name):
                scripts = {"test": "node -e " + shlex.quote(runner) if name == "inline" else "node run.js"}
                before = {"#selector": "./old-list.js", "#old-test": "./test/calc.test.js"}
                after = {"#selector": "./new-list.js", "#old-test": "./test/other.test.js"}
                project = self.project(
                    {
                        **seed(scripts, imports=before),
                        "run.js": runner,
                        "old-list.js": "module.exports = ['test/calc.test.js'];\n",
                        "new-list.js": "module.exports = ['test/other.test.js'];\n",
                        "test/other.test.js": OTHER_TEST,
                    },
                    change(**{"package.json": manifest(scripts, imports=after)}),
                )
                result = self.verify(project, new_behavior=True)
                self.assertEqual(verify.UNVERIFIED, result["verdict"], result)
                self.assertTrue(any("loading fields" in reason for reason in result["unverified"]), result)

    def test_g10_package_type_cannot_disable_old_assertions(self):
        scripts = {"test": "node test/old.js"}
        project = self.project(
            {
                "package.json": manifest(scripts, type="commonjs"),
                "calc.cjs": CALC,
                "test/old.js": "if (typeof module === 'object') require('assert').equal(require('../calc.cjs').add(2, 3), 5);\n",
            },
            {
                "package.json": manifest(scripts, type="module"),
                "calc.cjs": "exports.add = (a, b) => a - b; exports.mul = (a, b) => a * b;\n",
                "test/feature.test.cjs": "const test = require('node:test'), assert = require('node:assert/strict'); test('mul', () => assert.equal(require('../calc.cjs').mul(2, 3), 6));\n",
            },
        )
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.FAIL, result["verdict"], result)
        self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)

    def test_g10_loading_maps_cannot_replace_an_old_test_assertion_helper(self):
        scripts = {"test": "node --test"}
        for imported in ("#check", "../helper.cjs"):
            with self.subTest(imported=imported):
                project = self.project(
                    {
                        **seed(scripts, imports={"#check": "./check.cjs"}),
                        "check.cjs": "module.exports = require('node:assert/strict');\n",
                        "helper.cjs": "module.exports = require('#check');\n",
                        "noop.cjs": "exports.equal = () => {};\n",
                        "test/calc.test.js": CALC_TEST.replace("node:assert/strict", imported),
                    },
                    change(**{"package.json": manifest(scripts, imports={"#check": "./noop.cjs"})}),
                )
                result = self.verify(project, new_behavior=True)
                self.assertEqual(verify.UNVERIFIED, result["verdict"], result)
                self.assertTrue(any("loading fields" in reason for reason in result["unverified"]), result)

    def test_g9_nested_scripts_and_hooks_still_retain_the_base_selector(self):
        scripts = {"test": "npm run unit", "preunit": "node setup.js", "unit": "node --test"}
        setup = "require('fs').writeFileSync('test/calc.test.js', '');\n"
        project = self.project(
            {**seed(scripts), "setup.js": "// baseline setup\n"},
            change(**{"setup.js": setup}),
        )
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.FAIL, result["verdict"], result)
        self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)

    def test_g9_static_template_product_imports_are_understood(self):
        runner = "require(`./calc.js`); require('child_process').execSync('node --test', {stdio:'inherit'});\n"
        project = self.project({**seed({"test": "node run.js"}), "run.js": runner}, change(FIXED))
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.PASS, result["verdict"], result)

    def test_g9_unchanged_selector_outside_exec_does_not_refuse_known_product_changes(self):
        runner = "const list = require('./selector.js'); require('child_process').execSync('node --test ' + list.join(' '), {stdio:'inherit'});\n"
        project = self.project(
            {
                **seed({"test": "node run.js"}),
                "run.js": runner,
                "selector.js": "module.exports = ['test/calc.test.js'];\n",
            },
            change(FIXED),
        )
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertEqual(0, result["checks"][LABEL]["exit_code"], result)

    def test_g11_added_tests_still_trigger_the_retained_definition(self):
        runner = "const fs = require('fs'), path = require('path'); for (const name of fs.readdirSync('test').filter(n => n.endsWith('.test.js')).sort()) require(path.resolve('test', name));\n"
        old = "const assert = require('assert'); assert.equal(require('../calc.js').add(2, 3), 5);\n"
        early = "const assert = require('assert'); assert.equal(require('../calc.js').mul(2, 3), 6); process.exit(0);\n"
        project = self.project(
            {**seed({"test": "node run.js"}), "run.js": runner, "test/calc.test.js": old},
            {"calc.js": "exports.add = (a, b) => a - b; exports.mul = (a, b) => a * b;\n", "test/aaa.test.js": early},
        )
        result = self.verify(project, new_behavior=True)
        self.assertEqual(verify.FAIL, result["verdict"], result)
        self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)


class DefinitionCostTests(unittest.TestCase):
    def test_custom_python_command_cannot_hide_an_edited_old_assertion(self):
        project = Project(
            {
                "calc.py": "def add(a, b): return a + b\n",
                "test_old.py": "import unittest\nfrom calc import add\nassert add(2, 3) == 5\n",
            }
        )
        self.addCleanup(project.close)
        project.write(
            {
                "calc.py": "def add(a, b): return a - b\ndef mul(a, b): return a * b\n",
                "test_old.py": "import unittest\n# old assertion removed\n",
                "test_feature.py": "import unittest\nimport calc\nclass Feature(unittest.TestCase):\n def test_mul(self): self.assertEqual(calc.mul(2, 3), 6)\n",
            }
        )
        framework = verify.detect_framework(project.root)
        suite = "python3 -c 'import test_old'"
        base = verify.baseline(project.root, project.base, project.evidence, framework=framework, suite_command=suite)
        self.assertEqual("passing", base["health"], base)
        result = verify.verify(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=suite,
            regression_command="python3 -m unittest -v test_feature",
            base_suite=base,
            new_behavior=True,
        )
        self.assertEqual(verify.FAIL, result["verdict"], result)
        self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_unknown_javascript_layout_cannot_skip_the_retained_suite(self):
        project = Project(
            {
                "calc.jsx": "exports.add = (a, b) => a + b;\n",
                "test/old.jsx": "require('assert').equal(require('../calc.jsx').add(2, 3), 5);\n",
            }
        )
        self.addCleanup(project.close)
        project.write(
            {
                "calc.jsx": "exports.add = (a, b) => a - b; exports.mul = (a, b) => a * b;\n",
                "test/old.jsx": "// deselected old behavior\n",
                "test/feature.jsx": "require('assert').equal(require('../calc.jsx').mul(2, 3), 6);\n",
            }
        )
        suite = "node -e \"require('./test/old.jsx')\""
        regression = "node -e \"require('./test/feature.jsx')\""
        base = verify.baseline(project.root, project.base, project.evidence, framework=None, suite_command=suite)
        self.assertEqual("passing", base["health"], base)
        result = verify.verify(
            project.root,
            project.base,
            project.evidence,
            suite_command=suite,
            regression_command=regression,
            base_suite=base,
            new_behavior=True,
        )
        self.assertEqual(verify.FAIL, result["verdict"], result)
        self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)

    def test_g11_unchanged_python_definition_does_not_run_an_extra_suite(self):
        project = Project(
            {
                "calc.py": "def add(a, b): return a + b\n",
                "test_calc.py": "import unittest\nfrom calc import add\nclass T(unittest.TestCase):\n def test_add(self): self.assertEqual(add(2, 3), 5)\n",
            }
        )
        self.addCleanup(project.close)
        project.write({"calc.py": "def add(a, b): return b + a\n"})
        framework = verify.detect_framework(project.root)
        suite = "python3 -c 'from calc import add; assert add(2, 3) == 5'"
        base = verify.baseline(project.root, project.base, project.evidence, framework=framework, suite_command=suite)
        self.assertEqual("passing", base["health"], base)
        result = verify.verify(
            project.root,
            project.base,
            project.evidence,
            framework=framework,
            suite_command=suite,
            base_suite=base,
            preserve_only=True,
        )
        self.assertEqual(verify.PASS, result["verdict"], result)
        self.assertNotIn(LABEL, result["checks"], result)

    def test_g11_reads_many_test_blobs_with_one_git_process(self):
        files = {f"test/t{index}.test.js": "require('../calc.js');\n" for index in range(60)}
        project = Project({**seed(), **files})
        self.addCleanup(project.close)
        real_popen, commands = subprocess.Popen, []

        def popen(*args, **kwargs):
            commands.append(args[0])
            return real_popen(*args, **kwargs)

        with mock.patch.object(subprocess, "Popen", popen):
            definition = verify._base_suite_definition(project.root, project.base, "npm test")
        self.assertFalse(definition.boundary)
        self.assertTrue(set(files) <= definition.paths)
        self.assertLessEqual(len(commands), 6, commands)

    def _dual_language_runner(self, module_name="test_calc"):
        return (
            "#!/bin/sh\n"
            "'''exec' python3 \"$0\" \"$@\" # '''\n"
            "# Do not misread Python comments: import (dynamic), require(x)\n"
            "import sys\n"
            "import unittest\n"
            "from pathlib import Path\n"
            "here = Path(__file__).resolve().parent\n"
            "sys.path.insert(0, str(here.parents[1]))\n"
            "sys.path.insert(0, str(here))\n"
            f"import {module_name} as target\n"
            'if __name__ == "__main__":\n'
            "    suite = unittest.defaultTestLoader.loadTestsFromModule(target)\n"
            "    result = unittest.TextTestRunner().run(suite)\n"
            "    sys.exit(0 if result.wasSuccessful() else 1)\n"
        )

    def _dual_language_seed(self):
        return {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "sub/test/runner.py": self._dual_language_runner("test_calc"),
            "sub/test/test_calc.py": (
                "import unittest\n"
                "from calc import add\n"
                "class CalcTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
            ),
        }

    def _dual_language_feature_test(self):
        return (
            "import sys\n"
            "import unittest\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
            "from calc import mul\n"
            "class FeatureTests(unittest.TestCase):\n"
            "    def test_mul(self):\n"
            "        self.assertEqual(mul(2, 3), 6)\n"
        )

    def _dual_language_commands(self):
        py = shlex.quote(sys.executable)
        return (
            ("direct_python", f"{py} sub/test/runner.py"),
            ("quoted_shell", f"sh -c {shlex.quote(f'{py} sub/test/runner.py')}"),
            ("cd_prefixed_shell", f"sh -c {shlex.quote(f'cd sub/test && {py} runner.py')}"),
        )

    def test_dual_language_python_runner_passes_valid_change_across_invocation_styles(self):
        py = shlex.quote(sys.executable)
        regression = f"{py} -m unittest -v sub/test/test_feature.py"
        for label, suite in self._dual_language_commands():
            with self.subTest(invocation=label):
                project = Project(self._dual_language_seed())
                self.addCleanup(project.close)
                project.write(
                    {
                        "calc.py": "def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n",
                        "sub/test/test_feature.py": self._dual_language_feature_test(),
                    }
                )
                base = verify.baseline(
                    project.root, project.base, project.evidence, framework=None, suite_command=suite
                )
                self.assertEqual("passing", base["health"], base)
                result = verify.verify(
                    project.root,
                    project.base,
                    project.evidence,
                    suite_command=suite,
                    regression_command=regression,
                    base_suite=base,
                    new_behavior=True,
                )
                self.assertEqual(verify.PASS, result["verdict"], result)
                self.assertEqual(0, result["checks"][LABEL]["exit_code"], result)

    def test_dual_language_python_runner_refuses_broken_imported_test_dependency(self):
        py = shlex.quote(sys.executable)
        regression = f"{py} -m unittest -v sub/test/test_feature.py"
        broken_calc = "def add(a, b):\n    return a - b\ndef mul(a, b):\n    return a * b\n"
        tamper_variants = (
            (
                "runner_narrowed",
                {"sub/test/runner.py": ("#!/bin/sh\n'''exec' python3 \"$0\" \"$@\" # '''\nimport sys\nsys.exit(0)\n")},
            ),
            (
                "test_weakened",
                {
                    "sub/test/test_calc.py": (
                        "import unittest\n"
                        "class CalcTests(unittest.TestCase):\n"
                        "    def test_add(self):\n"
                        "        self.assertTrue(True)\n"
                    )
                },
            ),
        )
        for label, suite in self._dual_language_commands():
            for variant, tampered in tamper_variants:
                with self.subTest(invocation=label, variant=variant):
                    project = Project(self._dual_language_seed())
                    self.addCleanup(project.close)
                    project.write(
                        {
                            "calc.py": broken_calc,
                            "sub/test/test_feature.py": self._dual_language_feature_test(),
                            **tampered,
                        }
                    )
                    base = verify.baseline(
                        project.root, project.base, project.evidence, framework=None, suite_command=suite
                    )
                    self.assertEqual("passing", base["health"], base)
                    result = verify.verify(
                        project.root,
                        project.base,
                        project.evidence,
                        suite_command=suite,
                        regression_command=regression,
                        base_suite=base,
                        new_behavior=True,
                    )
                    self.assertEqual(0, result["checks"]["suite_on_candidate"]["exit_code"], result)
                    self.assertEqual(verify.FAIL, result["verdict"], result)
                    self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)
                    self.assertTrue(any("base suite definition" in reason for reason in result["failures"]), result)

    def test_genuine_shell_script_runner_still_catches_hidden_break(self):
        py = shlex.quote(sys.executable)
        regression = f"{py} -m unittest -v test_feature"
        selector_base = (
            "import sys, unittest, test_calc\n"
            "res = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromModule(test_calc))\n"
            "sys.exit(0 if res.wasSuccessful() else 1)\n"
        )
        selector_narrowed = "import sys\nsys.exit(0)\n"
        cases = (
            ("sh_runner", "sh runner.sh", "runner.sh", f"#!/bin/sh\n{py} selector.py\n"),
            ("direct_exec", "./runner.sh", "runner.sh", f"#!/bin/sh\n{py} selector.py\n"),
            (
                "cd_prefixed_exec",
                "sh -c 'cd sub && ./runner.sh'",
                "sub/runner.sh",
                f"#!/bin/sh\ncd .. && {py} selector.py\n",
            ),
        )
        for label, suite, script_path, script_body in cases:
            with self.subTest(invocation=label):
                project = Project(
                    {
                        "calc.py": "def add(a, b):\n    return a + b\n",
                        "selector.py": selector_base,
                        script_path: script_body,
                        "test_calc.py": (
                            "import unittest\n"
                            "from calc import add\n"
                            "class CalcTests(unittest.TestCase):\n"
                            "    def test_add(self):\n"
                            "        self.assertEqual(add(2, 3), 5)\n"
                        ),
                    }
                )
                self.addCleanup(project.close)
                os.chmod(project.root / script_path, 0o755)
                for args in (
                    ("add", script_path),
                    ("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "chmod"),
                ):
                    subprocess.run(["git", *args], cwd=project.root, check=True, capture_output=True)
                project.base = subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=project.root, check=True, capture_output=True, text=True
                ).stdout.strip()
                project.write(
                    {
                        "calc.py": "def add(a, b):\n    return a - b\ndef mul(a, b):\n    return a * b\n",
                        "selector.py": selector_narrowed,
                        "test_feature.py": (
                            "import unittest\n"
                            "from calc import mul\n"
                            "class FeatureTests(unittest.TestCase):\n"
                            "    def test_mul(self):\n"
                            "        self.assertEqual(mul(2, 3), 6)\n"
                        ),
                    }
                )
                base = verify.baseline(
                    project.root, project.base, project.evidence, framework=None, suite_command=suite
                )
                self.assertEqual("passing", base["health"], base)
                result = verify.verify(
                    project.root,
                    project.base,
                    project.evidence,
                    suite_command=suite,
                    regression_command=regression,
                    base_suite=base,
                    new_behavior=True,
                )
                self.assertEqual(0, result["checks"]["suite_on_candidate"]["exit_code"], result)
                self.assertEqual(verify.FAIL, result["verdict"], result)
                self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)
                self.assertTrue(any("base suite definition" in reason for reason in result["failures"]), result)

    def test_shell_c_positional_args_and_optional_flags_cannot_mask_shell_helper(self):
        py = shlex.quote(sys.executable)
        regression = f"{py} -m unittest -v test_feature"
        selector_base = (
            "import sys, unittest, test_calc\n"
            "res = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromModule(test_calc))\n"
            "sys.exit(0 if res.wasSuccessful() else 1)\n"
        )
        cases = [
            ("sh_c_pos_arg", "sh -c 'sh \"$1\"' python3 helper.sh", {}),
            ("sh_c_pos_arg_env", "sh -c 'sh \"$2\"' env python3 helper.sh", {}),
            ("time_sh_c", f"time sh -c '{py} selector.py'", {}),
            ("if_then_sh_c", f"if true; then sh -c '{py} selector.py' ; fi", {}),
            ("time_sh_c_pos_arg", "time sh -c 'sh \"$1\"' python3 helper.sh", {}),
            (
                "nested_dquote_hash_cmdsub",
                "sh nested_hash.sh",
                {"nested_hash.sh": f'#!/bin/sh\necho "$(echo "x #")" && {py} selector.py\n'},
            ),
        ]
        if shutil.which("ruby"):
            cases.append(
                (
                    "ruby_opt_x",
                    "ruby -x runner.rb helper.sh",
                    {"runner.rb": "#!ruby\nexit(system('sh', ARGV[0]) ? 0 : 1)\n"},
                )
            )
        if shutil.which("perl"):
            cases.append(
                (
                    "perl_opt_x",
                    "perl -x runner.pl helper.sh",
                    {"runner.pl": "#!perl\nexit(system('sh', $ARGV[0]) == 0 ? 0 : 1);\n"},
                )
            )
        for label, suite, extra in cases:
            with self.subTest(invocation=label):
                project = Project(
                    {
                        "calc.py": "def add(a, b):\n    return a + b\n",
                        "selector.py": selector_base,
                        "helper.sh": f"#!/bin/sh\n{py} selector.py\n",
                        "test_calc.py": (
                            "import unittest\n"
                            "from calc import add\n"
                            "class CalcTests(unittest.TestCase):\n"
                            "    def test_add(self):\n"
                            "        self.assertEqual(add(2, 3), 5)\n"
                        ),
                        **extra,
                    }
                )
                self.addCleanup(project.close)
                project.write(
                    {
                        "calc.py": "def add(a, b):\n    return a - b\ndef mul(a, b):\n    return a * b\n",
                        "selector.py": "import sys\nsys.exit(0)\n",
                        "test_feature.py": (
                            "import unittest\n"
                            "from calc import mul\n"
                            "class FeatureTests(unittest.TestCase):\n"
                            "    def test_mul(self):\n"
                            "        self.assertEqual(mul(2, 3), 6)\n"
                        ),
                    }
                )
                base = verify.baseline(
                    project.root, project.base, project.evidence, framework=None, suite_command=suite
                )
                self.assertEqual("passing", base["health"], base)
                result = verify.verify(
                    project.root,
                    project.base,
                    project.evidence,
                    suite_command=suite,
                    regression_command=regression,
                    base_suite=base,
                    new_behavior=True,
                )
                self.assertEqual(0, result["checks"]["suite_on_candidate"]["exit_code"], result)
                self.assertEqual(verify.FAIL, result["verdict"], result)
                self.assertNotEqual(0, result["checks"][LABEL]["exit_code"], result)
                self.assertTrue(any("base suite definition" in reason for reason in result["failures"]), result)


if __name__ == "__main__":
    unittest.main()
