"""Failing unit tests proving each of the 12 bugs in the v2 review, section 2.

Written proof-first (every test asserts the desired fixed behavior and fails on the unpatched code).
"""
from __future__ import annotations

import gzip
import json
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from scrapeoff import (
    agree,
    bench,
    check as check_mod,
    config,
    fields,
    init as init_mod,
    link,
    measure,
    report,
    util,
    verify,
)
from scrapeoff.runners.apify import RunResult
from scrapeoff.runners.command import CommandRunner


class ReviewBug01ApifyRowsPathVerify(unittest.TestCase):
    """Bug 1: Apify scraper with `rows = "items"` records unflattened row_count, breaking verify."""

    def test_apify_rows_path_passes_verify(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "in.txt").write_text("q1\n", encoding="utf-8")
            (d / "c.toml").write_text(
                'config_version = 1\n'
                '[bench]\nname = "apify-rows"\ninputs = "in.txt"\nmode = "list"\nkey = "id"\nrepeats = 1\nrepeat_delay_s = 0\n'
                '[fields]\nid = { type = "text", required = true }\n'
                '[[scraper]]\nname = "actor1"\napify = "u/a"\ninput = { q = "{input}" }\nrows = "items"\n',
                encoding="utf-8",
            )
            cfg = config.load(d / "c.toml")

            class FakeApify:
                current_run = None
                settle_s = 0.0

                def run(self, s, actor_input, timeout_s, cap_usd, repeat, input_index=None):
                    return RunResult(
                        scraper=s.name, repeat=repeat, input_index=input_index, status="ok",
                        run_id="r1", dataset_id="d1",
                        rows=[{"items": [{"id": "1"}, {"id": "2"}]}],
                        cost={"basis": "billed", "usd": 0.01},
                    )

                def settle_costs(self, runs):
                    pass

            res = bench.run_bench(cfg, 1.0, apify=FakeApify(), log=lambda _: None)
            runs_json = []
            rows_out = []
            for i, r in enumerate(res.runs):
                dj = r.to_json()
                dj["link"] = bench.link_stats(res.linked[i])
                runs_json.append(dj)
                for l in res.linked[i]:
                    rows_out.append({
                        "run": i, "scraper": r.scraper, "repeat": r.repeat,
                        "input_index": l.input_index, "link": l.method, "row": l.row,
                    })
            blob = report.rows_bytes(rows_out)
            doc = {
                "versions": {}, "started_at": "2026-12-09T00:00:00Z", "finished_at": "2026-12-09T00:00:01Z",
                "config_fingerprint": cfg.fingerprint, "inputs_fingerprint": cfg.inputs_fingerprint,
                "budget_usd": 1.0, "spent_usd": 0.01, "interrupted": False, "runs": runs_json,
            }
            rep = report.build(cfg, doc, rows_out, util.sha256_of(blob))
            out_dir = d / "out"
            report.write_all(rep, out_dir, blob, env={})
            ch = verify.verify(out_dir / "report.json", online=False)
            self.assertEqual(rep["runs"][0]["row_count"], 2)
            self.assertEqual(ch.failed, [], f"verify failed: {ch.failed}")


