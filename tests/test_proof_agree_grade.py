"""Launch conditions 4 (disagreement) and 5 (grade), PLAN section 11, as tests.
Condition 4 uses `disagreement` on 48 matched rows with money, number, text and url fields.
Condition 5 runs the real pipeline: 7 scrapers broken in steps on the same 25 inputs, 2 repeats."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scrapeoff.agree import NOT_COMPARABLE, compare, disagreement
from scrapeoff.cli import main
from scrapeoff.config import BenchSpec, Config, FieldSpec, Input
from scrapeoff.grade import grade

F = FieldSpec


def view(scraper, key, **values):
    """A good row of one scraper, repeat 0, with the key `id`."""
    return SimpleNamespace(scraper=scraper, repeat=0, key=key, good=True, input_index=None, values=dict(values, id=key))


def make_cfg(names):
    """A list-mode config keyed on `id`, with one field of each type under test."""
    fields = {"id": F("id", required=True), "price": F("price", "money"), "rating": F("rating", "number"),
              "title": F("title"), "link": F("link", "url"), "stock": F("stock", "number", volatile=True)}
    return Config(path=None, bench=BenchSpec(name="t", inputs="x", mode="list", key="id", repeats=1),
                  fields=fields, scrapers=[SimpleNamespace(name=n) for n in names],
                  inputs=[Input("i0")], raw={})


# (price A, price B) pairs that are the same money written differently
PRICE_CLEAN = [("1,299.00", "1299"), ("1.299,00", "1299.00"), ("$1,299", "1299 USD"), ("USD 49.90", "$49.9"),
               ("12,50 €", "€12.5"), ("1 299", "1299"), ("$5", "USD 5.00"), ("£1,000", "1000 GBP")]
TITLE_CLEAN = [("Phone X", "phone x"), ("Blue  Lamp", "Blue Lamp "), ("MUG\tLarge", "mug large"), ("Café", "CAFÉ")]
LINK_CLEAN = [("https://shop.com/p/1?utm_source=a&fbclid=z", "https://shop.com/p/1"),
              ("https://shop.com/p/2?gclid=g&ref=home", "http://www.shop.com/p/2/"),
              ("https://shop.com/p/3?variant=7&utm_medium=x", "https://shop.com/p/3?variant=7")]


def clean_row(i):
    p, t, l = PRICE_CLEAN[i % len(PRICE_CLEAN)], TITLE_CLEAN[i % len(TITLE_CLEAN)], LINK_CLEAN[i % len(LINK_CLEAN)]
    base = {"price": p, "title": t, "link": (l[0].replace("/p/", f"/p/{i}/"), l[1].replace("/p/", f"/p/{i}/")),
            "rating": ("4.5", "4.5"), "stock": ("10", "10")}
    return base


class Condition4(unittest.TestCase):
    def pair(self, planted):
        """48 matched rows: 24 clean ones plus the planted errors, padded with clean rows; returns the disagreement."""
        a, b = [], []
        rows = [clean_row(i) for i in range(24)] + planted
        rows += [clean_row(i) for i in range(48 - len(rows))]
        for i, r in enumerate(rows):
            a.append(view("A", f"k{i}", **{f: v[0] for f, v in r.items()}))
            b.append(view("B", f"k{i}", **{f: v[1] for f, v in r.items()}))
        return disagreement(make_cfg(["A", "B"]), {"A": a, "B": b})

    def test_clean_set_with_format_variants_gives_zero(self):
        d = self.pair([])
        self.assertEqual(d["matched_rows"], 48)
        for f in ("price", "rating", "title", "link"):
            self.assertEqual(d["fields"][f]["differ"], 0, (f, d["fields"][f]["examples"]))
            self.assertEqual(d["fields"][f]["not_comparable"], 0, f)
            self.assertEqual(d["fields"][f]["compared"], 48)

    def test_every_planted_error_is_found_with_both_values(self):
        def row(i, **over):
            r = clean_row(i)
            r.update(over)
            return r
        planted = [
            row(0, price=("100", "102")), row(1, price=("100", "98")),                  # +-2 %
            row(2, price=("100", "110")), row(3, price=("100", "90")),                  # +-10 %
            row(4, price=("12.99", "1299")), row(5, price=("$12.99", "$1299")),         # comma moved (x100)
            row(6, price=("$9", "€9")), row(7, price=("USD 20", "EUR 20")),             # currency changed
            row(8, title=("Chair Deluxe Edition", "Chair Deluxe")),                     # title cut in half
            row(9, title=("Wireless Headphones Pro", "Wireless Head")),
            row(10, title=("Standing Desk Oak Large", "Standing Desk")),
            row(11, link=("https://shop.com/p/1?variant=1", "https://shop.com/p/1?variant=2")),
            row(12, link=("https://shop.com/p/2?variant=1&utm_source=a", "https://shop.com/p/2?color=red&variant=1")),
            row(13, link=("https://shop.com/p/3", "https://shop.com/p/3?variant=9")),
            row(14, rating=("4.5", "4.6")), row(15, rating=("4.5", "4.05")),            # +2.2 %, -10 %
        ]
        d = self.pair(planted)
        self.assertEqual(d["matched_rows"], 48)
        f = d["fields"]
        self.assertEqual((f["price"]["differ"], f["title"]["differ"], f["link"]["differ"], f["rating"]["differ"]),
                         (8, 3, 3, 2))
        # the printed examples show both raw values, one next to the other
        self.assertEqual(f["price"]["examples"][0]["A"], "100")
        self.assertEqual(f["price"]["examples"][0]["B"], "102")
        self.assertEqual(f["title"]["examples"][0], {"match": "repeat 1, id k32", "A": "Chair Deluxe Edition", "B": "Chair Deluxe"})
        self.assertEqual(f["link"]["examples"][0]["B"], "https://shop.com/p/1?variant=2")

    def test_the_8_price_errors_each_differ_by_themselves(self):
        m = F("price", "money")
        for a, b in [("100", "102"), ("100", "98"), ("100", "110"), ("100", "90"), ("12.99", "1299"), ("$9", "€9"),
                     ("USD 20", "EUR 20")]:
            self.assertEqual(compare(a, b, m), "differ", (a, b))

    def test_edge_rules(self):
        n = F("n", "number")
        self.assertEqual(compare(1000, 1009, n), "equal")      # 0.9 % apart
        self.assertEqual(compare(1000, 1011, n), "differ")     # 1.1 % apart
        self.assertEqual(compare("1000", "1010", n), "equal")  # the border (1.0 %) is equal
        m = F("m", "money")
        self.assertEqual(compare("$12.99", "12.99", m), NOT_COMPARABLE)
        self.assertEqual(compare("12.99", "$12.99", m), NOT_COMPARABLE)
        d = self.pair([dict(clean_row(0), price=("$12.99", "12.99")), dict(clean_row(1), price=("12.99", "$12.99"))])
        p = d["fields"]["price"]
        self.assertEqual((p["differ"], p["not_comparable"], p["compared"]), (0, 2, 46))   # not equal, not counted as compared

    def test_volatile_field_is_flagged(self):
        d = self.pair([dict(clean_row(0), stock=("10", "99"))])
        self.assertTrue(d["fields"]["stock"]["volatile"])
        self.assertEqual(d["fields"]["stock"]["differ"], 1)
        self.assertFalse(d["fields"]["price"]["volatile"])

    def test_three_scrapers_one_outlier_leaves_the_majority_alone(self):
        names = ["A", "B", "C"]
        vs = {n: [] for n in names}
        for i in range(40):
            r = clean_row(i)
            for n, side in zip(names, (0, 1, 0)):
                vals = {f: v[side] for f, v in r.items()}
                if n == "C" and i < 5:
                    vals["price"] = "9999"        # C is far from A and B on 5 rows
                vs[n].append(view(n, f"k{i}", **vals))
        d = disagreement(make_cfg(names), vs)
        self.assertEqual(d["mode"], "majority")
        f = d["fields"]
        self.assertEqual((f["C"]["price"]["deviates"], f["C"]["price"]["compared"]), (5, 40))
        self.assertEqual(f["A"]["price"]["deviates"], 0)
        self.assertEqual(f["B"]["price"]["deviates"], 0)
        self.assertEqual(f["C"]["price"]["examples"][0]["value"], "9999")
        for n in names:
            for fld in ("title", "link", "rating"):
                self.assertEqual(f[n][fld]["deviates"], 0, (n, fld))       # format variants are not deviations
        # nothing in the result says a scraper is "wrong"
        self.assertNotIn("wrong", json.dumps(d).lower())

    def test_two_copies_can_be_the_majority(self):
        names = ["A", "B", "C"]
        vs = {n: [view(n, "k", price=p, rating="1", title="T", link="https://x.com/", stock="1")]
              for n, p in (("A", "50"), ("B", "50"), ("C", "75"))}
        d = disagreement(make_cfg(names), vs)
        self.assertEqual(d["fields"]["C"]["price"]["deviates"], 1)


# ---- condition 5: the real pipeline ----------------------------------------------------------------------------------

PY = sys.executable
N = 25
MODES = {"perfect": "perfect", "cov85": "cov85", "cov60": "cov60", "cov40": "cov40", "req40": "req40",
         "fake30": "fake30", "unstable": "unstable"}

SCRIPT = """
import json, os, sys
mode, ids = sys.argv[1], sys.argv[2].split("\\n")
calls = 1
if mode == "unstable":                  # counts the runs in a file next to the script
    st = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.txt")
    calls = int(open(st).read()) + 1 if os.path.exists(st) else 1
    open(st, "w").write(str(calls))
