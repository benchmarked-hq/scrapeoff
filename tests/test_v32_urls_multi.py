"""3.2.0 (10 Dec 2026), two gaps found on our own actors:
1. `{inputs:urls}`: Apify inputs that want `[{"url": ...}]` (requestListSources, e.g. `startUrls`); tripadvisor failed
   with "Input is not valid: Items in input.startUrls ..." when given plain strings.
2. An `input_field` that holds a LIST (remote-jobs `matchedKeywords = ["python", "sql"]`): the row answers every input
   it names. It stays ONE row (returned, linked, good, duplicates, fake, integrity, stability); only the per-input
   credit (coverage, per-input rows) goes to every input it names."""
from __future__ import annotations

import unittest
from pathlib import Path

from scrapeoff import config, measure
from scrapeoff.link import Linker


def make_cfg(scraper: dict, inputs: list[str], mode: str = "list", repeats: int = 1):
    raw = {
        "config_version": 1,
        "bench": {"name": "t", "inputs": "in.txt", "mode": mode, "key": "id", "repeats": repeats, "repeat_delay_s": 0},
        "fields": {"id": {"type": "text", "required": True}, "title": {"type": "text"}},
        "scraper": [scraper],
    }
    return config.from_raw(raw, Path("/tmp/t.toml"), inputs=[config.Input(v) for v in inputs])


def evaluate(cfg, runs, rows):
    return measure.evaluate(cfg, {"runs": runs, "interrupted": False}, rows)["scrapers"]["s1"]


class InputsUrls(unittest.TestCase):
    URLS = ["https://example.com/a", "https://example.com/b"]

    def test_substitute_makes_request_objects(self):
        cfg = make_cfg({"name": "s1", "apify": "u/a", "input": {"startUrls": "{inputs:urls}", "max": 5}, "input_field": "url"},
                       self.URLS)
        s = cfg.scrapers[0]
        self.assertFalse(s.per_input)
        got = config.substitute(s.input, cfg.inputs)
        self.assertEqual(got, {"startUrls": [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}], "max": 5})

    def test_whole_value_only_and_no_mixing(self):
        for bad in ({"startUrls": "x {inputs:urls}"},
                    {"startUrls": "{inputs:urls}", "q": "{input}"}):
            with self.assertRaises(config.ConfigError):
                make_cfg({"name": "s1", "apify": "u/a", "input": bad, "input_field": "url"}, self.URLS)

    def test_command_scrapers_refuse_it(self):
        with self.assertRaises(config.ConfigError) as cm:
            make_cfg({"name": "s1", "command": ["x", "{inputs:urls}"]}, self.URLS)
        self.assertIn("{inputs:list}", str(cm.exception))

    def test_report_keeps_placeholder_unredacted(self):
        from scrapeoff.report import redact
        out, n = redact({"apiToken": "{inputs:urls}"})
        self.assertEqual((out["apiToken"], n), ("{inputs:urls}", 0))


class LinkerList(unittest.TestCase):
    def setUp(self):
        self.lk = Linker([config.Input(v) for v in ("python", "sql", "java", "rust")])

    def test_find_many_order_and_dedupe(self):
        self.assertEqual(self.lk.find_many(["sql", "Python", "nope", "sql", {"x": 1}]), [1, 0])
        self.assertEqual(self.lk.find_many([]), [])
        self.assertEqual(self.lk.find_many(["java | pl", "rust | de"], "prefix"), [2, 3])

    def test_for_run_with_a_list(self):
        row = {"kw": ["sql", "python"]}
        self.assertEqual(self.lk.for_run(row, "kw", 0), (0, "run_checked"))     # names the run's input among others
        self.assertEqual(self.lk.for_run(row, "kw", 2), (None, "other_input"))  # names only other inputs
        self.assertEqual(self.lk.for_run({"kw": ["nope"]}, "kw", 2), (2, "run"))
        self.assertEqual(self.lk.for_run({"kw": []}, "kw", 2), (2, "run"))

    def test_iter_link_batch_takes_first(self):
        got = [(x.input_index, x.method) for x in self.lk.iter_link([{"kw": ["nope", "java", "sql"]}, {"kw": ["nope"]}], "kw")]
        self.assertEqual(got, [(2, "list"), (None, "none")])


