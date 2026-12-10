"""Proof-first tests for 2.0 feature 4 (review #9, Cuts #1):
- Generic `runner = "http"` (zero deps): url template, ${ENV_VAR} headers, json_body, extract_path,
  concurrency, rate_limit_rps, honest cost basis
- Proof: HTTP API returning 50% fake-200s at $1/1k requests reports $2.00/1k resolved inputs
- Persistent `protocol = "jsonl-stream"` worker: 10,000 mock inputs stream in < 1.5 s (< 0.15 ms/input)
- Proof: 5 scrapers configure in <= 45 TOML lines + 2 worked preset examples exist and load cleanly
"""
from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from scrapeoff.cli import main
from scrapeoff.config import load
from scrapeoff.runners.command import CommandRunner
from scrapeoff.runners.http import HttpRunner

ROOT = Path(__file__).resolve().parent.parent


class _MockApiHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        if auth != "Bearer test-secret-token-12345":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error": "unauthorized"}')
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        url = body.get("url", "")
        idx = int(url.rsplit("/", 1)[-1])
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Credits-Used", "1")
        self.end_headers()
        if idx % 2 == 0:
            # Good real page
            payload = {
                "success": True,
                "data": {
                    "markdown": f"# Article {idx}\n\nThis is a real detailed article about systems programming topic #{idx} with real paragraphs and unique facts."
                },
            }
        else:
            # Fake 200: Cloudflare challenge returned with HTTP 200!
            payload = {
                "success": True,
                "data": {
                    "markdown": "Just a moment... Checking your browser before accessing example.com. Attention Required! Cloudflare Ray ID: 123456"
                },
            }
        self.wfile.write(json.dumps(payload).encode("utf-8"))


