import unittest

from app.langfuse_client import LangfuseClient


class PaginationTests(unittest.TestCase):
    def test_reads_cursor_from_v2_meta(self):
        self.assertEqual(LangfuseClient._next_cursor({"meta": {"cursor": "next"}}), "next")
        self.assertIsNone(LangfuseClient._next_cursor({"meta": {"cursor": None}}))


if __name__ == "__main__":
    unittest.main()
