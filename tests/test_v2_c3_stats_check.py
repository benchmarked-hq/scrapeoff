"""Proof-first tests for 2.0 feature 5 & 7:
- Honest statistics: p50/p90/p95/p99 latency, Wilson 95% CI, paired A/B significance test
- Hardened check --baseline + --significant + --max-p95-s + --max-cost-per-1k + ci-attested label
"""
from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path

from scrapeoff.check import check
from scrapeoff.cli import main
from scrapeoff.config import Config, BenchSpec, FieldSpec, Input, ScraperSpec
from scrapeoff.report import build_from_eval, write_all
from scrapeoff.stats import latency_percentiles, paired_ab_test, wilson_ci


def _make_rep(score=92.0, letter="A", cov_num=90, cov_den=100, p95_s=2.0, cost_1k=1.5, per_input_ok=None):
    cov_val = cov_num / cov_den if cov_den else None
    sc = {
        "scraper": "s1",
        "kind": "command",
        "label": "self-reported",
        "coverage": {"value": cov_val, "numerator": cov_num, "denominator": cov_den, "n": cov_den},
        "good_rows": {"value": 1.0, "numerator": cov_num, "denominator": cov_num, "n": cov_num},
        "fields_filled": {"value": 1.0, "numerator": cov_num, "denominator": cov_num, "n": cov_num},
        "stability": {"value": 1.0},
        "grade": {"letter": letter, "score": score, "reason": "ok" if letter else "ungraded: 1 repeat"},
        "cost": {"basis": "declared", "usd": cost_1k * cov_den / 1000.0, "per_1k_inputs_usd": cost_1k},
        "speed": {"duration_s": 10.0, "inputs_per_min": 60.0, "latency_s": {"p50": 1.0, "p90": 1.5, "p95": p95_s, "p99": p95_s * 1.2}},
    }
    if per_input_ok is not None:
        sc["inputs"] = [
            {"index": i, "state": "resolved" if ok else "missed", "resolved": 1 if ok else 0, "good_rows": 1 if ok else 0, "rows": 1 if ok else 0, "errors": []}
            for i, ok in enumerate(per_input_ok)
        ]
    return {
        "schema": 2,
        "complete": True,
        "bench": {"name": "t", "mode": "detail", "repeats": 2},
        "inputs": {"count": cov_den},
        "scrapers": {"s1": sc},
    }


class C3StatsTests(unittest.TestCase):
    def test_percentiles_p50_p90_p95_p99(self):
        vals = [float(i) for i in range(1, 101)]
        p = latency_percentiles(vals)
        self.assertIsNotNone(p)
        self.assertEqual(set(p.keys()), {"p50", "p90", "p95", "p99", "n"})
        self.assertEqual(p["n"], 100)
        self.assertAlmostEqual(p["p50"], 50.5, delta=1.0)
        self.assertAlmostEqual(p["p90"], 90.1, delta=1.0)
        self.assertAlmostEqual(p["p95"], 95.05, delta=1.0)
        self.assertAlmostEqual(p["p99"], 99.01, delta=1.0)
        self.assertIsNone(latency_percentiles([]))

    def test_wilson_ci_95(self):
        ci = wilson_ci(90, 100)
        self.assertEqual(ci["n"], 100)
        self.assertAlmostEqual(ci["center"], 0.9, places=4)
        self.assertGreater(ci["low"], 0.82)
        self.assertLess(ci["low"], 0.85)
        self.assertGreater(ci["high"], 0.94)
        self.assertLess(ci["high"], 0.96)
        # Edge cases: 0/10, 10/10, 0/0
        ci0 = wilson_ci(0, 10)
        self.assertEqual(ci0["low"], 0.0)
        self.assertGreater(ci0["high"], 0.2)
        ci1 = wilson_ci(10, 10)
        self.assertEqual(ci1["high"], 1.0)
        self.assertLess(ci1["low"], 0.8)
        self.assertIsNone(wilson_ci(0, 0)["low"])

    def test_paired_ab_noise_vs_real_gap(self):
        # n=20: 18/20 vs 17/20 is noise (p > 0.05)
        a = [True] * 18 + [False] * 2
        b = [True] * 17 + [False] * 3
        res_noise = paired_ab_test(a, b)
        self.assertFalse(res_noise["significant"])
        self.assertGreater(res_noise["p_value"], 0.05)
        self.assertIn("noise", res_noise["verdict"].lower())

        # n=50: 48/50 vs 30/50 is clearly significant (p < 0.001)
        a2 = [True] * 48 + [False] * 2
        b2 = [True] * 30 + [False] * 20
        res_sig = paired_ab_test(a2, b2)
        self.assertTrue(res_sig["significant"])
        self.assertLess(res_sig["p_value"], 0.001)

    def test_monte_carlo_significant_false_positive_rate_below_5pct(self):
        """v2 #5 proof: 1,000 simulated runs of two equal 90% scrapers at n=25 -> false CI failures < 5%."""
        rng = random.Random(20261210)
        trials = 1000
        n = 25
        false_fails = 0
        for _ in range(trials):
            base_ok = [rng.random() < 0.90 for _ in range(n)]
            now_ok = [rng.random() < 0.90 for _ in range(n)]
            bn, nn = sum(base_ok), sum(now_ok)
            base_rep = _make_rep(score=bn * 4.0, letter="A" if bn * 4 >= 90 else "B",
                                 cov_num=bn, cov_den=n, per_input_ok=base_ok)
            now_rep = _make_rep(score=nn * 4.0, letter="A" if nn * 4 >= 90 else "B",
                                cov_num=nn, cov_den=n, per_input_ok=now_ok)
            probs = check(now_rep, None, base_rep, max_drop=5.0, significant=True)
            if probs:
                false_fails += 1
        rate = false_fails / trials
        self.assertLess(rate, 0.05, f"False CI failure rate {rate:.3%} >= 5% ({false_fails}/{trials})")


