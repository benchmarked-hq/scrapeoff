import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from scrapeoff.config import load
from scrapeoff.init import init_config


class InitBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def run_init(self, data, name="sample.json", jsonl=False, **kw):
        p = self.dir / name
        if jsonl:
            p.write_text("\n".join(json.dumps(r) for r in data), encoding="utf-8")
        elif isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_text(json.dumps(data), encoding="utf-8")
        out = self.dir / "scrapeoff.toml"
        text = init_config(p, out, **kw)
        return text, tomllib.loads(text)

    def rows(self, n=30):
        return [{"id": f"a{i}", "title": f"Thing {i}", "price": f"${i + 1}.99", "url": f"https://x.com/{i}",
                 "posted": "2026-01-02", "active": i % 2 == 0, "rating": 4.5} for i in range(n)]


class Shapes(InitBase):
    def test_plain_list(self):
        _, t = self.run_init(self.rows())
        self.assertEqual(t["bench"]["key"], "id")
        self.assertEqual(t["bench"]["mode"], "detail")
        self.assertNotIn("rows", t["scraper"][0])
        self.assertEqual(t["scraper"][0]["name"], "mine")

    def test_nested_list_writes_rows_path(self):
        _, t = self.run_init({"meta": 1, "data": {"items": self.rows()}})
        self.assertEqual(t["scraper"][0]["rows"], "data.items")
        _, t = self.run_init({"results": self.rows()}, force=True)
        self.assertEqual(t["scraper"][0]["rows"], "results")

    def test_jsonl(self):
        _, t = self.run_init(self.rows(), name="s.jsonl", jsonl=True)
        self.assertEqual(t["bench"]["key"], "id")

    def test_row_cap(self):
        rows = [{"id": str(i)} for i in range(6000)]
        text, t = self.run_init(rows)
        self.assertIn("id", t["fields"])

    def test_nested_row_fields_map(self):
        rows = [{"id": str(i), "offer": {"price": i + 1, "seller": {"name": f"s{i}"}}, "tags": ["a", "b"],
                 "subs": [{"x": 1}]} for i in range(30)]
        _, t = self.run_init(rows)
        self.assertEqual(t["scraper"][0]["map"]["name"], "offer.seller.name")
        self.assertEqual(t["scraper"][0]["map"]["price"], "offer.price")
        self.assertIn("tags", t["fields"])
        self.assertNotIn("subs", t["fields"])
        self.assertNotIn("id", t["scraper"][0]["map"])


class Types(InitBase):
    def test_types(self):
        _, t = self.run_init(self.rows())
        f = t["fields"]
        self.assertEqual(f["price"]["type"], "money")
        self.assertEqual(f["url"]["type"], "url")
        self.assertEqual(f["posted"]["type"], "date")
        self.assertEqual(f["active"]["type"], "bool")
        self.assertEqual(f["rating"]["type"], "number")
        self.assertEqual(f["title"]["type"], "text")
        self.assertTrue(f["title"]["required"])
        self.assertTrue(f["id"]["required"])

    def test_number_not_money_without_price_name(self):
        rows = [{"id": str(i), "views": i * 10 + 1} for i in range(30)]
        _, t = self.run_init(rows)
        self.assertEqual(t["fields"]["views"]["type"], "number")

    def test_mixed_stays_text(self):
        rows = [{"id": str(i), "note": ("12" if i % 2 else "hello")} for i in range(30)]
        _, t = self.run_init(rows)
        self.assertEqual(t["fields"]["note"]["type"], "text")

    def test_words_with_digits_are_not_numbers(self):
        rows = [{"id": str(i), "label": f"Level {i} nurse"} for i in range(30)]
        _, t = self.run_init(rows)
        self.assertEqual(t["fields"]["label"]["type"], "text")

    def test_rare_field_dropped(self):
        rows = self.rows()
        for r in rows[:3]:
            r["rare"] = "x"
        _, t = self.run_init(rows)
        self.assertNotIn("rare", t["fields"])


class Key(InitBase):
    def test_no_key(self):
        rows = [{"title": f"t{i}", "city": "Rome"} for i in range(30)]
        text, t = self.run_init(rows)
        self.assertNotIn("key", t["bench"])
        self.assertEqual(t["bench"]["mode"], "list")
        self.assertIn("no key found", text)

    def test_key_repeats_gives_list(self):
        rows = [{"id": str(i % 5), "title": f"t{i}"} for i in range(30)]
        text, t = self.run_init(rows)
        self.assertNotIn("key", t["bench"])
        self.assertEqual(t["bench"]["mode"], "list")
        self.assertIn("repeats", text)

    def test_url_as_key(self):
        rows = [{"title": f"t{i}", "url": f"https://x.com/{i}"} for i in range(30)]
        _, t = self.run_init(rows)
        self.assertEqual(t["bench"]["key"], "url")


class Files(InitBase):
    def test_refuses_overwrite(self):
        self.run_init(self.rows())
        with self.assertRaises(FileExistsError):
            self.run_init(self.rows())
        self.run_init(self.rows(), force=True)

    def test_bad_input(self):
        for bad in ("", "   \n", "not json at all", "[1, 2, 3]", '{"a": 1}', "[]"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_init(bad, force=True)
        with self.assertRaises(ValueError):
            init_config(self.dir / "missing.json", self.dir / "o.toml")

    def test_name_clash(self):
        rows = [{"id": str(i), "a": {"title": f"x{i}"}, "b": {"title": f"y{i}"}, "title": f"z{i}"} for i in range(30)]
        _, t = self.run_init(rows)
        for n in ("title", "title_2", "title_3"):
            self.assertIn(n, t["fields"])
        self.assertEqual(len(t["scraper"][0]["map"]), 2)

    def test_weird_keys(self):
        rows = [{"id": str(i), "first name": f"n{i}", 'qu"ote': f"q{i}", "ünï": f"u{i}", "名前": f"j{i}",
                 "back\\slash": f"b{i}", "a.b": "dotted"} for i in range(30)]
        text, t = self.run_init(rows)
        maps = t["scraper"][0]["map"]
        self.assertEqual(maps["first_name"], "first name")
        self.assertEqual(maps["qu_ote"], 'qu"ote')
        self.assertEqual(maps["uni"], "ünï")
        self.assertEqual(maps["field"], "名前")
        self.assertEqual(maps["back_slash"], "back\\slash")
        self.assertNotIn("a_b", t["fields"])

    def test_config_loads(self):
        for data in (self.rows(), {"data": {"items": self.rows()}}, [{"title": f"t{i}", "x": 1} for i in range(30)]):
            self.run_init(data, force=True)
            (self.dir / "inputs.txt").write_text("https://example.com/1\n", encoding="utf-8")
            cfg = load(self.dir / "scrapeoff.toml")
            self.assertEqual(cfg.scrapers[0].name, "mine")
            self.assertEqual(cfg.bench.repeats, 2)


if __name__ == "__main__":
    unittest.main()