out = []
for n, i in enumerate(ids):
    title, price = f"Item {i}", f"${10 + n}.99"
    if mode == "cov85" and n % 6 == 5:
        continue                        # 4 of 25 dropped = 84 %
    if mode == "cov60" and n % 5 in (1, 3):
        continue                        # 10 dropped = 60 %
    if mode == "cov40" and n % 5 not in (0, 2):
        continue                        # 15 dropped = 40 %
    if mode == "req40" and n % 5 not in (0, 2):
        price = "N/A"                   # the required price is filled in 40 %
    if mode == "fake30" and n % 10 in (1, 4, 7):
        title = "Access Denied"         # 9 of 25 = 36 % blocked rows
    if mode == "unstable":
        title, price = f"Item {i} call {calls}", f"${100 * calls}.99"      # every repeat gives other values
    out.append({"id": i, "title": title, "price": price})
print(json.dumps(out))
"""


def toml(names):
    head = f'''config_version = 1
[bench]
name = "proof grade"
inputs = "in.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0
timeout_s = 30
[grade]
formula = 2  # pinned to formula 2 (Condition5 asserts formula-2 letters/scores)
[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}
price = {{ type = "money", required = true }}
'''
    body = "".join(f'[[scraper]]\nname = "{n}"\ncommand = ["{PY}", "s.py", "{n}", "{{inputs:lines}}"]\ninput_field = "id"\n'
                   for n in names)
    return head + body


def quiet(argv):
    err, out = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        code = main(argv)
    return code, err.getvalue()


def canon(x) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


class Condition5(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)
        (cls.d / "s.py").write_text(SCRIPT)
        (cls.d / "in.txt").write_text("\n".join(f"id{i}" for i in range(N)))
        (cls.d / "c.toml").write_text(toml(list(MODES)))
        code, err = quiet(["run", str(cls.d / "c.toml"), "--out", str(cls.d / "out")])
        assert code == 0, err
        cls.rep = json.loads((cls.d / "out" / "report.json").read_text())
        cls.g = {n: cls.rep["scrapers"][n]["grade"] for n in MODES}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_letters_and_order(self):
        g = self.g
        self.assertEqual(g["perfect"]["letter"], "A")
        # a missed input is punished once, by coverage (fields are counted on resolved inputs; changed 9 Dec 2026:
        # before, 84 % coverage with perfect rows gave C because fields divided by ALL inputs too)
        self.assertEqual(g["cov85"]["letter"], "B")
        self.assertEqual(g["cov60"]["letter"], "D")
        for n in ("cov40", "req40", "fake30"):
            self.assertEqual(g[n]["letter"], "F", (n, g[n]))
        self.assertEqual(g["unstable"]["letter"], "B")      # stability 0: quality 80, still graded by the same formula
        order = [g[n]["score"] for n in ("perfect", "cov85", "cov60", "cov40")]
        self.assertEqual(order, sorted(order, reverse=True))
        self.assertEqual(len(set(order)), 4)
        letters = [g[n]["letter"] for n in ("perfect", "cov85", "cov60", "cov40")]
        self.assertEqual(letters, sorted(letters, key="ABCDF".index))
        self.assertLess(g["unstable"]["score"], g["perfect"]["score"])
        self.assertLess(g["fake30"]["score"], g["cov60"]["score"])

    def test_measures_behind_the_letters(self):
        s = self.rep["scrapers"]
        self.assertEqual(s["perfect"]["coverage"]["value"], 1.0)
        self.assertAlmostEqual(s["cov85"]["coverage"]["value"], 0.84)
        self.assertAlmostEqual(s["cov60"]["coverage"]["value"], 0.6)
        self.assertAlmostEqual(s["cov40"]["coverage"]["value"], 0.4)
        self.assertAlmostEqual(s["req40"]["coverage"]["value"], 0.4)   # rows without the required field are not good
        self.assertEqual(s["req40"]["fields"]["price"]["value"], 1.0)    # ... so among resolved inputs it is always there
        self.assertLess(s["fake30"]["good_rows"]["value"], 0.8)       # the blocked rows are not good
        self.assertEqual(s["unstable"]["stability"]["values_same"]["value"], 0.0)
        self.assertEqual(self.g["fake30"]["parts"]["good_rows"], round(100 * s["fake30"]["good_rows"]["value"], 2))

    def test_caps(self):
        # under 50 % good rows or a required field under 50 % is F; the cap text is recorded when it fires
        self.assertTrue(any("F" in c for c in self.g["req40"]["caps"]), self.g["req40"])
        self.assertEqual(self.g["cov40"]["letter"], "F")                # score 40: F without any cap
        self.assertEqual(self.g["perfect"]["caps"], [])
        # the D cap (coverage < 50 %) is unreachable from a real run: score <= coverage, so coverage < 50 is F already.
        # Direct call: the cap only matters if quality could exceed 100, which it cannot.
        m = {"coverage": {"value": 0.49}, "good_rows": {"value": 1}, "fields_filled": {"value": 1}, "required_min": 1}
        out = grade(m, {"value": 1}, inputs=50, repeats=2, complete=True, falseok={"version": "0.7.0"}, formula=2)
        self.assertEqual(out["letter"], "F")
        self.assertEqual(out["caps"], [])

    def test_ungraded_when_too_small(self):
        d = self.d / "small"
        d.mkdir()
        (d / "s.py").write_text(SCRIPT)
        (d / "in.txt").write_text("\n".join(f"id{i}" for i in range(19)))
        (d / "c.toml").write_text(toml(["perfect"]))
        self.assertEqual(quiet(["run", str(d / "c.toml"), "--out", str(d / "out")])[0], 0)
        g = json.loads((d / "out" / "report.json").read_text())["scrapers"]["perfect"]["grade"]
        self.assertIsNone(g["letter"])
        self.assertIn("19 inputs", g["reason"])
        # 25 inputs but repeats 1
        d2 = self.d / "once"
        d2.mkdir()
        (d2 / "s.py").write_text(SCRIPT)
        (d2 / "in.txt").write_text("\n".join(f"id{i}" for i in range(N)))
        (d2 / "c.toml").write_text(toml(["perfect"]).replace("repeats = 2", "repeats = 1"))
        self.assertEqual(quiet(["run", str(d2 / "c.toml"), "--out", str(d2 / "out")])[0], 0)
        g = json.loads((d2 / "out" / "report.json").read_text())["scrapers"]["perfect"]["grade"]
        self.assertIsNone(g["letter"])
        self.assertIn("repeat", g["reason"])
        # exactly 20 inputs and repeats 2 is graded
        d3 = self.d / "twenty"
        d3.mkdir()
        (d3 / "s.py").write_text(SCRIPT)
        (d3 / "in.txt").write_text("\n".join(f"id{i}" for i in range(20)))
        (d3 / "c.toml").write_text(toml(["perfect"]))
        self.assertEqual(quiet(["run", str(d3 / "c.toml"), "--out", str(d3 / "out")])[0], 0)
        g = json.loads((d3 / "out" / "report.json").read_text())["scrapers"]["perfect"]["grade"]
        self.assertEqual(g["letter"], "A")

    def test_determinism_rebuild_twice_identical_json(self):
        outs = []
        for k in range(2):
            o = self.d / f"re{k}"
            o.mkdir()
            for f in ("report.json", "rows.jsonl.gz"):
                (o / f).write_bytes((self.d / "out" / f).read_bytes())
            code, err = quiet(["report", str(self.d / "c.toml"), str(o)])
            self.assertEqual(code, 0, err)
            outs.append(json.loads((o / "report.json").read_text()))
        for n in MODES:
            self.assertEqual(canon(outs[0]["scrapers"][n]), canon(outs[1]["scrapers"][n]), n)
            self.assertEqual(canon(outs[0]["scrapers"][n]["grade"]), canon(self.g[n]), n)
        self.assertEqual(canon(outs[0]["disagreement"]), canon(outs[1]["disagreement"]))
        self.assertEqual(canon(outs[0]["disagreement"]), canon(self.rep["disagreement"]))

    def test_determinism_two_real_runs_same_letters(self):
        d = self.d / "second"
        d.mkdir()
        for f in ("s.py", "in.txt", "c.toml"):
            (d / f).write_bytes((self.d / f).read_bytes())
        self.assertEqual(quiet(["run", str(d / "c.toml"), "--out", str(d / "out")])[0], 0)
        rep2 = json.loads((d / "out" / "report.json").read_text())
        for n in MODES:
            g2 = rep2["scrapers"][n]["grade"]
            self.assertEqual(g2["letter"], self.g[n]["letter"], n)
            self.assertEqual(canon(g2), canon(self.g[n]), n)


if __name__ == "__main__":
    unittest.main()
