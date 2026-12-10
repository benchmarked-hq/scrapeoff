import unittest
from types import SimpleNamespace

from scrapeoff.agree import (BOTH_MISSING, DIFFER, EQUAL, NOT_COMPARABLE, ONE_MISSING, compare, disagreement,
                             stability)
from scrapeoff.config import BenchSpec, Config, FieldSpec, Input
from scrapeoff.grade import grade

F = FieldSpec


class CompareRules(unittest.TestCase):
    def test_numbers_tolerance(self):
        n = F("p", "number")
        self.assertEqual(compare(100, 100.9, n), EQUAL)      # 0.9 %
        self.assertEqual(compare(100, 101.1, n), DIFFER)     # 1.1 %
        self.assertEqual(compare(100, 102, n), DIFFER)       # +2 %
        self.assertEqual(compare(100, 110, n), DIFFER)       # +10 %
        self.assertEqual(compare(0, 0, n), EQUAL)

    def test_numbers_shown_shorter(self):
        n = F("p", "number")
        self.assertEqual(compare(4.75, 4.7, n), EQUAL)       # App Store page cuts 4.75 to 4.7 (1.05 % apart)
        self.assertEqual(compare("4.8", 4.82360, n), EQUAL)  # rounded
        self.assertEqual(compare(0.19, 0.1, n), EQUAL)       # cut
        self.assertEqual(compare(4.75, 4.6, n), DIFFER)      # not a shorter form of it
        self.assertEqual(compare(0.19, 0.2, n), EQUAL)       # rounded up
        self.assertEqual(compare(0.13, 0.2, n), DIFFER)
        self.assertEqual(compare(4, 4.9, n), DIFFER)         # whole numbers: only the 1 % rule
        self.assertEqual(compare(-4.75, 4.7, n), DIFFER)
        self.assertEqual(compare(4.70, 4.75, n), EQUAL)      # 4.70 reads as 4.7: one decimal shown

    def test_money(self):
        m = F("p", "money")
        self.assertEqual(compare("1,299.00", 1299, m), EQUAL)          # format variants are equal
        self.assertEqual(compare("$1,299.00", "USD 1299", m), EQUAL)
        self.assertEqual(compare("1.299,00 €", "€1299", m), EQUAL)
        self.assertEqual(compare("12.99", "1299", m), DIFFER)          # decimal point moved (x100)
        self.assertEqual(compare("$12.99", "€12.99", m), DIFFER)       # currency changed
        self.assertEqual(compare("$12.99", "12.99", m), NOT_COMPARABLE)  # currency missing on one side
        self.assertEqual(compare("0", "12", m), DIFFER)               # Schema 2 (docs/v2-schema2.md #8): 0 is valid money
        self.assertEqual(compare(None, "N/A", m), BOTH_MISSING)

    def test_text_url_date(self):
        t = F("t")
        self.assertEqual(compare("Senior  Engineer ", "senior engineer", t), EQUAL)
        self.assertEqual(compare("Senior Engineer - Backend", "Senior Engineer", t), DIFFER)   # cut title
        u = F("u", "url")
        self.assertEqual(compare("https://x.com/p?variant=1&utm_source=a", "http://www.x.com/p/?variant=1&gclid=z", u), EQUAL)
        self.assertEqual(compare("https://x.com/p?variant=1", "https://x.com/p?variant=2", u), DIFFER)
        d = F("d", "date")
        self.assertEqual(compare("2026-11-30T15:17:33.583Z", "2026-11-30T15:17:33Z", d), EQUAL)
        self.assertEqual(compare("2026-11-30T17:17:33+02:00", "2026-11-30T15:17:33Z", d), EQUAL)   # UTC
        self.assertEqual(compare("2026-11-30", "2026-11-30T23:00:00Z", d), EQUAL)
        self.assertEqual(compare("2026-11-30", "2026-12-01", d), DIFFER)
        b = F("b", "bool")
        self.assertEqual(compare("yes", True, b), EQUAL)


