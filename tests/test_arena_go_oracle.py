"""Go oracle requires actual named test execution before accepting a score."""

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
path = ROOT / "arena/cases/go-http2-hung-reset-health/oracle.py"
spec = importlib.util.spec_from_file_location("arena_go_oracle", path)
oracle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oracle)

lru_path = ROOT / "arena/cases/golang-lru-expirable-package/oracle.py"
lru_spec = importlib.util.spec_from_file_location("arena_golang_lru_oracle", lru_path)
lru_oracle = importlib.util.module_from_spec(lru_spec)
lru_spec.loader.exec_module(lru_oracle)


class NamedOutcomeTests(unittest.TestCase):
    def result(self, output, exit_code=0, timed_out=False):
        return {"output": output, "returncode": exit_code, "timeout": timed_out}

    def test_actual_named_pass_and_failure_are_scored(self):
        for outcome, code in (("PASS", 0), ("FAIL", 1)):
            with self.subTest(outcome=outcome):
                text = f"=== RUN   TestHealth\n--- {outcome}: TestHealth (0.01s)\n{outcome}\n"
                self.assertEqual((outcome, None), oracle.named_test_outcome("TestHealth", self.result(text, code)))

    def test_exit_zero_without_requested_execution_is_an_error(self):
        for text in (
            "",
            "PASS\n",
            "=== RUN   TestOther\n--- PASS: TestOther (0.00s)\nPASS\n",
            "--- PASS: TestHealth (0.00s)\n=== RUN   TestHealth\n",
        ):
            with self.subTest(output=text):
                outcome, error = oracle.named_test_outcome("TestHealth", self.result(text))
                self.assertIsNone(outcome)
                self.assertIsNotNone(error)

    def test_skips_duplicates_exit_disagreement_and_timeouts_are_errors(self):
        start = "=== RUN   TestHealth\n"
        end = "--- PASS: TestHealth (0.00s)\n"
        results = (
            self.result(start + "--- SKIP: TestHealth (0.00s)\n"),
            self.result(start + start + end),
            self.result(start + end + end),
            self.result(start + end, 1),
            self.result(start + "--- FAIL: TestHealth (0.00s)\n", 0),
            self.result(start + end, 0, True),
        )
        for result in results:
            with self.subTest(result=result):
                outcome, error = oracle.named_test_outcome("TestHealth", result)
                self.assertIsNone(outcome)
                self.assertIsNotNone(error)


class GolangLruSourceCheckTests(unittest.TestCase):
    def test_source_checks_ignore_autocode_bookkeeping_copies(self):
        list_impl = "package list\nfunc (l *LruList[K, V]) moveToFront(e *Entry[K, V]) {}\n"
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "internal/list").mkdir(parents=True)
            (ws / "internal/list/list.go").write_text(list_impl)
            (ws / "simplelru").mkdir()
            (ws / "simplelru/lru.go").write_text("package simplelru\n")
            # AutoCode run/tool-containment scratch inside .autocode holds baseline/verification copies.
            scratch = ws / ".autocode/tool-containment-abc/scratch/orig/simplelru"
            scratch.mkdir(parents=True)
            (scratch / "list.go").write_text(list_impl)
            (scratch / "expirable_lru.go").write_text("package simplelru\ntype ExpirableLRU struct{}\n")

            checks = lru_oracle.source_checks(ws)
            self.assertEqual((True, "still in "), checks["simplelru_has_no_expirable_cache"])
            self.assertEqual((True, "list implementations: internal/list/list.go"), checks["list_written_once"])

            # A real duplicate list outside .autocode is still rejected.
            (ws / "expirable").mkdir()
            (ws / "expirable/list.go").write_text(list_impl)
            failed = lru_oracle.source_checks(ws)
            self.assertFalse(failed["list_written_once"][0])