class C3CheckHardenedAndCiAttestedTests(unittest.TestCase):
    def test_check_max_p95_and_max_cost_gates(self):
        rep = _make_rep(p95_s=12.5, cost_1k=4.2)
        self.assertEqual(check(rep, max_p95_s=15.0, max_cost_per_1k=5.0), [])
        p_lat = check(rep, max_p95_s=10.0)
        self.assertTrue(any("p95" in x.lower() for x in p_lat), p_lat)
        p_cost = check(rep, max_cost_per_1k=3.0)
        self.assertTrue(any("cost" in x.lower() for x in p_cost), p_cost)

    def test_check_cli_flags(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "report.json"
            b = Path(td) / "base.json"
            p.write_text(json.dumps(_make_rep(score=88.0, letter="B", cov_num=22, cov_den=25, p95_s=8.0, cost_1k=2.5,
                                              per_input_ok=[True] * 22 + [False] * 3)), encoding="utf-8")
            b.write_text(json.dumps(_make_rep(score=92.0, letter="A", cov_num=23, cov_den=25, p95_s=5.0, cost_1k=2.0,
                                              per_input_ok=[True] * 23 + [False] * 2)), encoding="utf-8")
            # Noise drop (23/25 -> 22/25) passes with --significant
            self.assertEqual(main(["check", str(p), "--baseline", str(b), "--significant"]), 0)
            # Latency gate fails
            self.assertEqual(main(["check", str(p), "--max-p95-s", "5.0"]), 1)
            # Cost gate fails
            self.assertEqual(main(["check", str(p), "--max-cost-per-1k", "1.0"]), 1)

    def test_ci_attested_label_in_public_github_actions(self):
        cfg = Config(
            path=Path("scrapeoff.toml"),
            bench=BenchSpec(name="ci", inputs="in.txt", repeats=1, repeat_delay_s=0),
            fields={"title": FieldSpec("title", "text", required=True)},
            scrapers=[ScraperSpec(name="s1", kind="command", command=["echo", "{input}"], per_input=True)],
            inputs=[Input("a")],
            raw={"config_version": 1, "bench": {"name": "ci", "inputs": "in.txt"}, "fields": {"title": {"type": "text"}}, "scraper": [{"name": "s1", "command": ["echo", "{input}"]}]},
        )
        m = {
            "complete": True,
            "runs_planned": 1,
            "falseok": {"version": "0.7.0", "rules_fingerprint": "sha256:x"},
            "disagreement": {"mode": None, "reason": "one scraper"},
            "scrapers": {
                "s1": {
                    "scraper": "s1", "kind": "command",
                    "coverage": {"value": 1.0, "numerator": 1, "denominator": 1, "n": 1},
                    "good_rows": {"value": 1.0, "numerator": 1, "denominator": 1, "n": 1},
                    "fields_filled": {"value": 1.0, "numerator": 1, "denominator": 1, "n": 1},
                    "stability": {"value": 1.0},
                    "grade": {"letter": None, "score": 100.0, "reason": "ungraded"},
                    "cost": {"basis": None},
                    "speed": {"duration_s": 0.1, "inputs_per_min": 600.0},
                    "inputs": [{"index": 0, "state": "resolved", "resolved": 1, "good_rows": 1, "rows": 1, "errors": [], "duration_s": 0.1}],
                }
            },
        }
        doc = {"runs": [{"scraper": "s1", "repeat": 0, "input_index": 0, "status": "ok", "duration_s": 0.1, "row_count": 1, "cost": {"basis": None}}]}
        ci_env = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_REPOSITORY": "benchmarked/scrapeoff",
            "GITHUB_RUN_ID": "987654321",
            "GITHUB_SHA": "abcdef1234567890",
        }
        rep = build_from_eval(cfg, doc, "sha256:rows123", 1, {0: "sha256:r0"}, m, env=ci_env)
        self.assertEqual(rep["scrapers"]["s1"]["label"], "ci-attested")
        self.assertEqual(rep["ci_attestation"]["repository"], "benchmarked/scrapeoff")
        self.assertEqual(rep["ci_attestation"]["run_id"], "987654321")
        self.assertEqual(rep["ci_attestation"]["rows_fingerprint"], "sha256:rows123")


if __name__ == "__main__":
    unittest.main()
