import unittest

from scrapeoff.report import REDACTED, redact


class RedactFieldNamesTests(unittest.TestCase):
    def test_author_is_not_a_secret(self):
        cfg = {"fields": {"author": {"type": "text"}},
               "scraper": [{"name": "s", "map": {"author": "by", "auth_token": "x.y"},
                            "input": {"authToken": "abc123", "author": "kept"}}]}
        out, n = redact(cfg)
        self.assertEqual(out["fields"], cfg["fields"])
        self.assertEqual(out["scraper"][0]["map"], cfg["scraper"][0]["map"])
        self.assertEqual(out["scraper"][0]["input"]["authToken"], REDACTED)
        self.assertEqual(out["scraper"][0]["input"]["author"], "kept")
        self.assertEqual(n, 1)


if __name__ == "__main__":
    unittest.main()