class ReviewBug02RedactPlaceholderVerify(unittest.TestCase):
    """Bug 2: redact() replaces placeholders in secret-named keys, breaking verify."""

    def test_redact_preserves_placeholders_and_verify_passes(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "in.txt").write_text("s1\n", encoding="utf-8")
            (d / "c.toml").write_text(
                'config_version = 1\n'
                '[bench]\nname = "red-ph"\ninputs = "in.txt"\nrepeats = 1\nrepeat_delay_s = 0\n'
                '[fields]\nid = { type = "text", required = true }\n'
                '[[scraper]]\nname = "a"\napify = "u/a"\n'
                'input = { search_tokens = "{inputs:list}", api_key = "real_secret_xyz" }\n'
                'input_field = "id"\n',
                encoding="utf-8",
            )
            cfg = config.load(d / "c.toml")
            rows_out = [{"run": 0, "scraper": "a", "repeat": 0, "input_index": 0, "link": "exact", "row": {"id": "s1"}}]
            blob = report.rows_bytes(rows_out)
            doc = {
                "versions": {},
                "runs": [{"scraper": "a", "repeat": 0, "input_index": None, "status": "ok", "row_count": 1,
                          "cost": {"basis": "billed", "usd": 0.0}}],
                "budget_usd": 1.0, "spent_usd": 0.0, "interrupted": False,
            }
            rep = report.build(cfg, doc, rows_out, util.sha256_of(blob))
            out_dir = d / "out"
            report.write_all(rep, out_dir, blob, env={})
            inp = rep["config"]["scraper"][0]["input"]
            self.assertEqual(inp["search_tokens"], "{inputs:list}")
            self.assertEqual(inp["api_key"], report.REDACTED)
            ch = verify.verify(out_dir / "report.json", online=False)
            self.assertEqual(ch.failed, [], f"verify failed: {ch.failed}")


class ReviewBug03CommandRunnerMaxOutputRace(unittest.TestCase):
    """Bug 3: CommandRunner max_output race silently truncates output and marks run ok."""

    def test_fast_exiting_process_over_max_output_fails(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            script = d / "fast_big.py"
            script.write_text(
                'import json, sys\n'
                'sys.stdout.write("".join(json.dumps({"id": str(i), "v": "x"*20}) + "\\n" for i in range(2500)))\n'
                'sys.stdout.flush()\n',
                encoding="utf-8",
            )
            runner = CommandRunner(d, max_output=80_000)
            spec = config.ScraperSpec(name="fast", kind="command", command=[sys.executable, str(script)])
            res = runner.run(spec, [sys.executable, str(script)], timeout_s=10.0, repeat=0)
            self.assertEqual(res.status, "failed")
            self.assertIn("output over", res.error or "")


class ReviewBug04ParallelCtrlC(unittest.TestCase):
    """Bug 4: Ctrl-C under parallel > 1 blocks on slow workers and loses already-finished runs."""

    def test_parallel_ctrl_c_returns_quickly_and_keeps_finished_runs(self):
        raw = {
            "config_version": 1,
            "bench": {"name": "p", "inputs": "in.txt", "repeats": 1, "repeat_delay_s": 0, "parallel": 2},
            "fields": {"id": {"type": "text", "required": True}},
            "scraper": [
                {"name": "fast_done", "command": ["echo", "{input}"]},
                {"name": "slow_hang", "command": ["echo", "{input}"]},
            ],
        }
        cfg = config.from_raw(raw, Path("/tmp/p.toml"), inputs=[config.Input("1")])

        class FakeCmd:
            def run(self, scraper, args, timeout_s, repeat, input_index=None, inputs=None):
                if scraper.name == "fast_done":
                    time.sleep(0.02)
                    return RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index,
                                     status="ok", rows=[{"id": "1"}])
                time.sleep(1.5)
                return RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index,
                                 status="ok", rows=[{"id": "1"}])

        t0 = time.perf_counter()
        timer = threading.Timer(0.15, lambda: os.kill(os.getpid(), signal.SIGINT))
        timer.start()
        try:
            res = bench.run_bench(cfg, 1.0, command_runner=FakeCmd(), log=lambda _: None)
        finally:
            timer.cancel()
        elapsed = time.perf_counter() - t0
        self.assertTrue(res.interrupted)
        self.assertLess(elapsed, 0.9, f"Ctrl-C blocked for {elapsed:.2f}s waiting on slow worker")
        self.assertGreaterEqual(len(res.runs), 1, "already-finished fast_done run was discarded on Ctrl-C")
        self.assertEqual(res.runs[0].scraper, "fast_done")