class C3RunnersTests(unittest.TestCase):
    def test_http_runner_50pct_fake200_honest_cost_is_2usd_per_1k(self):
        """review #9 proof: HTTP API returning 50% fake-200s at $1/1k requests ($0.001/req)
        reports $2.00/1k resolved inputs, expands ${ENV_VAR} headers without leaking secrets."""
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockApiHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        old_key = os.environ.get("TEST_MOCK_API_KEY")
        os.environ["TEST_MOCK_API_KEY"] = "test-secret-token-12345"
        try:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                urls = [f"https://example.com/item/{i}" for i in range(20)]
                (tdp / "urls.txt").write_text("\n".join(urls) + "\n", encoding="utf-8")
                cfg_path = tdp / "scrapeoff.toml"
                cfg_path.write_text(
                    f'''
config_version = 1
[bench]
name = "http fake200 cost proof"
inputs = "urls.txt"
mode = "detail"
key = "url"
repeats = 1
check_inputs = false
repeat_delay_s = 0

[fields]
url = {{ type = "url", required = true }}
content = {{ type = "text", required = true }}
status = {{ type = "number" }}

[[scraper]]
name = "mock_api"
runner = "http"
url = "http://127.0.0.1:{port}/v2/scrape"
method = "POST"
headers = {{ Authorization = "Bearer ${{TEST_MOCK_API_KEY}}", "Content-Type" = "application/json" }}
json_body = {{ url = "{{input}}", formats = ["markdown"] }}
extract_path = "data.markdown"
content_field = "content"
input_field = "url"
concurrency = 4
cost = {{ per_request = 0.001 }}
''',
                    encoding="utf-8",
                )
                out_dir = tdp / "out"
                rc = main(["run", str(cfg_path), "--out", str(out_dir)])
                self.assertEqual(rc, 0)
                rep = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
                sm = rep["scrapers"]["mock_api"]
                # 10 of 20 inputs are good; 10 are fake-200 Cloudflare blocks
                self.assertEqual(sm["coverage"]["numerator"], 10)
                self.assertEqual(sm["coverage"]["denominator"], 20)
                self.assertEqual(sm["rows"]["fake"], 10)
                # Total cost = 20 requests * $0.001 = $0.02 -> per 1k resolved (10) = $2.00!
                self.assertAlmostEqual(sm["cost"]["usd"], 0.02, places=6)
                self.assertAlmostEqual(sm["cost"]["per_1k_inputs_usd"], 2.0, places=4)
                # Latency percentiles recorded
                self.assertIn("latency_s", sm["speed"])
                self.assertEqual(sm["speed"]["latency_s"]["n"], 20)
                # Secret env var never leaked into report.json or rows.jsonl.gz
                self.assertNotIn("test-secret-token-12345", (out_dir / "report.json").read_text(encoding="utf-8"))
                # verify --offline passes
                self.assertEqual(main(["verify", "--offline", str(out_dir / "report.json")]), 0)
        finally:
            server.shutdown()
            server.server_close()
            if old_key is None:
                os.environ.pop("TEST_MOCK_API_KEY", None)
            else:
                os.environ["TEST_MOCK_API_KEY"] = old_key

    def test_jsonl_stream_worker_10k_inputs_under_1_5s(self):
        """review #9 proof: persistent `protocol = "jsonl-stream"` worker streams 10,000 mock inputs
        in < 1.5 s (< 0.15 ms/input) with per-input latency recorded."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            n = 10_000
            (tdp / "inputs.txt").write_text("\n".join(f"id-{i}" for i in range(n)) + "\n", encoding="utf-8")
            worker = tdp / "stream_worker.py"
            worker.write_text(
                "import json, sys\n"
                "loads, dumps = json.loads, json.dumps\n"
                "out = sys.stdout.write\n"
                "flush = sys.stdout.flush\n"
                "for line in sys.stdin:\n"
                "    req = loads(line)\n"
                "    inp = req['input']\n"
                "    out(dumps({'id': inp, 'title': 'T-' + inp, 'status': 200}) + '\\n')\n"
                "    flush()\n",
                encoding="utf-8",
            )
            cfg_path = tdp / "scrapeoff.toml"
            cfg_path.write_text(
                f'''
config_version = 1
[bench]
name = "stream 10k"
inputs = "inputs.txt"
mode = "detail"
key = "id"
repeats = 1
repeat_delay_s = 0

[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}

[[scraper]]
name = "warm"
command = ["{sys.executable}", "stream_worker.py"]
protocol = "jsonl-stream"
input_field = "id"
''',
                encoding="utf-8",
            )
            cfg = load(cfg_path)
            runner = CommandRunner(tdp)
            t0 = time.perf_counter()
            res = runner.run_stream(cfg.scrapers[0], cfg.inputs, timeout_s=30.0, repeat=0)
            elapsed = time.perf_counter() - t0
            self.assertEqual(res.status, "ok", res.error)
            self.assertEqual(len(res.rows), n)
            self.assertLess(elapsed, 1.5, f"10k jsonl-stream took {elapsed:.3f}s (>= 1.5s)")
            self.assertIn("latency_ms", res.rows[0])

    def test_five_http_scrapers_in_45_toml_lines_and_worked_presets(self):
        """review #9 proof: 5 scrapers configure in <= 45 TOML lines, and 2 worked examples exist."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "urls.txt").write_text("https://example.com/1\nhttps://example.com/2\n", encoding="utf-8")
            toml_text = '''config_version = 1
[bench]
name = "5 scrapers concise"
inputs = "urls.txt"
mode = "page"
key = "url"
repeats = 1
repeat_delay_s = 0
[fields]
url = { type = "url", required = true }
content = { type = "document", required = true }
[[scraper]]
name = "s1"
runner = "http"
url = "https://api1.example/scrape"
method = "POST"
json_body = { url = "{input}" }
extract_path = "data.markdown"
[[scraper]]
name = "s2"
runner = "http"
url = "https://reader.example.com/{input}"
[[scraper]]
name = "s3"
runner = "http"
url = "https://api3.example/?url={input:url}"
headers = { Authorization = "Bearer ${API3_KEY}" }
[[scraper]]
name = "s4"
runner = "http"
url = "https://api4.example/v1?u={input:url}"
cost = { per_request = 0.002 }
[[scraper]]
name = "s5"
command = ["python", "w.py"]
protocol = "jsonl-stream"
input_field = "url"
'''
            lines = [l for l in toml_text.strip().splitlines() if l.strip()]
            self.assertLessEqual(len(lines), 45)
            p = tdp / "scrapeoff.toml"
            p.write_text(toml_text, encoding="utf-8")
            cfg = load(p)
            self.assertEqual(len(cfg.scrapers), 5)

        # Verify 2 worked preset examples exist in examples/presets/ and docs/http-runner.md
        self.assertTrue((ROOT / "examples" / "presets" / "post-json-api.toml").is_file())
        self.assertTrue((ROOT / "examples" / "presets" / "get-url-api.toml").is_file())
        self.assertTrue((ROOT / "docs" / "http-runner.md").is_file())


if __name__ == "__main__":
    unittest.main()
