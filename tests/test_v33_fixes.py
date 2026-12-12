"""3.3.0 fixes, each from a real graded run: timeout default, rows that describe pages, declared error rows."""
from __future__ import annotations

import unittest
from pathlib import Path

from scrapeoff import config, measure


def _raw(**bench_extra) -> dict:
    """A page-checker style config: one row per URL saying what the page is."""
    bench = {"name": "pc", "inputs": "in.txt", "mode": "detail", "key": "url", "repeats": 2, "repeat_delay_s": 0}
    bench.update(bench_extra)
    return {
        "config_version": 1,
        "bench": bench,
        "fields": {
            "url": {"type": "url", "required": True},
            "verdict": {"type": "text", "required": True},
            "ok": {"type": "bool", "required": True},
            "reason": {"type": "text"},
            "status": {"type": "number"},
            "contentType": {"type": "text"},
            "bytes": {"type": "number"},
        },
        "scraper": [{"name": "pc", "command": ["echo", "{inputs:file}"], "input_field": "url"}],
    }


N = 26


def _rows() -> tuple[list, dict]:
    """20 clean pages, 4 honest 'access denied' verdicts, 2 'could not fetch' rows, two repeats."""
    rows = []
    for rep in range(2):
        for i in range(N):
            url = f"https://site{i}.example/p"
            if i < 20:
                r = {"url": url, "verdict": "ok", "ok": True, "reason": "no block signal found", "status": 200,
                     "contentType": "text/html", "bytes": 1000 + i}
            elif i < 24:
                r = {"url": url, "verdict": "soft_block", "ok": False, "reason": 'access-denied (text: "Access Denied")'}
            else:
                r = {"url": url, "verdict": "fetch_error", "ok": False, "reason": "no answer"}
            rows.append({"run": rep, "scraper": "pc", "repeat": rep, "input_index": i, "row": r})
    doc = {"runs": [{"scraper": "pc", "repeat": rep, "status": "ok", "duration_s": 1.0, "row_count": N}
                    for rep in range(2)]}
    return rows, doc


def _cfg(raw: dict) -> config.Config:
    inputs = [config.Input(f"https://site{i}.example/p") for i in range(N)]
    return config.from_raw(raw, Path("/tmp/pc.toml"), inputs=inputs)


class TimeoutDefault(unittest.TestCase):
    def test_default_is_300_and_explicit_wins(self):
        self.assertEqual(_cfg(_raw()).bench.timeout_s, 300)
        self.assertEqual(_cfg(_raw(timeout_s=60)).bench.timeout_s, 60)


class RowsDescribePages(unittest.TestCase):
    def _both(self, cfg):
        rows, doc = _rows()
        eng = measure.evaluate(cfg, doc, rows)["scrapers"]["pc"]
        ref = measure.measure_all(cfg, doc["runs"], rows)["scrapers"]["pc"]
        return eng, ref

    def test_without_keys_honest_verdicts_are_fake(self):
        eng, _ = self._both(_cfg(_raw()))
        self.assertEqual(eng["rows"]["fake"], 8)   # the four "Access Denied" verdicts, per repeat

    def test_describe_pages_and_error_rows(self):
        cfg = _cfg(_raw(rows_describe_pages=True, error_rows={"verdict": ["fetch_error"]}))
        eng, ref = self._both(cfg)
        for m in (eng, ref):
            self.assertEqual(m["rows"]["fake"], 0)
            self.assertEqual(m["rows"]["error_rows"], 4)   # fetch_error rows: against coverage, not fake
            self.assertEqual(m["rows"]["good"], 48)        # 20 clean + 4 soft_block, per repeat

    def test_error_rows_without_describe_pages(self):
        eng, ref = self._both(_cfg(_raw(error_rows={"verdict": ["fetch_error"]})))
        for m in (eng, ref):
            self.assertEqual(m["rows"]["error_rows"], 4)
            self.assertEqual(m["rows"]["fake"], 8)   # soft_block rows still judged by the block scan
            self.assertEqual(m["rows"]["good"], 40)


