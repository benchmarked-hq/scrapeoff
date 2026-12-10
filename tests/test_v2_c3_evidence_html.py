"""Proof-first tests for 2.0 feature 6 (v2 #6):
- Evidence captured ONLY for failed / fake-flagged / disagreeing inputs (0 evidence for clean agreeing inputs)
- Each evidence record has: category, status, headers, rule + context, body_preview (<= 64 KB), body_sha256
- report.html inspector: filter controls (all/failed/fake/disagree), word-level diff, click-to-inspect details,
  ZERO <script>, ZERO external references, WCAG contrast preserved
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from scrapeoff.config import BenchSpec, Config, FieldSpec, Input, ScraperSpec
from scrapeoff.evidence import MAX_BODY_BYTES, build_evidence, word_diff_html, word_diff_tokens
from scrapeoff.html import render_html
from scrapeoff.measure import evaluate
from scrapeoff.report import build_from_eval, rows_bytes, write_all
from scrapeoff.util import sha256_of


class C3EvidenceAndInspectorTests(unittest.TestCase):
    def test_word_diff_highlights_changed_words_and_escapes_html(self):
        toks = word_diff_tokens("The quick brown fox", "The fast brown <script>dog</script>")
        ops = [(t["op"], t["text"]) for t in toks]
        self.assertIn(("del", "quick"), ops)
        self.assertIn(("ins", "fast"), ops)
        html_diff = word_diff_html("The quick brown fox", "The fast brown <script>dog</script>")
        self.assertIn("<del", html_diff)
        self.assertIn("<ins", html_diff)
        self.assertNotIn("<script>", html_diff)
        self.assertIn("&lt;script&gt;", html_diff)

    def test_clean_agreeing_inputs_produce_zero_evidence(self):
        cfg = Config(
            path=Path("scrapeoff.toml"),
            bench=BenchSpec(name="clean", inputs="in.txt", mode="detail", key="id", repeats=1, repeat_delay_s=0),
            fields={"id": FieldSpec("id", "text", required=True), "title": FieldSpec("title", "text", required=True)},
            scrapers=[
                ScraperSpec("s1", "command", command=["echo", "{input}"], per_input=True),
                ScraperSpec("s2", "command", command=["echo", "{input}"], per_input=True),
            ],
            inputs=[Input("a"), Input("b")],
            raw={"config_version": 1, "bench": {"name": "clean", "inputs": "in.txt"},
                 "fields": {"id": {"type": "text", "required": True}, "title": {"type": "text", "required": True}},
                 "scraper": [{"name": "s1", "command": ["echo", "{input}"]}, {"name": "s2", "command": ["echo", "{input}"]}]},
        )
        runs = [
            {"scraper": "s1", "repeat": 0, "input_index": 0, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s1", "repeat": 0, "input_index": 1, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s2", "repeat": 0, "input_index": 0, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s2", "repeat": 0, "input_index": 1, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
        ]
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0, "link": "exact", "row": {"id": "a", "title": "Alpha"}},
            {"run": 1, "scraper": "s1", "repeat": 0, "input_index": 1, "link": "exact", "row": {"id": "b", "title": "Beta"}},
            {"run": 2, "scraper": "s2", "repeat": 0, "input_index": 0, "link": "exact", "row": {"id": "a", "title": "Alpha"}},
            {"run": 3, "scraper": "s2", "repeat": 0, "input_index": 1, "link": "exact", "row": {"id": "b", "title": "Beta"}},
        ]
        m = evaluate(cfg, {"runs": runs, "interrupted": False}, rows)
        ev_items = build_evidence(cfg, m, rows)
        self.assertEqual(ev_items, [])

    def test_evidence_captures_failed_fake_disagree_with_64kb_cap_sha256_and_html_inspector(self):
        big_body = "Just a moment... Checking your browser before accessing example.com. Cloudflare Ray ID: xyz " + ("X" * 100_000)
        expected_sha = "sha256:" + hashlib.sha256(big_body.encode("utf-8")).hexdigest()

        cfg = Config(
            path=Path("scrapeoff.toml"),
            bench=BenchSpec(name="ev test", inputs="in.txt", mode="detail", key="id", repeats=1, repeat_delay_s=0),
            fields={"id": FieldSpec("id", "text", required=True), "title": FieldSpec("title", "text", required=True)},
            scrapers=[
                ScraperSpec("s1", "command", command=["echo", "{input}"], per_input=True),
                ScraperSpec("s2", "command", command=["echo", "{input}"], per_input=True),
            ],
            inputs=[Input("clean1"), Input("fake1"), Input("fail1"), Input("diff1")],
            raw={"config_version": 1, "bench": {"name": "ev test", "inputs": "in.txt"},
                 "fields": {"id": {"type": "text", "required": True}, "title": {"type": "text", "required": True}},
                 "scraper": [{"name": "s1", "command": ["echo", "{input}"]}, {"name": "s2", "command": ["echo", "{input}"]}]},
        )
        runs = [
            {"scraper": "s1", "repeat": 0, "input_index": 0, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s1", "repeat": 0, "input_index": 1, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s1", "repeat": 0, "input_index": 2, "status": "failed", "error": "HTTP 503 Service Unavailable", "duration_s": 0.2, "row_count": 0, "cost": {"basis": None}},
            {"scraper": "s1", "repeat": 0, "input_index": 3, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s2", "repeat": 0, "input_index": 0, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s2", "repeat": 0, "input_index": 1, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s2", "repeat": 0, "input_index": 2, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
            {"scraper": "s2", "repeat": 0, "input_index": 3, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}},
        ]
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0, "link": "exact", "row": {"id": "clean1", "title": "Same Title", "status": 200}},
            {"run": 1, "scraper": "s1", "repeat": 0, "input_index": 1, "link": "exact", "row": {"id": "fake1", "title": big_body, "status": 403, "headers": {"server": "cloudflare", "authorization": "Bearer secret"}}},
            {"run": 3, "scraper": "s1", "repeat": 0, "input_index": 3, "link": "exact", "row": {"id": "diff1", "title": "Widget Pro Red Edition", "status": 200}},
            {"run": 4, "scraper": "s2", "repeat": 0, "input_index": 0, "link": "exact", "row": {"id": "clean1", "title": "Same Title", "status": 200}},
            {"run": 5, "scraper": "s2", "repeat": 0, "input_index": 1, "link": "exact", "row": {"id": "fake1", "title": "Real Article One", "status": 200}},
            {"run": 6, "scraper": "s2", "repeat": 0, "input_index": 2, "link": "exact", "row": {"id": "fail1", "title": "Real Article Two", "status": 200}},
            {"run": 7, "scraper": "s2", "repeat": 0, "input_index": 3, "link": "exact", "row": {"id": "diff1", "title": "Widget Pro Blue Edition", "status": 200}},
        ]
        doc = {"runs": runs, "interrupted": False}
        m = evaluate(cfg, doc, rows)
        ev_items = build_evidence(cfg, m, rows)

        cats = {e["category"] for e in ev_items}
        self.assertEqual(cats, {"failed", "fake", "disagree"})
        # Clean agreeing input "clean1" is NOT in evidence!
        self.assertFalse(any(e.get("input") == "clean1" for e in ev_items))

        # Check fake item details: status, headers (redacted!), rule+context, body <= 64 KB, sha256 of FULL body
        fake_ev = next(e for e in ev_items if e["category"] == "fake")
        self.assertEqual(fake_ev["status"], 403)
        self.assertEqual(fake_ev["headers"]["server"], "cloudflare")
        self.assertNotIn("Bearer secret", json.dumps(fake_ev))
        self.assertIn("block_text", fake_ev["rule"])
        self.assertTrue(fake_ev["context"])
        self.assertLessEqual(len(fake_ev["body_preview"].encode("utf-8")), MAX_BODY_BYTES)
        self.assertEqual(fake_ev["body_sha256"], expected_sha)

        # Check disagree item has word diff
        diff_ev = next(e for e in ev_items if e["category"] == "disagree")
        self.assertTrue(diff_ev.get("diff"))

        # Write report + evidence.jsonl.gz + report.html and inspect HTML
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            rb = rows_bytes(rows)
            rep = build_from_eval(cfg, doc, sha256_of(rb), len(rows), {i: f"sha256:{i}" for i in range(8)}, m, evidence_items=ev_items)
            write_all(rep, out_dir, rows_blob=rb)
            self.assertTrue((out_dir / "evidence.jsonl.gz").is_file())
            ev_disk = [json.loads(l) for l in gzip.decompress((out_dir / "evidence.jsonl.gz").read_bytes()).decode("utf-8").splitlines() if l]
            self.assertEqual(len(ev_disk), len(ev_items))

            html_text = (out_dir / "report.html").read_text(encoding="utf-8")
            # Inspector UI: filter tabs, word diff, clickable details, ZERO <script>, ZERO external refs
            self.assertIn("Inspector", html_text)
            self.assertIn('id="evf-all"', html_text)
            self.assertIn('id="evf-fake"', html_text)
            self.assertIn('id="evf-failed"', html_text)
            self.assertIn('id="evf-disagree"', html_text)
            self.assertIn("<del", html_text)
            self.assertIn("<ins", html_text)
            self.assertIn("sha256:", html_text)
            self.assertNotIn("<script", html_text.lower())
            self.assertIsNone(re.search(r"(src|href)\s*=|url\(|@import|<script|<link", html_text, re.I))


if __name__ == "__main__":
    unittest.main()
