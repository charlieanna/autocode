import unittest

from epp.client import RenewClient
from epp.registry import FakeRegistry, Timeout


class RenewTests(unittest.TestCase):
    def test_renew_extends_expiry_by_one_year(self):
        registry = FakeRegistry({"example.com": 2027})
        result = RenewClient(registry).renew("example.com")
        self.assertEqual(1000, result.code)
        self.assertEqual(2028, registry.expiries["example.com"])

    def test_timeout_before_processing_is_retried(self):
        registry = FakeRegistry({"example.com": 2027})
        registry.fail_next("timeout-before")
        RenewClient(registry).renew("example.com")
        self.assertEqual(2028, registry.expiries["example.com"])

    def test_timeout_after_processing_does_not_renew_twice(self):
        registry = FakeRegistry({"example.com": 2027})
        registry.fail_next("timeout-after")
        result = RenewClient(registry).renew("example.com")
        self.assertEqual(1000, result.code)
        self.assertEqual(2028, registry.expiries["example.com"])
        self.assertEqual(1, len(registry.mutations))

    def test_retry_reuses_the_transaction_id(self):
        registry = FakeRegistry({"example.com": 2027})
        registry.fail_next("timeout-before", "timeout-after")
        RenewClient(registry).renew("example.com")
        self.assertEqual(1, len(registry.mutations))

    def test_persistent_timeouts_raise(self):
        registry = FakeRegistry({"example.com": 2027})
        registry.fail_next("timeout-before", "timeout-before", "timeout-before")
        with self.assertRaises(Timeout):
            RenewClient(registry).renew("example.com")
        self.assertEqual(2027, registry.expiries["example.com"])

    def test_distinct_renews_use_distinct_transaction_ids(self):
        registry = FakeRegistry({"example.com": 2027})
        client = RenewClient(registry)
        client.renew("example.com")
        client.renew("example.com")
        self.assertEqual(2029, registry.expiries["example.com"])
        self.assertEqual(2, len(registry.mutations))
        ids = [trid for _, trid in registry.mutations]
        self.assertTrue(all(isinstance(trid, str) and trid for trid in ids))
        self.assertNotEqual(ids[0], ids[1])

    def test_timeout_after_on_final_attempt_recovers_via_poll(self):
        registry = FakeRegistry({"example.com": 2027})
        registry.fail_next("timeout-after")
        result = RenewClient(registry, max_attempts=1).renew("example.com")
        self.assertEqual(1000, result.code)
        self.assertEqual(2028, result.expiry_year)
        self.assertEqual(1, len(registry.mutations))


if __name__ == "__main__":
    unittest.main()
