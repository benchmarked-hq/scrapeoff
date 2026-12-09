import json
import unittest

from scrapeoff.report import LONG_LIST, dumps


class DumpsTests(unittest.TestCase):
    def test_small_is_plain_indent(self):
        rep = {"a": [1, 2], "b": {"c": [{"x": 1}], "d": {}}, "e": [], "f": "ț", "g": None}
        self.assertEqual(dumps(rep), json.dumps(rep, indent=2, ensure_ascii=False) + "\n")

    def test_long_list_one_item_per_line(self):
        rep = {"inputs": [{"index": i, "state": "resolved", "errors": []} for i in range(1000)]}
        s = dumps(rep)
        self.assertEqual(json.loads(s), rep)
        self.assertEqual(s.count("\n"), 1000 + 4)
        self.assertLess(len(s), len(json.dumps(rep, indent=2)))

    def test_limit(self):
        rep = {"x": list(range(LONG_LIST))}
        self.assertEqual(dumps(rep), json.dumps(rep, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main()
