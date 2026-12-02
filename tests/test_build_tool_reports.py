"""A Maven, Gradle or PHPUnit project's own suite runs a changed test file, and its reports name each test (#4364).

These build tools choose tests by class and run every test class of the project. They could not be given a
test file, so the acceptance proof, which runs the Tester's new tests on today's code, refused every such
project with "no test command runs these files" and asked the person for a --test-command. The tools here
stand in for each build tool: they write the JUnit XML the real one writes, where it writes it, and fail.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import autocode_verify as verify
from autocode_test_framework import Framework

# What a build tool's run leaves: one passing existing test and the new one failing on today's code.
REPORT = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<testsuite name="example.PagerTest" tests="2" errors="0" skipped="0" failures="1" time="0.01">\n'
    '<testcase name="test_c2_exact_pages" classname="example.PagerTest" time="0.001"/>\n'
    '<testcase name="test_c1_partial_page" classname="example.PagerTest" time="0.001">'
    '<failure message="expected 3" type="java.lang.AssertionError">trace</failure></testcase>\n'
    "</testsuite>\n"
)
TOOL = textwrap.dedent(
    """\
    #!{python}
    import sys
    from pathlib import Path
    report = Path({report!r}) if {report!r} else Path(sys.argv[sys.argv.index("--log-junit") + 1])
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text({xml!r})
    sys.exit(1)
    """
)

PROJECTS = {
    # build tool: (files of the project, the tool's path, where it writes its report, the changed test file)
    "maven": (
        {"pom.xml": "<project/>\n"},
        "bin/mvn",
        "target/surefire-reports/TEST-example.PagerTest.xml",
        "src/test/java/example/PagerTest.java",
    ),
    "gradle": (
        {"build.gradle": "plugins { id 'java' }\n"},
        "bin/gradle",
        "build/test-results/test/TEST-example.PagerTest.xml",
        "src/test/kotlin/example/PagerTest.kt",
    ),
    "phpunit": (
        {"composer.json": '{"require-dev": {"phpunit/phpunit": "^11"}}\n', "phpunit.xml": "<phpunit/>\n"},
        "vendor/bin/phpunit",
        "",
        "tests/PagerTest.php",
    ),
}


class BuildToolSuiteTests(unittest.TestCase):
    def project(self, kind):
        files, tool, report, test = PROJECTS[kind]
        root = Path(tempfile.mkdtemp(prefix=f"build-tool-report-{kind}-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(root)], check=False)
        workspace = root / "project"
        for name, text in {**files, test: "// the existing test\n"}.items():
            (workspace / name).parent.mkdir(parents=True, exist_ok=True)
            (workspace / name).write_text(text)
        where = workspace if tool.startswith("vendor/") else root
        script = where / tool
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(
            TOOL.format(python=sys.executable, report=report, xml=REPORT),
        )
        script.chmod(0o755)
        subprocess.run(["git", "init", "-q", str(workspace)], check=True)
        subprocess.run(["git", "-C", str(workspace), "add", "-A"], check=True)
        identity = ["-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "-C", str(workspace), *identity, "commit", "-q", "-m", "base"], check=True)
        (workspace / test).write_text("// the existing test and the Tester's new one\n")
        run_dir = root / "run"
        run_dir.mkdir()
        return workspace, run_dir, root / "bin", test

    def test_the_suite_runs_a_changed_test_file_and_names_each_test(self):
        for kind in PROJECTS:
            with self.subTest(kind=kind):
                workspace, run_dir, bin_dir, test = self.project(kind)
                path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
                with mock.patch.dict(os.environ, {"PATH": path}):
                    receipt = verify.scratch_run(workspace, run_dir, tests=[test], acceptance_preflight=True)
                self.assertEqual("", receipt["error"], receipt)
                self.assertEqual(1, receipt["exit_code"], receipt)
                results = receipt["results"]
                self.assertEqual(["example.PagerTest::test_c2_exact_pages"], results["passed"], receipt)
                self.assertEqual(["example.PagerTest::test_c1_partial_page"], results["failed"], receipt)

    def test_only_its_own_test_source_is_given_to_the_suite(self):
        for kind, (_, _, _, test) in PROJECTS.items():
            framework = Framework(kind, f"{kind} test")
            with self.subTest(kind=kind):
                self.assertEqual(f"{kind} test", framework.targeted([test, "README.md"]))
                self.assertIsNone(framework.targeted(["test_pager.py", "pager.test.js"]))


if __name__ == "__main__":
    unittest.main()
