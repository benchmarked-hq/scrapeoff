"""Fake-row rules from the condition-3 proof (9 Dec 2026): block phrases (strong / weak), placeholders, markup, hollow rows.
The proof itself (4,100 real rows, 225 made-up fakes, 3 batches of real block pages): .tmp/fals/, docs/measures.md."""
import unittest
from types import SimpleNamespace

from scrapeoff import blocks
from scrapeoff.config import BenchSpec, Config, FieldSpec, Input
from scrapeoff.fields import check, is_filler
from scrapeoff.measure import mark_fakes, mark_good, mark_hollow, view_rows

LONG = ("We are hiring a nurse for our clinic in Brooklyn. You will care for patients, keep records and work with a "
        "friendly team of doctors. Full benefits, paid time off and a pension plan are included from day one.")
FIELDS = {"id": FieldSpec("id", required=True), "title": FieldSpec("title", required=True),
          "city": FieldSpec("city"), "salary": FieldSpec("salary", type="number"), "description": FieldSpec("description")}


def cfg(mode="list"):
    return Config(path=None, bench=BenchSpec(name="t", inputs="x", mode=mode, key="id", repeats=1),
                  fields=FIELDS, scrapers=[SimpleNamespace(name="s", field_path=lambda f: f)],
                  inputs=[Input(f"i{i}") for i in range(30)], raw={})


def real(i):
    return {"id": f"k{i}", "title": f"Nurse {i}", "city": "New York", "salary": 50000 + i,
            "description": f"{LONG} Job number {i}."}


def judge(rows, mode="list"):
    c = cfg(mode)
    views = view_rows(c, c.scrapers[0], [{"run": 0, "scraper": "s", "repeat": 0, "input_index": i % 30, "row": r}
                                         for i, r in enumerate(rows)])
    mark_fakes(c, views)
    mark_hollow(c, views)
    mark_good(c, views)
    return views


class Hits(unittest.TestCase):
    def test_strong_inside_text(self):
        for s in ["Access Denied You don't have permission to access this server.",
                  "Please enable JS and disable any ad blocker",
                  "Te rugăm să confirmi că nu ești robot.", "ロボットではないことを確認してください。",
                  "We can't tell if you're a human or a bot. Show us your human side"]:
            self.assertEqual(blocks.hit(s)[0], "strong", s)

    def test_weak_names_and_title_pieces(self):
        for s in ["Access Denied", "Forbidden", "Blocked - Indeed.com", "Access Denied: Escape Room", "HTTP 429",
                  "Are You a Robot?", "Not Found"]:
            self.assertEqual(blocks.hit(s)[0], "weak", s)

    def test_no_hit(self):
        for s in ["Security", "Senior Security Engineer", "Captcha Solver Pro", "Registered Nurse", LONG,
                  "x" * 1200 + " you have been blocked"]:      # long text: only its head is searched
            self.assertIsNone(blocks.hit(s), s)

    def test_markup(self):
        self.assertTrue(blocks.is_markup('{"error":"Forbidden","status":403}'))
        self.assertTrue(blocks.is_markup("<!DOCTYPE html><html><head><title>x</title>"))
        self.assertFalse(blocks.is_markup("<p>We are hiring</p>"))
        self.assertEqual(blocks.hit("<html><body><h1>403 Forbidden</h1></body></html>")[0], "weak")


class Rows(unittest.TestCase):
    def test_weak_needs_an_empty_row(self):
        rows = [real(i) for i in range(25)]
        rows[3] = dict(real(3), title="Access Denied")                 # a real game called so: long text elsewhere
        rows[4] = {"id": "k4", "title": "Access Denied"}               # a block page parsed into a row
        v = judge(rows)
        self.assertEqual(v[3].fake, [])
        self.assertTrue(v[4].fake)

    def test_strong_alone_is_enough(self):
        rows = [real(i) for i in range(25)]
        rows[5] = dict(real(5), description="Please enable JS and disable any ad blocker")
        self.assertTrue(judge(rows)[5].fake)

    def test_markup_in_title(self):
        rows = [real(i) for i in range(25)]
        rows[6] = dict(real(6), title='{"response":"block"}')
        self.assertIn("markup:title", judge(rows)[6].fake)


class Hollow(unittest.TestCase):
    def test_hollow_row_in_any_language(self):
        rows = [real(i) for i in range(25)]
        rows[7] = {"id": "k7", "title": "Lieber Besucher, das ging uns leider zu schnell"}
        v = judge(rows)
        self.assertTrue(any(r.startswith("hollow:") for r in v[7].fake))
        self.assertFalse(v[7].good)

    def test_partly_filled_real_row_is_not_hollow(self):
        rows = [real(i) for i in range(25)]
        rows[8] = dict(real(8), salary=None)                           # 4 of 5 usual fields
        rows[9] = dict(real(9), salary=None, city=None)                # 3 of 5: still more than half
        v = judge(rows)
        self.assertEqual(v[8].fake + v[9].fake, [])

    def test_many_blocked_rows_still_seen(self):
        rows = [real(i) for i in range(25)]
        for i in range(10):                                            # 40% of the run blocked
            rows[i] = {"id": f"k{i}", "title": f"Bitte warten {i}"}
        self.assertTrue(all(any(r.startswith("hollow:") for r in v.fake) for v in judge(rows)[:10]))

    def test_too_few_rows(self):
        rows = [real(i) for i in range(10)]
        rows[0] = {"id": "k0", "title": "x"}
        self.assertEqual(judge(rows)[0].fake, [])


class Filler(unittest.TestCase):
    def test_placeholders(self):
        for s in ["Loading...", "{{title}}", "${title}", "{title}", "%TITLE%", "[object Object]", "Lorem ipsum dolor",
                  "undefined undefined", "Untitled"]:
            self.assertTrue(is_filler(s), s)
        for s in ["Lorem Studio", "Loading Dock Worker", "Title Insurance Agent"]:
            self.assertFalse(is_filler(s), s)

    def test_value_equal_to_field_name(self):
        self.assertEqual(check("Title", FieldSpec("title")), (False, "filler"))
        self.assertEqual(check("Title Insurance Agent", FieldSpec("title")), (True, "ok"))


if __name__ == "__main__":
    unittest.main()
