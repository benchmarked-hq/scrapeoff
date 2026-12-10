"""Release fixes (10 Dec 2026): latency per run, --max-cost holds for runner = "http", small report.json in page mode,
optimize shows F1 as n/a without a truth file."""
from __future__ import annotations

import contextlib
import gzip
import http.server
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from scrapeoff import config, measure
from scrapeoff.cli import main

PY = sys.executable


def quiet(argv):
    err, out = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class LatencyPerRun(unittest.TestCase):
    def test_latency_is_per_run_not_summed_over_repeats(self):
        raw = {
            "config_version": 1,
            "bench": {"name": "lat", "inputs": "in.txt", "mode": "detail", "key": "id", "repeats": 2, "repeat_delay_s": 0},
            "fields": {"id": {"type": "text", "required": True}},
            "scraper": [{"name": "s1", "command": ["echo", "{input}"], "input_field": "id"}],
        }
        inputs = [config.Input(str(i)) for i in range(20)]
        cfg = config.from_raw(raw, Path("/tmp/lat.toml"), inputs=inputs)
        runs, rows = [], []
        for rep in range(2):
            for i in range(20):
                runs.append({"scraper": "s1", "repeat": rep, "input_index": i, "status": "ok", "duration_s": 1.0,
                             "row_count": 1, "cost": {"basis": None}})
                rows.append({"run": len(runs) - 1, "scraper": "s1", "repeat": rep, "input_index": i,
                             "row": {"id": str(i)}})
        doc = {"runs": runs, "interrupted": False}
        ref = measure.measure_all(cfg, runs, rows)["scrapers"]["s1"]["speed"]["latency_s"]
        eng = measure.evaluate(cfg, doc, rows)["scrapers"]["s1"]
        for lat in (ref, eng["speed"]["latency_s"]):
            self.assertEqual(lat["p50"], 1.0)
            self.assertEqual(lat["p95"], 1.0)
            self.assertEqual(lat["n"], 40)
        self.assertEqual(ref, eng["speed"]["latency_s"])


class _CountHandler(http.server.BaseHTTPRequestHandler):
    hits = 0
    lock = threading.Lock()

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        with _CountHandler.lock:
            _CountHandler.hits += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"id": self.path.rsplit("/", 1)[-1], "title": "x"}).encode())


class HttpBudget(unittest.TestCase):
    def _run(self, concurrency, repeats=1):
        _CountHandler.hits = 0
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CountHandler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)
                (d / "in.txt").write_text("\n".join(str(i) for i in range(20)) + "\n")
                (d / "c.toml").write_text(f'''
config_version = 1
[bench]
name = "cap"
inputs = "in.txt"
mode = "detail"
key = "id"
repeats = {repeats}
repeat_delay_s = 0
[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text" }}
[[scraper]]
name = "api"
runner = "http"
url = "http://127.0.0.1:{port}/item/{{input}}"
input_field = "id"
concurrency = {concurrency}
cost = {{ per_request = 0.01 }}
''')
                code, _, err = quiet(["run", str(d / "c.toml"), "--out", str(d / "out"), "--max-cost", "0.05"])
                rep = json.loads((d / "out" / "report.json").read_text())
                vcode, _, _ = quiet(["verify", "--offline", str(d / "out" / "report.json")])
        finally:
            server.shutdown()
            server.server_close()
        return code, rep, vcode, _CountHandler.hits

    def test_max_cost_stops_http_runner(self):
        for conc in (1, 4):
            code, rep, vcode, hits = self._run(conc)
            self.assertLessEqual(hits, 5, f"concurrency {conc}")
            self.assertLessEqual(rep["money"]["spent_usd"], 0.05 + 1e-9)
            self.assertFalse(rep["complete"])
            self.assertIn("budget_stopped", [r["status"] for r in rep["runs"]])
            self.assertEqual(code, 0)       # like Apify budget stops: the run is finished, just partial
            self.assertEqual(vcode, 0)

    def test_max_cost_holds_across_repeats(self):
        # found 10 Dec 2026: each repeat got a fresh cap (HTTP money was subtracted twice), 10 requests on a 5-request cap
        for conc in (1, 4):
            code, rep, vcode, hits = self._run(conc, repeats=3)
            self.assertLessEqual(hits, 5, f"concurrency {conc}")
            self.assertLessEqual(rep["money"]["spent_usd"], 0.05 + 1e-9)
            self.assertEqual(vcode, 0)