class ListInputFieldGrading(unittest.TestCase):
    """remote-jobs shape: one batch run, each job names every searched keyword it matched."""

    INPUTS = ["python", "sql", "java", "rust"]

    def _data(self, repeats=1, link=None):
        sc = {"name": "s1", "apify": "u/a", "input": {"keywords": "{inputs:list}"}, "input_field": "matchedKeywords"}
        if link:
            sc["link"] = link
        cfg = make_cfg(sc, self.INPUTS, repeats=repeats)
        jobs = [("j1", ["python", "sql"]), ("j2", ["sql"]), ("j3", ["java", "python"]), ("j4", ["cobol"])]
        runs, rows = [], []
        for rep in range(repeats):
            runs.append({"scraper": "s1", "repeat": rep, "input_index": None, "status": "ok", "duration_s": 5.0,
                         "row_count": len(jobs), "cost": {"basis": None}})
            for jid, kws in jobs:
                rows.append({"run": rep, "scraper": "s1", "repeat": rep, "input_index": None,
                             "row": {"id": jid, "title": f"job {jid}", "matchedKeywords": kws}})
        return cfg, runs, rows

    def test_a_row_counts_once_but_credits_every_input(self):
        m = evaluate(*self._data())
        self.assertEqual(m["rows"]["returned"], 4)
        self.assertEqual(m["rows"]["linked"], 3)       # j4 names no input: one noise row, not more
        self.assertEqual(m["rows"]["good"], 3)
        self.assertEqual(m["rows"]["duplicates"], 0)
        self.assertAlmostEqual(m["coverage"]["value"], 3 / 4, places=5)   # python, sql, java; rust got nothing
        per = m["inputs"]
        self.assertEqual([p["rows"] for p in per], [2, 2, 1, 0])
        self.assertEqual([p["good_rows"] for p in per], [2, 2, 1, 0])

    def test_repeats_stability_counts_rows_once(self):
        m = evaluate(*self._data(repeats=2))
        self.assertAlmostEqual(m["coverage"]["value"], 3 / 4, places=5)
        self.assertEqual(m["rows"]["good"], 6)
        self.assertEqual(m["stability"]["same_rows_between_repeats"], 1.0)
        self.assertEqual(m["stability"]["values_same"]["denominator"], 3)   # 3 rows x 1 compared field, not per input

    def test_link_rule_applies_to_each_element(self):
        cfg, runs, rows = self._data(link="prefix")
        for r in rows:
            r["row"]["matchedKeywords"] = [f"{k} | remote" for k in r["row"]["matchedKeywords"]]
        m = evaluate(cfg, runs, rows)
        self.assertAlmostEqual(m["coverage"]["value"], 3 / 4, places=5)
        self.assertEqual(m["rows"]["linked"], 3)

    def test_plain_string_unchanged(self):
        cfg, runs, rows = self._data()
        for r in rows:
            r["row"]["matchedKeywords"] = r["row"]["matchedKeywords"][0]
        m = evaluate(cfg, runs, rows)
        self.assertAlmostEqual(m["coverage"]["value"], 3 / 4, places=5)   # python (j1, j3), sql (j2), cobol unlinked
        self.assertEqual([p["rows"] for p in m["inputs"]], [1, 1, 1, 0])

    def test_detail_mode_row_naming_two_inputs(self):
        cfg = make_cfg({"name": "s1", "apify": "u/a", "input": {"ids": "{inputs:list}"}, "input_field": "ids"},
                       ["a1", "b2", "c3"], mode="detail")
        runs = [{"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 5.0,
                 "row_count": 1, "cost": {"basis": None}}]
        rows = [{"run": 0, "scraper": "s1", "repeat": 0, "input_index": None,
                 "row": {"id": "x", "title": "t", "ids": ["a1", "b2"]}}]
        m = evaluate(cfg, runs, rows)
        self.assertAlmostEqual(m["coverage"]["value"], 2 / 3, places=5)
        self.assertEqual(m["rows"]["returned"], 1)


if __name__ == "__main__":
    unittest.main()
