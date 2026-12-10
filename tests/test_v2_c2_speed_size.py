"""Proof-first tests for 2.0 (speed & size targets from docs/v2-TODO.md).

Written before the C2 implementation so every test proves the target behavior.
"""
from __future__ import annotations

import contextlib
import copy
import gzip
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scrapeoff import bench, check as check_mod, cli, config, html, link, markdown, measure, report, util, verify
from scrapeoff.runners.apify import RunResult
from scrapeoff.runners.command import CommandRunner


def _quiet_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class C2Schema2SmallReport(unittest.TestCase):
    """review #1: report.json drops scrapers.*.inputs and inputs.values; per-input data lives in inputs.jsonl.gz."""

    def _make_run(self, d: Path, n_inputs: int = 250) -> Path:
        (d / "in.txt").write_text("\n".join(f"item_{i:05d}" for i in range(n_inputs)) + "\n", encoding="utf-8")
        (d / "s.py").write_text(
            "import json, sys\n"
            "mode = sys.argv[1]\n"
            "for idx, line in enumerate(open(sys.argv[2], encoding='utf-8')):\n"
            "    v = line.strip()\n"
            "    if not v: continue\n"
            "    if mode == 'weak' and idx % 5 == 0:\n"
            "        continue\n"
            "    print(json.dumps({'id': v, 'title': f'Title {v}', 'price': f'${10 + (idx % 50)}.99'}))\n",
            encoding="utf-8",
        )
        (d / "c.toml").write_text(
            f'config_version = 1\n'
            f'[bench]\nname = "small-rep"\ninputs = "in.txt"\nmode = "detail"\nkey = "id"\n'
            f'repeats = 2\nrepeat_delay_s = 0\ntimeout_s = 30\n'
            f'[fields]\nid = {{ type = "text", required = true }}\n'
            f'title = {{ type = "text", required = true }}\n'
            f'price = {{ type = "money" }}\n'
            f'[[scraper]]\nname = "good"\ncommand = ["{sys.executable}", "s.py", "good", "{{inputs:file}}"]\n'
            f'input_field = "id"\ncost = {{ declared_per_1k = 1.5 }}\n'
            f'[[scraper]]\nname = "weak"\ncommand = ["{sys.executable}", "s.py", "weak", "{{inputs:file}}"]\n'
            f'input_field = "id"\n',
            encoding="utf-8",
        )
        out = d / "out"
        rc, _, err = _quiet_cli(["run", str(d / "c.toml"), "--out", str(out)])
        self.assertEqual(rc, 0, err)
        return out

    def test_report_json_omits_per_input_arrays_and_writes_inputs_jsonl_gz(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            out = self._make_run(d, n_inputs=250)
            rep_path = out / "report.json"
            inp_path = out / "inputs.jsonl.gz"
            self.assertTrue(inp_path.exists(), "inputs.jsonl.gz was not written")

            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertEqual(rep["schema"], 3)  # Schema 3 in scrapeoff 3.0.0 (additive over Schema 2)
            # Top-level inputs omits `values` and references inputs.jsonl.gz + sha256
            self.assertEqual(rep["inputs"]["count"], 250)
            self.assertNotIn("values", rep["inputs"])
            self.assertEqual(rep["inputs"]["file"], "inputs.jsonl.gz")
            self.assertTrue(str(rep["inputs"].get("file_fingerprint", "")).startswith("sha256:"))
            # Per-scraper dicts omit `inputs`
            for sname, sdict in rep["scrapers"].items():
                self.assertNotIn("inputs", sdict, f"scrapers.{sname}.inputs still embedded in report.json")

            # report.json stays tiny (<< 50 KB for 250 inputs, and <= 200 KB even at 100k+ inputs)
            self.assertLess(rep_path.stat().st_size, 50_000)

            # inputs.jsonl.gz holds one JSON object per input with value + per-scraper states
            lines = [json.loads(l) for l in gzip.decompress(inp_path.read_bytes()).decode("utf-8").splitlines() if l]
            self.assertEqual(len(lines), 250)
            self.assertEqual(lines[0]["index"], 0)
            self.assertEqual(lines[0]["value"], "item_00000")
            self.assertEqual(lines[0]["scrapers"]["good"]["state"], "resolved")
            self.assertEqual(lines[0]["scrapers"]["weak"]["state"], "missed")
            self.assertEqual(lines[1]["scrapers"]["weak"]["state"], "resolved")

            # report.html and report.md still render unresolved input values from inputs.jsonl.gz
            h = (out / "report.html").read_text(encoding="utf-8")
            m = (out / "report.md").read_text(encoding="utf-8")
            self.assertIn("item_00000", h)
            self.assertIn("item_00000", m)
            # Also works when render_html / render_markdown is called later from disk via base_dir
            h2 = html.render_html(rep, base_dir=out)
            m2 = markdown.render_markdown(rep, base_dir=out)
            self.assertIn("item_00000", h2)
            self.assertIn("item_00000", m2)

            # verify --offline passes and catches tampering of inputs.jsonl.gz (both fingerprint and content)
            ch = verify.verify(rep_path, online=False)
            self.assertEqual(ch.failed, [], ch.items)

            # Tamper inputs.jsonl.gz without updating file_fingerprint -> caught
            bad_dir = d / "tamper1"
            bad_dir.mkdir()
            for fn in ("report.json", "rows.jsonl.gz", "inputs.jsonl.gz"):
                (bad_dir / fn).write_bytes((out / fn).read_bytes())
            t_lines = [json.loads(l) for l in gzip.decompress((bad_dir / "inputs.jsonl.gz").read_bytes()).decode().splitlines()]
            t_lines[0]["scrapers"]["weak"]["state"] = "resolved"
            t_blob = gzip.compress("\n".join(util.canonical_json(x) for x in t_lines).encode("utf-8"), mtime=0)
            (bad_dir / "inputs.jsonl.gz").write_bytes(t_blob)
            ch_bad1 = verify.verify(bad_dir / "report.json", online=False)
            self.assertTrue(ch_bad1.failed, "tampered inputs.jsonl.gz not caught by verify")

            # Tamper inputs.jsonl.gz AND forge file_fingerprint -> STILL caught by recomputation!
            rep_forged = copy.deepcopy(rep)
            rep_forged["inputs"]["file_fingerprint"] = util.sha256_of(t_blob)
            (bad_dir / "report.json").write_text(json.dumps(rep_forged), encoding="utf-8")
            ch_bad2 = verify.verify(bad_dir / "report.json", online=False)
            self.assertTrue(ch_bad2.failed, "tampered inputs.jsonl.gz with forged file_fingerprint not caught")

            # `scrapeoff report` rebuilds cleanly and `scrapeoff check` works
            rc2, _, err2 = _quiet_cli(["report", str(d / "c.toml"), str(out)])
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(verify.verify(rep_path, online=False).failed, [])
            rc3, _, err3 = _quiet_cli(["check", str(rep_path), "--min-grade", "F"])
            self.assertEqual(rc3, 0, err3)


class C2StreamingRun(unittest.TestCase):
    """review #3: `scrapeoff run` streams rows directly to rows.jsonl.gz and evaluates via evaluate_stream."""

    def test_cmd_run_streams_rows_and_uses_evaluate_stream(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "in.txt").write_text("\n".join(f"k{i}" for i in range(30)) + "\n", encoding="utf-8")
            (d / "s.py").write_text(
                "import json, sys\n"
                "for l in open(sys.argv[1]):\n"
                "    v = l.strip()\n"
                "    if v: print(json.dumps({'id': v, 'title': f'T {v}'}))\n",
                encoding="utf-8",
            )
            (d / "c.toml").write_text(
                f'config_version = 1\n'
                f'[bench]\nname = "stream-run"\ninputs = "in.txt"\nmode = "detail"\nkey = "id"\n'
                f'repeats = 2\nrepeat_delay_s = 0\n'
                f'[fields]\nid = {{ type = "text", required = true }}\ntitle = {{ type = "text", required = true }}\n'
                f'[[scraper]]\nname = "s1"\ncommand = ["{sys.executable}", "s.py", "{{inputs:file}}"]\ninput_field = "id"\n',
                encoding="utf-8",
            )
            out = d / "out"
            called = {"stream": 0}
            real_eval_stream = measure.evaluate_stream

            def spy_eval_stream(*a, **k):
                called["stream"] += 1
                return real_eval_stream(*a, **k)

            # Fail if cmd_run tries to call rows_bytes (materializing all rows in RAM)
            with mock.patch("scrapeoff.measure.evaluate_stream", side_effect=spy_eval_stream), \
                 mock.patch("scrapeoff.cli.rows_bytes", side_effect=AssertionError("cmd_run should stream, not call rows_bytes")):
                rc, _, err = _quiet_cli(["run", str(d / "c.toml"), "--out", str(out)])
            self.assertEqual(rc, 0, err)
            self.assertEqual(called["stream"], 1, "cmd_run did not use evaluate_stream")
            ch = verify.verify(out / "report.json", online=False)
            self.assertEqual(ch.failed, [], ch.items)

    def test_streaming_run_redacts_secrets_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            secret = "sk_stream_secret_9876543210"
            (d / "in.txt").write_text("a\nb\n", encoding="utf-8")
            (d / "s.py").write_text(
                f"import json, sys\nfor l in open(sys.argv[1]):\n"
                f"    v = l.strip()\n"
                f"    if v: print(json.dumps({{'id': v, 'title': 'leaked {secret}'}}))\n",
                encoding="utf-8",
            )
            (d / "c.toml").write_text(
                f'config_version = 1\n'
                f'[bench]\nname = "sec"\ninputs = "in.txt"\nrepeats = 1\nrepeat_delay_s = 0\n'
                f'[fields]\nid = {{ type = "text", required = true }}\ntitle = {{ type = "text", required = true }}\n'
                f'[[scraper]]\nname = "s1"\ncommand = ["{sys.executable}", "s.py", "{{inputs:file}}"]\ninput_field = "id"\n',
                encoding="utf-8",
            )
            out = d / "out"
            with mock.patch.dict(os.environ, {"MY_SECRET_TOKEN": secret}):
                rc, _, err = _quiet_cli(["run", str(d / "c.toml"), "--out", str(out)])
            self.assertEqual(rc, 3, err)
            self.assertFalse((out / "report.json").exists())
            self.assertTrue((out / "rows.jsonl.gz").exists())
            self.assertTrue((out / "runs.json").exists())
            raw_rows = gzip.decompress((out / "rows.jsonl.gz").read_bytes()).decode("utf-8")
            self.assertNotIn(secret, raw_rows)
            self.assertIn(report.REDACTED, raw_rows)


class C2CommandRunnerEventDriven(unittest.TestCase):
    """CommandRunner must not have a fixed 50 ms poll floor on fast commands."""

    def test_no_50ms_poll_floor_on_fast_commands(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Tiny command that finishes in ~1-3 ms (using /bin/echo or sh)
            cmd = ["/bin/echo", '{"id": "1"}']
            if not Path("/bin/echo").exists():
                self.skipTest("/bin/echo not present")
            runner = CommandRunner(d)
            spec = config.ScraperSpec(name="fast", kind="command", command=cmd)
            # Warm up once
            r0 = runner.run(spec, cmd, timeout_s=5.0, repeat=0)
            self.assertEqual(r0.status, "ok")
            n = 25
            t0 = time.perf_counter()
            for i in range(n):
                r = runner.run(spec, cmd, timeout_s=5.0, repeat=0, input_index=i)
                self.assertEqual(r.status, "ok")
            dt = time.perf_counter() - t0
            ms_per_run = (dt / n) * 1000.0
            # With a 50ms poll floor this would be >= 50 ms/run (> 1.25 s); event-driven should be << 20 ms/run
            self.assertLess(ms_per_run, 20.0, f"CommandRunner took {ms_per_run:.1f} ms/run (polling floor?)")


class C2LinkerTokenIndexProof(unittest.TestCase):
    """review #2: unmatched/containment lookup <= 1 ms/row on 100k inputs, exact parity with naive containment."""

    def test_100k_inputs_under_1ms_per_row(self):
        inputs = [config.Input(str(49300000 + i)) for i in range(100_000)]
        lk = link.Linker(inputs)
        # Trigger lazy index build once, then measure 1,000 misses + 100 wrapped hits
        self.assertEqual(lk.find("https://apps.apple.com/us/app/id99999999"), (None, "none"))
        t0 = time.perf_counter()
        for k in range(1000):
            self.assertEqual(lk.find(f"https://apps.apple.com/us/app/id999{k:05d}"), (None, "none"))
        for k in range(100):
            self.assertEqual(lk.find(f"https://apps.apple.com/us/app/id{49300000 + k * 997}"), (k * 997, "contains"))
        ms_per_row = (time.perf_counter() - t0) * 1000.0 / 1100.0
        self.assertLess(ms_per_row, 1.0, f"Linker took {ms_per_row:.3f} ms/row (target <= 1 ms/row)")


class C2EnginePass2Parity(unittest.TestCase):
    """Engine Pass 2 streaming falseok_data, unboxed codes, and flat match tables match reference measure.py."""

    def test_streaming_falseok_data_matches_falseok_check_rows(self):
        # Test: exact duplicates > 5%, block_text in mapped field, field_emptied (100% empty, n >= 3), clean run
        raw = {
            "config_version": 1,
            "bench": {"name": "fo", "inputs": "in.txt", "mode": "detail", "key": "id", "repeats": 2, "repeat_delay_s": 0},
            "fields": {
                "id": {"type": "text", "required": True},
                "title": {"type": "text", "required": True},
                "note": {"type": "text"},
                "ts": {"type": "date"},
                "parent": {"type": "text"},
            },
            "scraper": [
                {"name": "s1", "command": ["echo", "{inputs:file}"], "input_field": "id"},
                {"name": "s2", "command": ["echo", "{inputs:file}"], "input_field": "id"},
            ],
        }
        inputs = [config.Input(str(i)) for i in range(10)]
        cfg = config.from_raw(raw, Path("/tmp/fo.toml"), inputs=inputs)
        rows = []
        # Run 0 (s1 rep 0): exact duplicates (2/10 = 20% > 5%), empty `note`, one block_text
        for i in range(8):
            rows.append({"run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
                         "row": {"id": str(i), "title": "Access Denied" if i == 3 else f"Item {i}", "note": None,
                                 "ts": 1733760000 + i * 60, "parent": 9000 + i}})
        # Two exact repeats of row 0
        for _ in range(2):
            rows.append({"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
                         "row": {"id": "0", "title": "Item 0", "note": None, "ts": 1733760000, "parent": 9000}})
        # Run 1 (s2 rep 0): clean, with ms timestamp and string parent ID matching s1's int parent ID!
        for i in range(10):
            rows.append({"run": 1, "scraper": "s2", "repeat": 0, "input_index": i,
                         "row": {"id": str(i), "title": f"Item {i}", "note": "ok",
                                 "ts": (1733760000 + i * 60) * 1000, "parent": str(9000 + i)}})
        # Run 2 (s1 rep 1) and Run 3 (s2 rep 1)
        for i in range(10):
            rows.append({"run": 2, "scraper": "s1", "repeat": 1, "input_index": i,
                         "row": {"id": str(i), "title": f"Item {i}", "note": "filled",
                                 "ts": 1733760000 + i * 60 + 120, "parent": 9000 + i}})
            rows.append({"run": 3, "scraper": "s2", "repeat": 1, "input_index": i,
                         "row": {"id": str(i), "title": f"Item {i}", "note": "ok",
                                 "ts": "2024-12-09T16:00:00Z" if i == 0 else (1733760000 + i * 60),
                                 "parent": str(9000 + i)}})
        doc = {
            "runs": [
                {"scraper": "s1", "repeat": 0, "status": "ok", "duration_s": 1.0, "row_count": 10},
                {"scraper": "s2", "repeat": 0, "status": "ok", "duration_s": 1.0, "row_count": 10},
                {"scraper": "s1", "repeat": 1, "status": "ok", "duration_s": 1.0, "row_count": 10},
                {"scraper": "s2", "repeat": 1, "status": "ok", "duration_s": 1.0, "row_count": 10},
            ]
        }
        # Compare reference measure_all + agree vs engine.evaluate_rows
        ref_m = measure.measure_all(cfg, doc["runs"], rows)
        eng_m = measure.evaluate(cfg, doc, rows)
        for sn in ("s1", "s2"):
            self.assertEqual(eng_m["scrapers"][sn]["falseok_data"], ref_m["scrapers"][sn]["falseok_data"])
            self.assertEqual(eng_m["scrapers"][sn]["fields"], ref_m["scrapers"][sn]["fields"])
            self.assertEqual(eng_m["scrapers"][sn]["fields_filled"], ref_m["scrapers"][sn]["fields_filled"])
            self.assertEqual(eng_m["scrapers"][sn]["rows"], ref_m["scrapers"][sn]["rows"])
        # s1 int parent and s2 str parent must compare EQUAL (0 differs across 8 + 10 = 18 matched rows)
        self.assertEqual(eng_m["disagreement"]["fields"]["parent"]["differ"], 0)
        self.assertEqual(eng_m["disagreement"]["fields"]["parent"]["compared"], 18)
        # s1 seconds ts and s2 ms ts (within 15 min) must compare EQUAL
        self.assertEqual(eng_m["disagreement"]["fields"]["ts"]["differ"], 0)


if __name__ == "__main__":
    unittest.main()