class ReviewBug05StaleOutputFile(unittest.TestCase):
    """Bug 5: Stale output_file from repeat 1 is reused when repeat 2 writes nothing."""

    def test_stale_output_file_is_not_reused(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            script = d / "writer.py"
            script.write_text(
                'import json\nfrom pathlib import Path\n'
                'marker = Path("ran_once")\n'
                'if not marker.exists():\n'
                '    marker.write_text("1")\n'
                '    Path("out.json").write_text(json.dumps([{"id": "1", "title": "from_repeat_1"}]))\n',
                encoding="utf-8",
            )
            (d / "in.txt").write_text("1\n", encoding="utf-8")
            (d / "c.toml").write_text(
                f'config_version = 1\n[bench]\nname = "of"\ninputs = "in.txt"\nkey = "id"\nrepeats = 2\nrepeat_delay_s = 0\n'
                f'[fields]\nid = {{ type = "text", required = true }}\ntitle = {{ type = "text", required = true }}\n'
                f'[[scraper]]\nname = "s"\ncommand = ["{sys.executable}", "writer.py", "{{inputs:file}}"]\n'
                f'input_field = "id"\noutput_file = "out.json"\n',
                encoding="utf-8",
            )
            cfg = config.load(d / "c.toml")
            res = bench.run_bench(cfg, 1.0, command_runner=CommandRunner(d), log=lambda _: None)
            self.assertEqual(len(res.runs[0].rows), 1)
            self.assertEqual(len(res.runs[1].rows), 0, "repeat 2 reused stale output_file from repeat 1")
            self.assertEqual(res.runs[1].status, "failed")


class ReviewBug06LinkerThrashing(unittest.TestCase):
    """Bug 6: Linker.find O(N*M) regex-cache thrashing on containment/unmatched lookups."""

    def test_linker_containment_and_miss_fast_and_accurate(self):
        inputs = [config.Input(str(1000000 + i)) for i in range(5000)]
        inputs.append(config.Input("https://apps.apple.com/us/app/facebook/id284882215"))
        inputs.append(config.Input("AAPL - Apple Inc."))
        lk = link.Linker(inputs)

        t0 = time.perf_counter()
        for k in range(20):
            # Unmatched wrapped URL
            self.assertEqual(lk.find(f"https://apps.apple.com/us/app/id999999{k:02d}"), (None, "none"))
        # Matched wrapped URL (digits touching letters)
        self.assertEqual(lk.find("https://apps.apple.com/us/app/id1001234"), (1234, "contains"))
        # Short input inside long value, and short value inside long input
        self.assertEqual(lk.find("284882215"), (5000, "contains"))
        self.assertEqual(lk.find("AAPL"), (5001, "contains"))
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f"20+ containment/miss lookups on 5k inputs took {elapsed:.2f}s (regex thrashing)")


class ReviewBug07CompilePathRegression(unittest.TestCase):
    """Bug 7: Step-B compile_path diverges from get_path on '01' and crashes on '--1'."""

    def test_leading_zero_and_double_dash(self):
        obj = {"offers": {"01": {"price": 9.99}}}
        self.assertEqual(util.get_path(obj, "offers.01.price"), 9.99)
        self.assertEqual(util.compile_path("offers.01.price")(obj), 9.99)
        obj2 = {"a": {"--1": {"b": 42}}}
        self.assertEqual(util.get_path(obj2, "a.--1.b"), 42)
        self.assertEqual(util.compile_path("a.--1.b")(obj2), 42)

    def test_property_compile_path_equals_get_path_everywhere(self):
        objects = [
            {"a": {"b": 1, "0": "zero", "01": "zero-one", "-1": "neg", "--1": "dd", "-": "dash", "": "empty"}},
            {"offers": {"01": {"price": 9.99}, "1": {"price": 1.11}}},
            {"arr": [{"x": 10}, {"x": 20}, {"x": 30}]},
            [{"k": "first"}, {"k": "last"}],
            {"0": [{"-1": "in-dict"}, "in-list"]},
            {"nested": {"a": [1, [2, {"01": "ok", "1": "wrong"}]]}},
            {"": {"": "empty-keys"}},
            {},
            [],
            None,
            42,
            "string",
        ]
        paths = [
            None, "", "a", "0", "01", "-1", "--1", "-", "1-", "99", "-99",
            "a.b", "a.0", "a.01", "a.-1", "a.--1", "a.-", "a.", ".a", ".", "..",
            "offers.01.price", "offers.1.price", "offers.001.price",
            "arr.0.x", "arr.1.x", "arr.-1.x", "arr.01.x", "arr.-01.x", "arr.--1.x", "arr.99.x", "arr.-99.x",
            "0.k", "1.k", "-1.k", "01.k", "--1.k", "-.k",
            "0.0.-1", "0.1", "0.-1",
            "nested.a.1.1.01", "nested.a.1.1.1", "nested.a.01.01.01",
            "missing.path.here",
        ]
        for p in paths:
            fn = util.compile_path(p)
            for obj in objects:
                want = util.get_path(obj, p)
                got = fn(obj)
                self.assertEqual(got, want, f"mismatch for path={p!r} on obj={obj!r}: compile_path={got!r} != get_path={want!r}")


