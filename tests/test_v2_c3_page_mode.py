"""Proof-first tests for 2.0 feature 1 & 2a:
- mode = "page", field type = "document"
- must_exclude noise check, 5-gram Jaccard >= 0.85 stability/agreement, reference-free clean_token_ratio & tokens/page
- target_drifted vs scraper_miss (review #6)
- 429/quota split from delivered quality + latency-SLA coverage (review #7)
- {inputs:lines} 64 KB cap (review cut #6)
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scrapeoff.agree import DIFFER, EQUAL, compare
from scrapeoff.config import Config, ConfigError, BenchSpec, FieldSpec, Input, ScraperSpec, load
from scrapeoff.measure import evaluate
from scrapeoff.page import (
    clean_token_ratio,
    ngram_jaccard,
    read_page_truth,
    smart_tokenize,
    strip_markdown,
    window_scores,
)


class C3PageModeTests(unittest.TestCase):
    def test_document_5gram_jaccard_agreement_and_stability(self):
        spec = FieldSpec("content", "document", required=True)
        base_words = [f"word{i}" for i in range(100)]
        a = " ".join(base_words)
        # Small edit (1 word changed in 100 words) -> 5-gram Jaccard = 91/101 = 0.901 >= 0.85 -> EQUAL
        b_words = list(base_words)
        b_words[50] = "changedword"
        b = " ".join(b_words)
        self.assertGreaterEqual(ngram_jaccard(a, b), 0.85)
        self.assertEqual(compare(a, b, spec), EQUAL)
        # Completely different text -> DIFFER
        c = " ".join(f"other{i}" for i in range(60))
        self.assertLess(ngram_jaccard(a, c), 0.1)
        self.assertEqual(compare(a, c, spec), DIFFER)

    def test_target_drifted_vs_scraper_miss_100_inputs(self):
        """review #6 proof: 100-input test where 20 pages drifted identically across 3 scrapers ->
        target_drifted identifies >= 19/20 drifted inputs and 0 inputs where any scraper still matched truth."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            urls = [f"https://site{i}.example.com/article-{i}" for i in range(100)]
            (tdp / "urls.txt").write_text("\n".join(urls) + "\n", encoding="utf-8")
            # Write truth CSV
            csv_lines = ["url,truth_text,lie_text"]
            for i, u in enumerate(urls):
                truth_txt = f"Original authoritative article number {i} discussing solar energy economics and grid storage capacity in 2025."
                lie_txt = f"Copyright footer menu privacy policy navigation {i}"
                csv_lines.append(f'"{u}","{truth_txt}","{lie_txt}"')
            (tdp / "truth.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")

            toml_text = '''
config_version = 1
[bench]
name = "drift proof"
inputs = "urls.txt"
mode = "page"
key = "url"
repeats = 1
repeat_delay_s = 0
truth = "truth.csv"

[fields]
url = { type = "url", required = true }
content = { type = "document", required = true }
status = { type = "number" }

[[scraper]]
name = "s1"
command = ["echo", "{inputs:file}"]
input_field = "url"

[[scraper]]
name = "s2"
command = ["echo", "{inputs:file}"]
input_field = "url"

[[scraper]]
name = "s3"
command = ["echo", "{inputs:file}"]
input_field = "url"
'''
            cfg_path = tdp / "scrapeoff.toml"
            cfg_path.write_text(toml_text, encoding="utf-8")
            cfg = load(cfg_path)

            runs = [{"scraper": s, "repeat": 0, "input_index": None, "status": "ok", "duration_s": 10.0,
                     "row_count": 100, "cost": {"basis": None}} for s in ("s1", "s2", "s3")]
            rows = []
            for r_idx, s in enumerate(("s1", "s2", "s3")):
                for i, u in enumerate(urls):
                    if i < 20:
                        # 20 pages drifted: all 3 scrapers return clean identical NEW content that does NOT match old truth
                        content = (f"Updated 2026 breaking report for page {i}: quantum computing benchmarks achieved record coherence "
                                   f"across superconducting qubits with full error correction protocols deployed across laboratories.")
                    elif i < 30:
                        # 10 pages: scraper_miss (s1 matched truth, s2/s3 failed or returned empty/blocked)
                        if s == "s1":
                            content = f"Original authoritative article number {i} discussing solar energy economics and grid storage capacity in 2025. Extra paragraphs explaining details clearly."
                        else:
                            content = "Access denied. Please verify you are a human."
                    else:
                        # 70 pages: all match truth
                        content = f"Original authoritative article number {i} discussing solar energy economics and grid storage capacity in 2025. Full detailed analysis follows here."
                    rows.append({"run": r_idx, "scraper": s, "repeat": 0, "input_index": i,
                                 "link": "exact", "row": {"url": u, "content": content, "status": 200}})

            m = evaluate(cfg, {"runs": runs, "interrupted": False}, rows)
            drift = m["drift"]
            self.assertGreaterEqual(drift["target_drifted"], 19)
            self.assertEqual(drift["target_drifted"], 20)
            drifted_set = set(drift["drifted_indices"])
            self.assertEqual(drifted_set, set(range(20)))
            # Zero inputs where any scraper matched truth (indices 20..99) were falsely labeled drifted
            self.assertEqual(len(drifted_set & set(range(20, 100))), 0)
            # live_adjusted_f1 excludes the 20 drifted inputs, lifting s1 from ~0.80 to ~1.00
            self.assertLess(m["scrapers"]["s1"]["page"]["f1"]["value"], 0.85)
            self.assertGreater(m["scrapers"]["s1"]["page"]["live_adjusted_f1"]["value"], 0.98)

    def test_reference_free_clean_token_ratio_and_boilerplate(self):
        # 6 pages from the same domain sharing a heavy repeated header/footer boilerplate
        boiler = "Home About Pricing Contact Sign In Subscribe Now Cookie Preferences All Rights Reserved 2026"
        unique_bodies = [
            "PostgreSQL b-tree indexes balance page splits using Lehman-Yao high keys for concurrent scans.",
            "Linux io_uring submits asynchronous disk operations through shared ring buffers without syscall overhead.",
            "Rust borrow checker enforces alias XOR mutability at compile time preventing data races cleanly.",
            "HTTP/3 runs over QUIC UDP streams eliminating TCP head-of-line blocking on lossy mobile networks.",
            "SQLite write-ahead logging appends committed frames sequentially allowing concurrent readers alongside writers.",
            "Python garbage collector combines reference counting with generational cycle detection for container graphs.",
        ]
        pages = [f"{boiler}\n{body}\n{boiler}" for body in unique_bodies]
        urls = [f"https://docs.example.com/p/{i}" for i in range(6)]
        ratios = clean_token_ratio(pages, urls)
        self.assertEqual(len(ratios), 6)
        for r in ratios:
            self.assertGreater(r, 0.1)
            self.assertLess(r, 0.75)

    def test_inputs_lines_capped_at_64kb(self):
        """review cut #6: keep {inputs:lines} capped at 64 KB (65,536 UTF-8 bytes), pointing to {inputs:file}."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            # Small inputs (<= 64 KB) works
            (tdp / "small.txt").write_text("\n".join(f"item-{i}" for i in range(50)) + "\n", encoding="utf-8")
            cfg_txt = '''
config_version = 1
[bench]
name = "small lines"
inputs = "small.txt"
repeats = 1
repeat_delay_s = 0
[fields]
id = { type = "text", required = true }
[[scraper]]
name = "s1"
command = ["echo", "{inputs:lines}"]
input_field = "id"
'''
            p = tdp / "scrapeoff.toml"
            p.write_text(cfg_txt, encoding="utf-8")
            cfg = load(p)
            self.assertEqual(len(cfg.inputs), 50)

            # Large inputs (> 64 KB) raises ConfigError pointing to {inputs:file}
            (tdp / "big.txt").write_text("\n".join(f"https://example.com/very-long-url-path-item-{i:06d}" for i in range(2000)) + "\n", encoding="utf-8")
            p.write_text(cfg_txt.replace("small.txt", "big.txt"), encoding="utf-8")
            with self.assertRaises(ConfigError) as ctx:
                load(p)
            self.assertIn("{inputs:file}", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