class CompositeKey(unittest.TestCase):
    """One product in two lists of the same input was a duplicate; with a composite key it is two rows."""

    def _run(self, key):
        raw = {
            "config_version": 1,
            "bench": {"name": "ck", "inputs": "in.txt", "mode": "list", "key": key, "repeats": 2, "repeat_delay_s": 0},
            "fields": {"pid": {"type": "text", "required": True}, "title": {"type": "text", "required": True}},
            "scraper": [{"name": "s", "command": ["echo", "{inputs:file}"], "input_field": "cat"}],
        }
        inputs = [config.Input(f"c{i}") for i in range(3)]
        cfg = config.from_raw(raw, Path("/tmp/ck.toml"), inputs=inputs)
        rows = []
        for rep in range(2):
            for i in range(3):
                for lst in ("top", "new"):
                    for p in range(4):
                        rows.append({"run": rep, "scraper": "s", "repeat": rep, "input_index": i,
                                     "row": {"pid": f"P{i}{p}", "title": f"Item {i} {p} long enough", "cat": f"c{i}",
                                             "listType": lst}})
        doc = {"runs": [{"scraper": "s", "repeat": rep, "status": "ok", "duration_s": 1.0, "row_count": 24}
                        for rep in range(2)]}
        eng = measure.evaluate(cfg, doc, rows)["scrapers"]["s"]["rows"]
        ref = measure.measure_all(cfg, doc["runs"], rows)["scrapers"]["s"]["rows"]
        return eng, ref

    def test_plain_string_key_counts_duplicates(self):
        eng, ref = self._run("pid")
        self.assertEqual(eng["duplicates"], 24)
        self.assertEqual(ref["duplicates"], 24)

    def test_composite_key_keeps_both_lists(self):
        eng, ref = self._run(["pid", "listType"])
        self.assertEqual(eng["duplicates"], 0)
        self.assertEqual(ref["duplicates"], 0)
        self.assertEqual(eng["good"], 48)

    def test_bad_key_refused(self):
        for bad in ([], ["pid", "pid"], ["pid", ""], 5, ["nope"]):
            with self.assertRaises(config.ConfigError):
                self._run(bad)


class SmallOnes(unittest.TestCase):
    def test_cost_with_no_rows_is_not_available(self):
        from scrapeoff.html import format_axes_text
        raw = {
            "config_version": 1,
            "bench": {"name": "t", "inputs": "in.txt", "mode": "list", "key": "id", "repeats": 2, "repeat_delay_s": 0},
            "fields": {"id": {"type": "text", "required": True}},
            "scraper": [{"name": "a", "apify": "x/y", "input": {"q": "{inputs:list}"}, "input_field": "q"}],
        }
        cfg = config.from_raw(raw, Path("/tmp/t.toml"), inputs=[config.Input(f"q{i}") for i in range(20)])
        runs = [{"scraper": "a", "repeat": rep, "status": "timeout", "duration_s": 300.0, "row_count": 0,
                 "cost": {"usd": 0.004, "basis": "billed"}} for rep in range(2)]
        g = measure.evaluate(cfg, {"runs": runs}, [])["scrapers"]["a"]["grade"]
        cst = g["axes"]["cst"]
        self.assertEqual((cst["display"], cst["reason"], cst["usd_per_1k_good_rows"]), ("n/a", "no rows", None))
        self.assertIn("CST:n/a (no rows)", format_axes_text(g["axes"]))

    def test_missing_speed_class_warns_once(self):
        import contextlib
        import io
        import tempfile
        from scrapeoff import cli
        self.assertEqual(_cfg(_raw()).warnings.count(config.SPEED_CLASS_WARNING), 1)
        self.assertNotIn(config.SPEED_CLASS_WARNING, _cfg(_raw(speed_class="http")).warnings)
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "s.toml"
            (Path(t) / "in.txt").write_text("\n".join(f"https://site{i}.example/p" for i in range(N)))
            p.write_text('config_version = 1\n[bench]\nname = "x"\ninputs = "in.txt"\nkey = "url"\n'
                         '[fields]\nurl = { type = "url", required = true }\n'
                         '[[scraper]]\nname = "pc"\ncommand = ["echo", "{input}"]\n')
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                cfg = cli._load_cfg(str(p))
            self.assertEqual(cfg.bench.speed_class, "none")
            self.assertEqual(err.getvalue().count("no speed letter"), 1)
            self.assertEqual(cfg.warnings.count(config.SPEED_CLASS_WARNING), 1)

    def test_measure_and_report_read_speed_class_from_config(self):
        rows, doc = _rows()
        for sc in ("api", "browser"):
            m = measure.evaluate(_cfg(_raw(speed_class=sc)), doc, rows)
            self.assertEqual(m["scrapers"]["pc"]["grade"]["axes"]["spd"]["speed_class"], sc)

    def test_unlinked_error_rows_note(self):
        from scrapeoff.util import link_note
        note = link_note(20, 10, ['"x"'], False, unlinked_errors=10)
        self.assertTrue(note.startswith("10 unlinked rows are error rows without the input field: put the input in them"))
        self.assertNotIn("prefix", note)
        self.assertIn("prefix", link_note(20, 10, [], False, unlinked_errors=9))


class ErrorRowsConfig(unittest.TestCase):
    def test_bad_values_refused(self):
        for bad in ({"nope": ["x"]}, {"verdict": "fetch_error"}, {"verdict": []}, {"verdict": [{"a": 1}]}, ["verdict"]):
            with self.assertRaises(config.ConfigError):
                _cfg(_raw(error_rows=bad))

    def test_default_off(self):
        b = _cfg(_raw()).bench
        self.assertFalse(b.rows_describe_pages)
        self.assertEqual(b.error_rows, {})


if __name__ == "__main__":
    unittest.main()