class ReviewBug08InitScalarList(unittest.TestCase):
    """Bug 8: scrapeoff init emits type='text' for scalar lists like tags=['news', 'tech'] which then fail check()."""

    def test_init_scalar_list_validates_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            sample = [{"id": str(i), "title": f"Post {i}", "tags": ["news", "tech"]} for i in range(20)]
            (d / "sample.json").write_text(json.dumps(sample), encoding="utf-8")
            init_mod.init_config(d / "sample.json", d / "scrapeoff.toml")
            (d / "inputs.txt").write_text("\n".join(str(i) for i in range(20)) + "\n", encoding="utf-8")
            cfg = config.load(d / "scrapeoff.toml")
            rows = [{"run": 0, "scraper": "mine", "repeat": 0, "input_index": i, "row": sample[i]} for i in range(20)]
            m = measure.evaluate(
                cfg,
                {"runs": [{"scraper": "mine", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}}]},
                rows,
            )
            tags_m = m["scrapers"]["mine"]["fields"]["tags"]
            self.assertEqual(tags_m["value"], 1.0, f"init-generated tags field failed on its own sample: {tags_m}")
            self.assertEqual(tags_m["failures"], {})


class ReviewBug09UrlKeyNorm(unittest.TestCase):
    """Bug 9: bench.key with type='url' uses norm_text (.lower()) instead of norm_url."""

    def test_url_key_uses_norm_url(self):
        raw = {
            "config_version": 1,
            "bench": {"name": "urlkey", "inputs": "in.txt", "mode": "list", "key": "url", "repeats": 1, "repeat_delay_s": 0},
            "fields": {"url": {"type": "url", "required": True}, "title": {"type": "text", "required": True}},
            "scraper": [
                {"name": "s1", "command": ["echo", "{input}"]},
                {"name": "s2", "command": ["echo", "{input}"]},
            ],
        }
        cfg = config.from_raw(raw, Path("/tmp/uk.toml"), inputs=[config.Input("q1")])
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
             "row": {"url": "https://www.example.com/p/1/?utm_source=ig", "title": "Item 1"}},
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
             "row": {"url": "https://example.com/v/AbCdEf", "title": "Video 1"}},
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
             "row": {"url": "https://example.com/v/abcdef", "title": "Video 2"}},
            {"run": 1, "scraper": "s2", "repeat": 0, "input_index": 0,
             "row": {"url": "https://example.com/p/1", "title": "Item 1"}},
        ]
        runs = [{"scraper": "s1", "repeat": 0, "status": "ok"}, {"scraper": "s2", "repeat": 0, "status": "ok"}]
        m = measure.evaluate(cfg, {"runs": runs}, rows)
        self.assertEqual(m["scrapers"]["s1"]["rows"]["duplicates"], 0, "case-sensitive URL paths falsely collided as duplicate")
        self.assertEqual(m["disagreement"]["matched_rows"], 1, "equivalent URLs with www/utm failed to match")


