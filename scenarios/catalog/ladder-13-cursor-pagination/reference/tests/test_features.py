import base64
import unittest

from app import paginate


class PaginationTests(unittest.TestCase):
    def test_two_pages(self):
        rows = [{"id": i, "created_at": i} for i in range(3)]
        first = paginate(rows, 2)
        self.assertEqual(first["items"], rows[:2])
        second = paginate(rows, 2, first["next_cursor"])
        self.assertEqual(second, {"items": rows[2:], "next_cursor": None})

    def test_limit_boundaries_exact_page_and_invalid_cursors(self):
        rows = [{"id": i, "created_at": 10} for i in range(100)]
        self.assertEqual(len(paginate(rows, 1)["items"]), 1)
        exact = paginate(rows, 100)
        self.assertEqual((len(exact["items"]), exact["next_cursor"]), (100, None))
        for bad_limit in (0, 101, True):
            with self.subTest(bad_limit=bad_limit), self.assertRaises(ValueError):
                paginate(rows, bad_limit)
        bad_shape = base64.urlsafe_b64encode(b"[1]").decode()
        for bad_cursor in ("", 123, "!!!", bad_shape):
            with self.subTest(bad_cursor=bad_cursor):
                with self.assertRaises(ValueError) as err:
                    paginate(rows, 2, bad_cursor)
                self.assertIs(type(err.exception), ValueError)