class PageSidecar(unittest.TestCase):
    def _build(self, td: Path, n=150):
        (td / "in.txt").write_text("\n".join(f"https://ex.com/p{i}" for i in range(n)) + "\n")
        (td / "s.py").write_text(
            "import json, sys\n"
            "rows = [{'url': u, 'content': 'A real article body about topic %s with plenty of useful words to count here and there.' % u[-3:], 'status': 200}"
            " for u in open(sys.argv[1]).read().split()]\n"
            "print(json.dumps(rows))\n")
        (td / "c.toml").write_text(f'''
config_version = 1
[bench]
name = "pages"
inputs = "in.txt"
mode = "page"
key = "url"
repeats = 1
repeat_delay_s = 0
[fields]
url = {{ type = "url", required = true }}
content = {{ type = "document", required = true }}
status = {{ type = "number" }}
[[scraper]]
name = "s1"
command = ["{PY}", "s.py", "{{inputs:file}}"]
input_field = "url"
''')
        return quiet(["run", str(td / "c.toml"), "--out", str(td / "out")])

    def test_page_per_input_out_of_report_json_and_still_verified(self):
        with tempfile.TemporaryDirectory() as t:
            td = Path(t)
            code, _, err = self._build(td)
            self.assertEqual(code, 0, err)
            rp = td / "out" / "report.json"
            rep = json.loads(rp.read_text())
            self.assertNotIn("per_input", rep["scrapers"]["s1"]["page"])
            self.assertLess(rp.stat().st_size, 200 * 1024)
            lines = gzip.decompress((td / "out" / "inputs.jsonl.gz").read_bytes()).decode().splitlines()
            self.assertIn("s1", json.loads(lines[0])["page"])
            self.assertEqual(quiet(["verify", "--offline", str(rp)])[0], 0)
            # tamper with one page value in the sidecar and keep its fingerprint consistent
            obj = json.loads(lines[5])
            obj["page"]["s1"]["words"] = 99999
            lines[5] = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            blob = gzip.compress(("\n".join(lines) + "\n").encode())
            (td / "out" / "inputs.jsonl.gz").write_bytes(blob)
            import hashlib
            rep["inputs"]["file_fingerprint"] = "sha256:" + hashlib.sha256(blob).hexdigest()
            rp.write_text(json.dumps(rep, indent=2))
            code, out, err = quiet(["verify", "--offline", str(rp)])
            self.assertNotEqual(code, 0, out + err)
            self.assertIn("page.per_input", out + err)


class OptimizeNoTruth(unittest.TestCase):
    def test_f1_is_none_without_truth(self):
        from scrapeoff.optimize import optimize_from_eval
        good = {"input_index": 0, "url": "https://a.com/1", "status": 200, "verdict": "ok", "action": "keep",
                "words": 100, "f1": 0.0, "throttled_429": False, "has_truth": False}
        sm = {"kind": "command", "page": {"f1": None, "per_input": [dict(good), dict(good, input_index=1, url="https://a.com/2")]},
              "cost": {"per_1k_inputs_usd": 1.0, "usd": 0.0}}
        res = optimize_from_eval(None, {"scrapers": {"a": sm, "b": json.loads(json.dumps(sm))}})
        self.assertTrue(res["candidates"])
        for c in res["candidates"] + res["pareto_frontier"]:
            self.assertIsNone(c["f1"])
        self.assertIsNone(res["recommended_policy"]["predicted"]["f1"])


if __name__ == "__main__":
    unittest.main()