class ReviewBug10DateUtcAndBasicIso(unittest.TestCase):
    """Bug 10: Offset timestamps compare local .date() instead of UTC, and colon-less ISO treated as date-only."""

    def test_utc_date_comparison_and_basic_iso_time(self):
        sp = config.FieldSpec("d", type="date")
        # 2026-12-09T23:30:00-05:00 == 2026-12-10T04:30:00Z -> UTC date is 2026-12-10
        self.assertEqual(agree.compare("2026-12-09T23:30:00-05:00", "2026-12-10", sp), agree.EQUAL)
        self.assertEqual(agree.compare("2026-12-10T04:30:00Z", "2026-12-10", sp), agree.EQUAL)
        # Colon-less basic ISO timestamps 22 hours apart must DIFFER, not be treated as date-only
        self.assertEqual(agree.compare("20261209T010000Z", "20261209T230000Z", sp), agree.DIFFER)
        # Engine parse_date_compact must agree too
        c1 = fields.parse_date_compact("2026-12-09T23:30:00-05:00")
        c2 = fields.parse_date_compact("2026-12-10")
        self.assertEqual(c1[1], c2[1], "parse_date_compact day_ordinal should use UTC date")
        cb1 = fields.parse_date_compact("20261209T010000Z")
        self.assertFalse(cb1[2], "basic ISO with time must not be flagged is_date_only")


class ReviewBug11NanInfinityJson(unittest.TestCase):
    """Bug 11: NaN/Infinity writes non-RFC-8259 JSON into rows.jsonl.gz and report.json."""

    def test_nan_and_infinity_produce_strict_rfc8259_json(self):
        def strict_loads(s: str):
            def bad(c):
                raise ValueError(f"invalid JSON token {c}")
            return json.loads(s, parse_constant=bad)

        rows_out = [{"run": 0, "scraper": "s", "repeat": 0, "input_index": 0, "link": "exact",
                     "row": {"id": "1", "x": float("nan"), "y": float("inf"), "z": float("-inf")}}]
        raw_gz = gzip.decompress(report.rows_bytes(rows_out)).decode("utf-8")
        parsed_row = strict_loads(raw_gz)
        self.assertIsNone(parsed_row["row"]["x"])
        self.assertIsNone(parsed_row["row"]["y"])
        self.assertIsNone(parsed_row["row"]["z"])

        canon_str = util.canonical_json({"a": float("nan"), "b": [float("inf")]})
        self.assertEqual(strict_loads(canon_str), {"a": None, "b": [None]})

        rep_str = report.dumps({"val": float("nan"), "big": [float("inf")] * 25})
        parsed_rep = strict_loads(rep_str)
        self.assertIsNone(parsed_rep["val"])
        self.assertTrue(all(v is None for v in parsed_rep["big"]))


class ReviewBug12CheckBaselineRegressions(unittest.TestCase):
    """Bug 12: check --baseline silently passes A->ungraded and deleted baseline scrapers."""

    def test_check_baseline_catches_ungraded_and_deleted_scraper(self):
        base = {
            "complete": True,
            "scrapers": {
                "s1": {"grade": {"letter": "A", "score": 96.0}, "coverage": {"value": 1.0}},
                "s2": {"grade": {"letter": "A", "score": 95.0}, "coverage": {"value": 1.0}},
            },
        }
        now = {
            "complete": True,
            "scrapers": {
                "s1": {"grade": {"letter": None, "score": 96.0, "reason": "ungraded: 1 repeat(s)"},
                       "coverage": {"value": 1.0}},
            },
        }
        probs = check_mod.check(now, min_grade=None, baseline=base)
        self.assertTrue(any("s1" in p for p in probs), f"A->ungraded not caught: {probs}")
        self.assertTrue(any("s2" in p for p in probs), f"deleted baseline scraper not caught: {probs}")


if __name__ == "__main__":
    unittest.main()
