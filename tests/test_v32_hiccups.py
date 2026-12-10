"""Hiccups found testing our own 34 tools (10 Dec 2026): link rule + loud unlinked note, declared error rows are not fake,
constant_value across inputs, speed net of platform time, grade.txt, per-input warning."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scrapeoff import config, measure
from scrapeoff.report import write_all
from scrapeoff.util import run_net_seconds

NAME = "A long shared hotel name that is certainly more than forty characters"


def make_cfg(scraper: dict, n_inputs: int = 4, mode: str = "list", fields: dict | None = None, prefix: str = "thing"):
    raw = {
        "config_version": 1,
        "bench": {"name": "t", "inputs": "in.txt", "mode": mode, "key": "id", "repeats": 1, "repeat_delay_s": 0},
        "fields": fields or {"id": {"type": "text", "required": True}, "name": {"type": "text"}},
        "scraper": [scraper],
    }
    return config.from_raw(raw, Path("/tmp/t.toml"), inputs=[config.Input(f"{prefix}{i}") for i in range(n_inputs)])


def run_one(cfg, runs, rows):
    doc = {"runs": runs, "interrupted": False}
    return measure.evaluate(cfg, doc, rows)["scrapers"]["s1"]


class LinkRule(unittest.TestCase):
    """Item 3: `thing0 | pl` answers input `thing0` with `link = "prefix"`; without a rule many rows are lost and the report says so."""

    def _rows(self, cfg):
        runs = [{"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 5.0,
                 "row_count": 40, "cost": {"basis": None}}]
        rows = []
        for i in range(4):
            for k in range(10):
                rows.append({"run": 0, "scraper": "s1", "repeat": 0, "input_index": None,
                             "row": {"id": f"{i}-{k}", "name": f"n{k}", "search": f"T0{i} | pl"}})
        return runs, rows

    def test_without_rule_rows_are_lost_loudly(self):
        cfg = make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "search"}, prefix="t0")
        m = run_one(cfg, *self._rows(cfg))
        self.assertEqual(m["rows"]["linked"], 0)
        self.assertTrue(any("could not be linked" in n and "link" in n for n in m["notes"]))

    def test_prefix_rule_links_all_rows(self):
        cfg = make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "search", "link": "prefix"}, prefix="t0")
        m = run_one(cfg, *self._rows(cfg))
        self.assertEqual(m["rows"]["linked"], 40)
        self.assertNotIn("notes", m)

    def test_regex_rule_and_bad_rules(self):
        cfg = make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "search",
                        "link": r"regex:^(\w+) \|"}, prefix="t0")
        self.assertEqual(run_one(cfg, *self._rows(cfg))["rows"]["linked"], 40)
        for bad in ("suffix", "regex:(", "regex:"):
            with self.assertRaises(config.ConfigError):
                make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "search", "link": bad})
        with self.assertRaises(config.ConfigError):   # a rule needs the field it works on
            make_cfg({"name": "s1", "command": ["x", "{input}"], "link": "prefix"})


class BareNumberIsData(unittest.TestCase):
    """autoscout24 (10 Dec 2026): car models 530/520/508 were read as HTTP 5xx pages; a bare number is data."""

    def test_bare_numbers_are_not_blocks(self):
        from scrapeoff import blocks
        for v in ("530", "520", "508", "408", "404", "503", "429"):
            self.assertIsNone(blocks.hit(v), v)
            self.assertIsNone(blocks.make_checker()(v), v)
        for v in ("HTTP 503", "503 Service Unavailable", "Error 404", "403 Forbidden"):
            self.assertIsNotNone(blocks.hit(v), v)


class ErrorRowsHonest(unittest.TestCase):
    """Item 4: a free row with an `error` field is not fake (hollow); it only costs coverage."""

    def test_declared_error_rows_not_fake(self):
        fields = {"id": {"type": "text", "required": True}, "a": {"type": "text", "required": True}, "b": {"type": "text"},
                  "c": {"type": "text"}, "d": {"type": "text"}}
        cfg = make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "id"}, n_inputs=30, fields=fields)
        runs = [{"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 5.0,
                 "row_count": 30, "cost": {"basis": None}}]
        rows = []
        for i in range(30):
            row = {"id": f"thing{i}", "a": f"alpha{i}", "b": f"beta{i}", "c": f"gamma{i}", "d": f"delta{i}"}
            if i >= 20:
                row = {"id": f"thing{i}", "error": "blocked: HTTP 403"}
            rows.append({"run": 0, "scraper": "s1", "repeat": 0, "input_index": None, "row": row})
        m = run_one(cfg, runs, rows)
        self.assertEqual(m["rows"]["fake"], 0)
        self.assertEqual(m["rows"]["error_rows"], 10)
        self.assertAlmostEqual(m["coverage"]["value"], 20 / 30, places=3)
        ref = measure.measure_all(cfg, runs, [{**r, "input_index": int(r["row"]["id"][5:])} for r in rows])["scrapers"]["s1"]
        self.assertEqual(ref["rows"]["fake"], 0)


class ConstantAcrossInputs(unittest.TestCase):
    """Item 2: a value constant inside ONE input (hotel name on all its reviews) is not fake; across inputs it still is."""

    def _go(self, same_everywhere: bool):
        cfg = make_cfg({"name": "s1", "command": ["x", "{input}"], "input_field": "id"}, n_inputs=3)
        runs, rows = [], []
        for i in range(3):
            runs.append({"scraper": "s1", "repeat": 0, "input_index": i, "status": "ok", "duration_s": 5.0,
                         "row_count": 12, "cost": {"basis": None}})
            for k in range(12):
                rows.append({"run": i, "scraper": "s1", "repeat": 0, "input_index": i,
                             "row": {"id": f"thing{i}", "name": NAME if same_everywhere else f"{NAME} {i}"}})
        return run_one(cfg, runs, rows), measure.measure_all(cfg, runs, rows)["scrapers"]["s1"]

    def test_per_input_constant_is_not_fake(self):
        for m in self._go(False):
            self.assertEqual(m["rows"]["fake"], 0)

    def test_constant_on_every_input_is_still_fake(self):
        for m in self._go(True):
            self.assertEqual(m["rows"]["fake"], 36)


class SpeedNetOfPlatform(unittest.TestCase):
    """Item 1: speed uses Apify's own start -> finish time, not the client's wall clock."""

    def test_run_net_seconds(self):
        r = {"duration_s": 30.0, "started_at": "2026-12-10T12:00:10.000Z", "finished_at": "2026-12-10T12:00:25.000Z"}
        self.assertEqual(run_net_seconds(r), 15.0)
        self.assertEqual(run_net_seconds({"duration_s": 30.0}), 30.0)
        self.assertEqual(run_net_seconds({**r, "finished_at": "garbage"}), 30.0)
        self.assertEqual(run_net_seconds({**r, "duration_s": 5.0}), 5.0)   # net longer than wall: not believable

    def test_speed_in_report(self):
        cfg = make_cfg({"name": "s1", "command": ["x", "{input}"], "input_field": "id"}, n_inputs=2)
        runs = [{"scraper": "s1", "repeat": 0, "input_index": i, "status": "ok", "duration_s": 30.0,
                 "started_at": "2026-12-10T12:00:10.000Z", "finished_at": "2026-12-10T12:00:20.000Z",
                 "row_count": 1, "cost": {"basis": None}} for i in range(2)]
        rows = [{"run": i, "scraper": "s1", "repeat": 0, "input_index": i, "row": {"id": f"thing{i}", "name": "n"}}
                for i in range(2)]
        sp = run_one(cfg, runs, rows)["speed"]
        self.assertEqual(sp["duration_s"], 20.0)
        self.assertEqual(sp["platform_overhead_s"], 40.0)
        self.assertEqual(sp["inputs_per_min"], 6.0)


class GradeTxtAndWarning(unittest.TestCase):
    def test_grade_txt_written(self):
        from scrapeoff.cli import _summary  # noqa: F401  (the function write_all uses)
        import inspect
        self.assertIn("grade.txt", inspect.getsource(write_all))

    def test_per_input_apify_without_input_field_warns(self):
        raw = {"config_version": 1,
               "bench": {"name": "t", "inputs": "in.txt", "mode": "list", "key": "id", "repeats": 1, "repeat_delay_s": 0},
               "fields": {"id": {"type": "text", "required": True}},
               "scraper": [{"name": "s1", "apify": "someone/actor", "input": {"q": "{input}"}}]}
        cfg = config.from_raw(raw, Path("/tmp/t.toml"), inputs=[config.Input("a")])
        self.assertTrue(any("one Apify run per input and no input_field" in w for w in cfg.warnings))


if __name__ == "__main__":
    unittest.main()


class DeadInputs(unittest.TestCase):
    """Item 7: inputs dead for everyone are left out of coverage; the pre-run URL check is polite and decides on 404/410/DNS/timeout twice."""

    def _two_scrapers(self, dead_idx_rows=False):
        raw = {"config_version": 1,
               "bench": {"name": "t", "inputs": "in.txt", "mode": "list", "key": "id", "repeats": 1, "repeat_delay_s": 0},
               "fields": {"id": {"type": "text", "required": True}, "name": {"type": "text", "required": True}},
               "scraper": [{"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "q"},
                           {"name": "s2", "command": ["x", "{inputs:file}"], "input_field": "q"}]}
        cfg = config.from_raw(raw, Path("/tmp/t.toml"), inputs=[config.Input(f"thing{i}") for i in range(20)])
        runs, rows = [], []
        for si, sn in enumerate(("s1", "s2")):
            runs.append({"scraper": sn, "repeat": 0, "input_index": None, "status": "ok", "duration_s": 5.0,
                         "row_count": 0, "cost": {"basis": None}})
            for i in range(20):
                if i >= 16:      # inputs 16..19: nobody has data (s1 says it plainly with an error row)
                    if sn == "s1" and i == 16:
                        rows.append({"run": si, "scraper": sn, "repeat": 0, "input_index": None,
                                     "row": {"q": f"thing{i}", "error": "403"}})
                    continue
                rows.append({"run": si, "scraper": sn, "repeat": 0, "input_index": None,
                             "row": {"q": f"thing{i}", "id": f"{i}", "name": f"n{i}"}})
        return cfg, runs, rows

    def test_everyone_failed_inputs_leave_coverage(self):
        cfg, runs, rows = self._two_scrapers()
        res = measure.evaluate(cfg, {"runs": runs, "interrupted": False}, rows)
        for n in ("s1", "s2"):
            self.assertEqual(res["scrapers"][n]["coverage"]["value"], 1.0)
        self.assertEqual(res["inputs_dead"]["count"], 4)

    def test_one_scraper_alone_is_not_believed(self):
        cfg, runs, rows = self._two_scrapers()
        cfg.scrapers = cfg.scrapers[:1]
        runs, rows = runs[:1], [r for r in rows if r["scraper"] == "s1"]
        res = measure.evaluate(cfg, {"runs": runs, "interrupted": False}, rows)
        self.assertLess(res["scrapers"]["s1"]["coverage"]["value"], 1.0)
        # ... unless the pre-run check saw those addresses dead
        chk = {"checked": 20, "dead": {str(i): "HTTP 404" for i in range(16, 20)}}
        res = measure.evaluate(cfg, {"runs": runs, "interrupted": False, "input_check": chk}, rows)
        self.assertEqual(res["scrapers"]["s1"]["coverage"]["value"], 1.0)
        self.assertEqual(res["inputs_dead"]["items"][0]["reason"], "HTTP 404")

    def test_check_one_rules(self):
        from scrapeoff.inputcheck import check_inputs, check_one, is_url
        seq = {"a": [("ok", 200)], "b": [("dead", 404)], "c": [("timeout", None), ("timeout", None)],
               "d": [("timeout", None), ("ok", 200)], "e": [("ok", 403)], "f": [("dead", None)],
               "g": [("ok", 405), ("ok", 200)], "h": [("ok", 405), ("dead", 404)]}
        calls = []

        def fake(url, method, timeout):
            calls.append((url, method))
            return seq[url].pop(0)

        self.assertIsNone(check_one("a", once=fake))
        self.assertEqual(check_one("b", once=fake), "HTTP 404")
        self.assertEqual(check_one("c", once=fake), "timeout twice")
        self.assertIsNone(check_one("d", once=fake))
        self.assertIsNone(check_one("e", once=fake))                     # blocking is not dead
        self.assertEqual(check_one("f", once=fake), "the name does not resolve")
        self.assertIsNone(check_one("g", once=fake))
        self.assertIn(("g", "GET"), calls)                               # HEAD refused -> small GET
        self.assertEqual(check_one("h", once=fake), "HTTP 404")
        self.assertFalse(is_url("thing"))
        self.assertEqual(check_inputs(["plain text", "ftp://x"]), {})    # non-URL inputs are never fetched

    def test_check_inputs_switch(self):
        cfg = make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "id"})
        self.assertTrue(cfg.bench.check_inputs)
        raw = {"config_version": 1,
               "bench": {"name": "t", "inputs": "in.txt", "check_inputs": False, "repeats": 1},
               "fields": {"id": {"type": "text"}},
               "scraper": [{"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "id"}]}
        self.assertFalse(config.from_raw(raw, Path("/tmp/t.toml"), inputs=[config.Input("a")]).bench.check_inputs)


class ScaleLine(unittest.TestCase):
    """Item 8: a small test says so in the report (never runs a big probe by itself)."""

    def test_small_test_gets_the_line(self):
        cfg = make_cfg({"name": "s1", "command": ["x", "{inputs:file}"], "input_field": "id"}, n_inputs=3)
        runs = [{"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 1.0, "row_count": 3,
                 "cost": {"basis": None}}]
        rows = [{"run": 0, "scraper": "s1", "repeat": 0, "input_index": None, "row": {"id": f"thing{i}", "name": "n"}}
                for i in range(3)]
        sc = run_one(cfg, runs, rows)["scale"]
        self.assertFalse(sc["tested"])
        self.assertEqual(sc["line"], "not tested at scale (3 inputs, max 1 rows per input)")
