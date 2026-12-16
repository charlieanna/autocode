import signal
import subprocess
import sys
import unittest
from fractions import Fraction

from app import Cache


class CacheTests(unittest.TestCase):
    def setUp(self):
        if hasattr(signal, "SIGALRM"):
            previous = signal.signal(signal.SIGALRM, self._on_timeout)
            signal.alarm(5)
            self.addCleanup(signal.signal, signal.SIGALRM, previous)
            self.addCleanup(signal.alarm, 0)

    @staticmethod
    def _on_timeout(_signum, _frame):
        raise AssertionError("operation timed out")

    def test_00_bounded_eviction_terminates(self):
        code = (
            "from app import Cache; c = Cache(1, lambda: 0); c.put('a', 1, 5); c.put('b', 2, 5); assert c.get('b') == 2"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=3)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_store_hit_and_expiry(self):
        now = [0]
        cache = Cache(2, lambda: now[0])
        cache.put("a", "value", 2)
        self.assertEqual(cache.get("a"), "value")
        now[0] = 3
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.get("a", "missing"), "missing")

    def test_large_integer_ttl_with_integer_and_float_clocks(self):
        huge = 10**1000
        now = [0]
        cache = Cache(1, lambda: now[0])
        cache.put("a", "value", huge)
        now[0] = huge - 1
        self.assertEqual(cache.get("a"), "value")
        now[0] = huge
        self.assertIsNone(cache.get("a"))

        now[0] = 0.0
        cache = Cache(1, lambda: now[0])
        cache.put("a", "value", huge)
        now[0] = 1.0
        self.assertEqual(cache.get("a"), "value")

    def test_float_overflow_nonfinite_clock_and_validation(self):
        with self.assertRaises(ValueError):
            Cache(0, lambda: 0)
        now = [0.0]
        cache = Cache(2, lambda: now[0])
        for bad_ttl in (0, -1, float("nan"), float("inf")):
            with self.subTest(bad_ttl=bad_ttl), self.assertRaises(ValueError):
                cache.put("x", 1, bad_ttl)
        cache.put("sub", 1, 0.5)
        self.assertEqual(cache.get("sub"), 1)

        now[0] = 1e308
        overflow = Cache(1, lambda: now[0])
        overflow.put("big", "ok", 1e308)
        self.assertEqual(overflow.get("big"), "ok")
        now[0] = Fraction(10**309)
        self.assertIsNone(overflow.get("big"))

        inf_cache = Cache(1, lambda: float("inf"))
        inf_cache.put("k", 1, 5)
        self.assertIsNone(inf_cache.get("k"))

    def test_lru_eviction_update_recency_and_purge_before_eviction(self):
        now = [0]
        cache = Cache(2, lambda: now[0])
        cache.put("a", 1, 10)
        cache.put("b", 2, 5)
        now[0] = 5
        cache.put("c", 3, 10)
        self.assertEqual((cache.get("a"), cache.get("c")), (1, 3))

        cache.put("c", 30, 10)
        self.assertEqual((len(cache), cache.get("a"), cache.get("c")), (2, 1, 30))
        cache.put("d", 4, 10)
        self.assertEqual((cache.get("a"), cache.get("c"), cache.get("d")), (None, 30, 4))

        self.assertEqual(cache.get("c"), 30)
        cache.put("e", 5, 10)
        self.assertEqual((cache.get("d"), cache.get("c"), cache.get("e")), (None, 30, 5))
