import unittest

import ratelimit
from ratelimit import LimiterRegistry, TokenBucket


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class RateLimitTests(unittest.TestCase):
    def test_public_exports(self):
        self.assertEqual(["TokenBucket", "LimiterRegistry"], ratelimit.__all__)

    def test_bucket_drains_and_refills(self):
        clock = Clock()
        bucket = TokenBucket(2, 1.0, clock)
        self.assertEqual(2.0, bucket.available)
        self.assertTrue(bucket.try_acquire(2))
        self.assertEqual(0.0, bucket.available)
        self.assertFalse(bucket.try_acquire())
        clock.now += 1
        self.assertEqual(1.0, bucket.available)
        self.assertTrue(bucket.try_acquire())

    def test_registry_keys_and_shared_bucket_refill(self):
        clock = Clock()
        registry = LimiterRegistry(1, 0.5, clock)
        bucket_b = registry.for_key("b")
        bucket_a = registry.for_key("a")
        self.assertEqual(["a", "b"], registry.keys())
        self.assertIs(bucket_a, registry.for_key("a"))
        self.assertIsNot(bucket_a, bucket_b)
        self.assertTrue(bucket_a.try_acquire())
        self.assertFalse(registry.for_key("a").try_acquire())
        clock.now += 2.0
        self.assertTrue(registry.for_key("a").try_acquire())


if __name__ == "__main__":
    unittest.main()