def view(scraper, repeat, key, good=True, input_index=0, **values):
    return SimpleNamespace(scraper=scraper, repeat=repeat, key=key, good=good, input_index=input_index, values=values)


def cfg(names, fields, repeats=2, key="id", mode="list", n_inputs=3):
    return Config(path=None, bench=BenchSpec(name="t", inputs="x", mode=mode, key=key, repeats=repeats),
                  fields=fields, scrapers=[SimpleNamespace(name=n) for n in names],
                  inputs=[Input(f"i{i}") for i in range(n_inputs)], raw={})


FIELDS = {"id": F("id", required=True), "price": F("price", "money", volatile=True), "title": F("title")}


class Disagreement(unittest.TestCase):
    def test_pair_finds_every_planted_error_and_no_false_alarm(self):
        c = cfg(["A", "B"], FIELDS, repeats=1)
        a, b = [], []
        clean = [("1,299.00", "1299", "Phone X", "phone x"), ("$5", "USD 5.00", "Cable", "Cable "),
                 ("12,50 €", "€12.5", "Mug", "MUG")]
        planted = [("100", "102", "Lamp", "Lamp"),          # +2 %
                   ("100", "110", "Desk", "Desk"),          # +10 %
                   ("12.99", "1299", "Pen", "Pen"),         # decimal moved
                   ("$9", "€9", "Bag", "Bag"),              # currency changed
                   ("20", "20", "Chair Deluxe Edition", "Chair")]  # cut title
        for i, (pa, pb, ta, tb) in enumerate(clean + planted):
            a.append(view("A", 0, f"k{i}", price=pa, title=ta, id=f"k{i}"))
            b.append(view("B", 0, f"k{i}", price=pb, title=tb, id=f"k{i}"))
        a.append(view("A", 0, "only-a", price="1", title="x", id="only-a"))
        d = disagreement(c, {"A": a, "B": b})
        self.assertEqual(d["mode"], "pair")
        self.assertEqual(d["matched_rows"], 8)
        self.assertEqual(d["only_A"], 1)
        self.assertEqual(d["fields"]["price"]["differ"], 4)
        self.assertEqual(d["fields"]["title"]["differ"], 1)
        self.assertEqual(len(d["fields"]["price"]["examples"]), 4)
        self.assertNotIn("id", d["fields"])

    def test_majority_says_deviates_not_wrong(self):
        c = cfg(["A", "B", "C"], FIELDS, repeats=1)
        vs = {n: [view(n, 0, "k", price=p, title="T", id="k")] for n, p in (("A", "10"), ("B", "10.05"), ("C", "15"))}
        d = disagreement(c, vs)
        self.assertEqual(d["mode"], "majority")
        self.assertEqual(d["fields"]["C"]["price"]["deviates"], 1)
        self.assertEqual(d["fields"]["A"]["price"]["deviates"], 0)
        # no majority -> nobody deviates
        vs = {n: [view(n, 0, "k", price=p, title="T", id="k")] for n, p in (("A", "1"), ("B", "2"), ("C", "3"))}
        d = disagreement(c, vs)
        self.assertEqual(d["fields"]["A"]["price"]["compared"], 0)

    def test_list_without_key(self):
        c = cfg(["A", "B"], FIELDS, key=None)
        self.assertIsNone(disagreement(c, {"A": [], "B": []})["mode"])


class Stability(unittest.TestCase):
    def test_runs_and_values(self):
        c = cfg(["A"], FIELDS)
        runs = [{"scraper": "A", "status": "ok"}, {"scraper": "A", "status": "timeout"}]
        vs = [view("A", 0, "k1", price="1", title="T1", id="k1"), view("A", 1, "k1", price="2", title="T1", id="k1"),
              view("A", 0, "k2", price="1", title="T2", id="k2"), view("A", 1, "k2", price="1", title="T2 new", id="k2")]
        s = stability(c, "A", runs, vs)
        self.assertEqual(s["runs_ok"]["value"], 0.5)
        self.assertEqual(s["values_same"]["denominator"], 2)    # price is volatile: only title compared
        self.assertEqual(s["values_same"]["numerator"], 1)
        self.assertEqual(s["value"], 0.5)   # Schema 2 (docs/v2-schema2.md #10): stability = values_same (no runs_ok double-penalty)
        self.assertEqual(s["same_rows_between_repeats"], 1.0)


def measures(cov, good, filled, req=1.0):
    return {"coverage": {"value": cov}, "good_rows": {"value": good}, "fields_filled": {"value": filled}, "required_min": req}


FALSEOK = {"version": "0.7.0", "rules_fingerprint": "sha256:x"}


class Grade(unittest.TestCase):
    def g(self, cov, good, filled, stab=1.0, req=1.0, **kw):
        args = dict(inputs=50, repeats=2, complete=True, falseok=FALSEOK, formula=2)  # pinned to formula 2 (checks formula-2 numbers)
        args.update(kw)
        return grade(measures(cov, good, filled, req), {"value": stab}, **args)

    def test_letters_and_caps(self):
        self.assertEqual(self.g(1, 1, 1)["letter"], "A")
        self.assertEqual(self.g(0.02, 1, 1)["letter"], "F")            # old formula said C
        self.assertEqual(self.g(1, 1, 1, req=0.0)["letter"], "F")      # an empty required field: old formula said A
        self.assertEqual(self.g(0.6, 1, 1)["letter"], "D")             # 60 %
        self.assertEqual(self.g(0.45, 1, 1)["letter"], "F")            # 45 < 60 anyway
        self.assertEqual(self.g(1, 0.4, 1)["letter"], "F")
        self.assertEqual(self.g(0.95, 0.95, 0.9)["letter"], "B")       # 0.95 * (42.75+31.5+20) = 89.5
        self.assertEqual(self.g(0.95, 0.95, 0.9)["score"], 89.54)

    def test_monotone_in_breakage(self):
        order = "ABCDF"
        letters = [self.g(c, 1, 1)["letter"] for c in (1, 0.9, 0.8, 0.7, 0.6, 0.4)]
        self.assertEqual(letters, sorted(letters, key=order.index))

    def test_ungraded(self):
        self.assertIn("inputs", self.g(1, 1, 1, inputs=19)["reason"])
        self.assertIsNone(self.g(1, 1, 1, repeats=1)["letter"])
        self.assertIsNone(self.g(1, 1, 1, complete=False)["letter"])
        self.assertIsNone(self.g(1, 1, 1, falseok={})["letter"])


if __name__ == "__main__":
    unittest.main()


class Correctness(unittest.TestCase):
    def test_truth_file(self):
        import json
        import tempfile
        from pathlib import Path
        from scrapeoff.agree import correctness, read_truth
        c = cfg(["A"], FIELDS, repeats=1, mode="detail", n_inputs=3)
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "truth.jsonl"
            p.write_text("\n".join(json.dumps(x) for x in [
                {"input": "i0", "price": "$10", "title": "Lamp"},
                {"id": "k1", "price": "$20", "title": "Desk"},
                {"input": "nope", "title": "x"}]))
            truth = read_truth(p, c)
        vs = [view("A", 0, "k0", input_index=0, price="$10.05", title="lamp", id="k0"),   # both match
              view("A", 0, "k1", input_index=1, price="$25", title="Desk", id="k1"),      # price wrong
              view("A", 0, "k2", input_index=2, price="$1", title="Bed", id="k2")]        # no truth
        r = correctness(c, vs, truth)
        self.assertEqual((r["numerator"], r["denominator"]), (3, 4))
        self.assertEqual(r["fields"]["price"]["examples"], [{"got": "$25", "true": "$20"}])
