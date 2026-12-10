"""Proof-first tests for scrapeoff 3.1.0 fit grades (strict, realtime, bulk):
- Exact formulas within 0.1 on synthetic inputs
- Every profile cap (strict fake/critical, realtime p95/timeout/unmeasured, bulk cost + canonical inheritance)
- Peer throughput ratio in bulk when speed_class == "none"
- Unknown cost -> M_cost = 1.0 with a note
- Provisional / ungraded handling
- Canonical grade invariance with and without field weight / critical
- Formula 2 stays unchanged byte-for-byte (no fit key)
"""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from scrapeoff import config, measure
from scrapeoff.grade import attach_peer_speed, grade
from tests.test_v3_grade import FALSEOK, _fields_6, _mk_m, _mk_stab


class StrictFitTests(unittest.TestCase):
    def test_spotless_and_worked_hn_cases(self):
        # Spotless
        g = grade(_mk_m(), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertIn("fit", g)
        self.assertAlmostEqual(g["fit"]["strict"]["score"], 100.0, delta=0.1)
        self.assertEqual(g["fit"]["strict"]["letter"], "A")
        self.assertEqual(g["fit"]["strict"]["caps"], [])

        # HN Official raw: cov=0.9679, req_fail=6420/200000=0.0321 -> 100 * 0.9679^3 * 0.9679^1.5 = 86.35 (B)
        m_off = _mk_m(cov=0.9679, rows_ret=200000, req_fail=6420, req_min_linked=0.9679,
                      good_rows_val=0.9679, ipm=26434.0, inputs_n=100000)
        g_off = grade(m_off, _mk_stab(), inputs=100000, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_off["fit"]["strict"]["score"], 86.35, delta=0.1)
        self.assertEqual(g_off["fit"]["strict"]["letter"], "B")

        # HN Algolia raw: cov=0.8889 -> 100 * 0.8889^3 = 70.24 (C)
        m_alg = _mk_m(cov=0.8889, rows_ret=177780, ipm=1000.0, inputs_n=100000)
        g_alg = grade(m_alg, _mk_stab(), inputs=100000, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_alg["fit"]["strict"]["score"], 70.24, delta=0.1)
        self.assertEqual(g_alg["fit"]["strict"]["letter"], "C")

        # 10% fakes: 100 * 0.90^20 = 12.16 (F)
        g_fake = grade(_mk_m(rows_ret=1000, fake=100), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_fake["fit"]["strict"]["score"], 12.16, delta=0.1)
        self.assertEqual(g_fake["fit"]["strict"]["letter"], "F")

    def test_strict_noise_timeout_and_ignores_cost_speed(self):
        # 10% noise: 100 * 0.90^4 = 65.61 (D)
        g_n = grade(_mk_m(rows_ret=1000, noise=100), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_n["fit"]["strict"]["score"], 65.61, delta=0.1)
        self.assertEqual(g_n["fit"]["strict"]["letter"], "D")

        # 5% timeouts (runs_planned=100, runs_ok=95, runs_timeout=5): s_runs=0.95, t_timeout=0.05 -> 100 * 0.95 * 0.95^4 = 77.38 (C)
        g_to = grade(_mk_m(runs_planned=100, runs_ok=95, runs_timeout=5), _mk_stab(s_runs=0.95, runs_planned=100),
                     inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_to["fit"]["strict"]["score"], 77.38, delta=0.1)
        self.assertEqual(g_to["fit"]["strict"]["letter"], "C")

        # Strict ignores terrible cost ($50/1k) and slow speed (p95=60s, ipm=1)
        g_slow = grade(_mk_m(ipm=1.0, latency_s={"p50": 30.0, "p95": 60.0}, cost_usd_1k=50.0, cost_basis="billed"),
                       _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_slow["fit"]["strict"]["score"], 100.0, delta=0.1)
        self.assertEqual(g_slow["fit"]["strict"]["letter"], "A")
        self.assertEqual(g_slow["fit"]["strict"]["caps"], [])

    def test_strict_fake_caps(self):
        # 0.5% fake (5/1000): raw score 100 * 0.995^20 = 90.46 (A), capped at B
        g_05 = grade(_mk_m(rows_ret=1000, fake=5), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_05["fit"]["strict"]["score"], 90.46, delta=0.1)
        self.assertEqual(g_05["fit"]["strict"]["letter"], "B")
        self.assertTrue(any("0.5%" in c for c in g_05["fit"]["strict"]["caps"]), g_05["fit"]["strict"]["caps"])
        # Canonical is still A (0.5% < 1%)
        self.assertEqual(g_05["letter"], "A")

        # 2.0% fake (20/1000): raw score 100 * 0.98^20 = 66.76 (D), capped at F
        g_20 = grade(_mk_m(rows_ret=1000, fake=20), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_20["fit"]["strict"]["score"], 66.76, delta=0.1)
        self.assertEqual(g_20["fit"]["strict"]["letter"], "F")
        self.assertTrue(any("2%" in c for c in g_20["fit"]["strict"]["caps"]), g_20["fit"]["strict"]["caps"])
        # Canonical is C (2% >= 2% max C)
        self.assertEqual(g_20["letter"], "C")

    def test_strict_weighted_fields_and_critical_caps(self):
        # 2 fields: f0 (F=1.0, weight=1.0), f1 (F=0.80, weight=4.0)
        f2 = {
            "f0": {"support": 1000, "valid": 1000, "filler": 0, "other": 0, "e": 0.0, "phi": 0.0, "F": 1.0, "required": True, "weight": 1.0, "critical": False},
            "f1": {"support": 1000, "valid": 800, "filler": 0, "other": 200, "e": 0.20, "phi": 0.0, "F": 0.80, "required": False, "weight": 4.0, "critical": False},
        }
        g_w = grade(_mk_m(fields_f3=f2), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        # Canonical equal weights: f_mean=0.90, f_min=0.80, f_eff=0.88 -> 77.44 (C)
        self.assertAlmostEqual(g_w["score"], 77.44, delta=0.1)
        # Strict weighted: f_mean_w=(1+3.2)/5=0.84, f_min=0.80, f_eff_w=0.832 -> 0.832^2.5 * 100 = 63.13 (D)
        self.assertAlmostEqual(g_w["fit"]["strict"]["score"], 63.13, delta=0.1)
        self.assertEqual(g_w["fit"]["strict"]["letter"], "D")

        # Critical field < 95% (94%) -> at most C (even when raw score > 90)
        f10_c = {
            f"f{i}": {"support": 1000, "valid": 1000, "filler": 0, "other": 0, "e": 0.0, "phi": 0.0, "F": 1.0, "required": i == 0, "weight": 1.0, "critical": False}
            for i in range(10)
        }
        f10_c["f9"].update({"valid": 940, "other": 60, "e": 0.06, "F": 0.94, "critical": True})
        g_c94 = grade(_mk_m(fields_f3=f10_c), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_c94["letter"], "A")
        self.assertGreater(g_c94["fit"]["strict"]["score"], 90.0)
        self.assertEqual(g_c94["fit"]["strict"]["letter"], "C")
        self.assertTrue(any("critical" in c.lower() and "95%" in c for c in g_c94["fit"]["strict"]["caps"]), g_c94["fit"]["strict"]["caps"])

        # Critical field < 80% (79%) -> F
        f10_c["f9"].update({"valid": 790, "other": 210, "e": 0.21, "F": 0.79, "critical": True})
        g_c79 = grade(_mk_m(fields_f3=f10_c), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_c79["letter"], "B")
        self.assertEqual(g_c79["fit"]["strict"]["letter"], "F")
        self.assertTrue(any("critical" in c.lower() and "80%" in c for c in g_c79["fit"]["strict"]["caps"]), g_c79["fit"]["strict"]["caps"])


class RealtimeFitTests(unittest.TestCase):
    def test_realtime_latency_curve_anchors_and_log_interp(self):
        cases = [
            (0.5, 100.0, "A"),
            (1.0, 100.0, "A"),
            (math.sqrt(2.0), 100.0 * (0.95 ** 0.6), "A"),  # log midpoint 1..2s -> lat=95 -> 96.97
            (2.0, 100.0 * (0.90 ** 0.6), "A"),             # 93.87
            (5.0, 100.0 * (0.75 ** 0.6), "B"),             # 84.15
            (10.0, 100.0 * (0.60 ** 0.6), "C"),            # 73.60
        ]
        for p95, expected_score, expected_letter in cases:
            g = grade(_mk_m(latency_s={"p50": p95 * 0.5, "p95": p95}), _mk_stab(),
                      inputs=500, repeats=2, complete=True, falseok=FALSEOK)
            rt = g["fit"]["realtime"]
            self.assertAlmostEqual(rt["score"], expected_score, delta=0.1, msg=f"p95={p95}")
            self.assertEqual(rt["letter"], expected_letter, msg=f"p95={p95}")
            self.assertEqual(rt["caps"], [], msg=f"p95={p95}")

    def test_realtime_429_health_and_caps(self):
        # 10% 429 rate with p95=1.0s: health = 0.90^1.5 = 0.853815 -> 100 * 0.853815^0.6 = 90.95 (A)
        g_429 = grade(_mk_m(latency_s={"p50": 0.5, "p95": 1.0}, runs_planned=100, runs_ok=90, runs_429=10),
                      _mk_stab(s_runs=1.0, runs_planned=100),
                      inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_429["fit"]["realtime"]["score"], 90.95, delta=0.1)

        # p95 > 10s (11s) -> at most C
        g_11 = grade(_mk_m(latency_s={"p50": 5.0, "p95": 11.0}), _mk_stab(),
                     inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_11["fit"]["realtime"]["letter"], "C")
        self.assertTrue(any("10s" in c or "10 s" in c for c in g_11["fit"]["realtime"]["caps"]), g_11["fit"]["realtime"]["caps"])

        # p95 > 30s (31s) -> F
        g_31 = grade(_mk_m(latency_s={"p50": 15.0, "p95": 31.0}), _mk_stab(),
                     inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_31["fit"]["realtime"]["letter"], "F")
        self.assertTrue(any("30s" in c or "30 s" in c for c in g_31["fit"]["realtime"]["caps"]), g_31["fit"]["realtime"]["caps"])

        # timeouts > 2% (3%) with p95=1s -> raw score > 90, capped at C
        g_t3 = grade(_mk_m(latency_s={"p50": 0.5, "p95": 1.0}, runs_planned=100, runs_ok=97, runs_timeout=3),
                     _mk_stab(s_runs=0.97, runs_planned=100),
                     inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertGreater(g_t3["fit"]["realtime"]["score"], 90.0)
        self.assertEqual(g_t3["fit"]["realtime"]["letter"], "C")
        self.assertTrue(any("2%" in c for c in g_t3["fit"]["realtime"]["caps"]), g_t3["fit"]["realtime"]["caps"])

        # timeouts > 5% (6%) -> F
        g_t6 = grade(_mk_m(latency_s={"p50": 0.5, "p95": 1.0}, runs_planned=100, runs_ok=94, runs_timeout=6),
                     _mk_stab(s_runs=0.94, runs_planned=100),
                     inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_t6["fit"]["realtime"]["letter"], "F")
        self.assertTrue(any("5%" in c for c in g_t6["fit"]["realtime"]["caps"]), g_t6["fit"]["realtime"]["caps"])

    def test_realtime_batch_scraper_unmeasured_p95_capped_at_c(self):
        # No latency_s -> batch scraper: letter at most C and caps says "p95 unmeasured"
        g = grade(_mk_m(latency_s=None), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        rt = g["fit"]["realtime"]
        self.assertAlmostEqual(rt["score"], 100.0, delta=0.1)
        self.assertEqual(rt["letter"], "C")
        self.assertTrue(any("p95 unmeasured" in c for c in rt["caps"]), rt["caps"])


class BulkFitTests(unittest.TestCase):
    def test_bulk_with_speed_class_and_cost_bands(self):
        # Spotless, speed_class="api" at 3000 ipm (SPD=90 -> 0.90), cost=$0.25/1k (CST=90 -> 0.90)
        # 100 * 1^0.85 * 0.90^0.25 * 0.90^0.35 = 93.87 (A)
        g = grade(_mk_m(ipm=3000.0, cost_usd_1k=0.25, cost_basis="billed"), _mk_stab(),
                  inputs=500, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g["fit"]["bulk"]["score"], 93.87, delta=0.1)
        self.assertEqual(g["fit"]["bulk"]["letter"], "A")
        self.assertEqual(g["fit"]["bulk"]["caps"], [])

        # cov=0.89 (canonical=74.73, cap C), SPD=100 (ipm=20000), cost=$1/1k (CST=80 -> 0.80)
        # 100 * 0.7473^0.85 * 1.0^0.25 * 0.80^0.35 = 72.18 (C) + inherits canonical cap
        g2 = grade(_mk_m(cov=0.89, ipm=20000.0, cost_usd_1k=1.0, cost_basis="billed"), _mk_stab(),
                   inputs=500, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g2["fit"]["bulk"]["score"], 72.18, delta=0.1)
        self.assertEqual(g2["fit"]["bulk"]["letter"], "C")
        self.assertTrue(any("coverage under 90%" in c for c in g2["fit"]["bulk"]["caps"]), g2["fit"]["bulk"]["caps"])

        # Canonical cap inheritance pulls bulk letter down even when bulk raw score is high (dead optional field -> max D)
        f20 = {f"f{i}": {"support": 1000, "valid": 1000, "filler": 0, "other": 0, "e": 0.0, "phi": 0.0, "F": 1.0, "required": i == 0}
               for i in range(20)}
        f20["f19"] = {"support": 1000, "valid": 50, "filler": 0, "other": 950, "e": 0.95, "phi": 0.0, "F": 0.05, "required": False}
        g_dead = grade(_mk_m(fields_f3=f20, ipm=20000.0, cost_usd_1k=0.0, cost_basis="billed"), _mk_stab(),
                       inputs=500, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertGreaterEqual(g_dead["fit"]["bulk"]["score"], 60.0)
        self.assertEqual(g_dead["fit"]["bulk"]["letter"], "D")
        self.assertTrue(any("dead" in c.lower() for c in g_dead["fit"]["bulk"]["caps"]), g_dead["fit"]["bulk"]["caps"])

    def test_bulk_peer_ratio_when_speed_class_none(self):
        m_fast = _mk_m(ipm=1000.0, cost_usd_1k=0.0, cost_basis="declared")
        m_slow = _mk_m(ipm=100.0, cost_usd_1k=0.0, cost_basis="declared")  # 10x slower -> M_tput = 0.5
        m_fake = _mk_m(ipm=10000.0, rows_ret=1000, fake=100, cost_usd_1k=0.0, cost_basis="declared")
        m_fast["grade"] = grade(m_fast, _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        m_slow["grade"] = grade(m_slow, _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        m_fake["grade"] = grade(m_fake, _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        attach_peer_speed({"fast": m_fast, "slow": m_slow, "fake": m_fake})
        # Fastest good scraper: M_tput = 1.0 -> 100.0 (A)
        self.assertAlmostEqual(m_fast["grade"]["fit"]["bulk"]["score"], 100.0, delta=0.1)
        self.assertEqual(m_fast["grade"]["fit"]["bulk"]["letter"], "A")
        # 10x slower: M_tput = 0.5 -> 100 * 0.5^0.25 = 84.09 (B)
        self.assertAlmostEqual(m_slow["grade"]["fit"]["bulk"]["score"], 84.09, delta=0.1)
        self.assertEqual(m_slow["grade"]["fit"]["bulk"]["letter"], "B")
        # Fast fake scraper still F (inherits canonical fake cap)
        self.assertEqual(m_fake["grade"]["fit"]["bulk"]["letter"], "F")

    def test_bulk_unknown_cost_and_cost_caps(self):
        # Unknown cost -> M_cost = 1.0 with a note
        g_unk = grade(_mk_m(ipm=20000.0, cost_usd_1k=None, cost_basis=None), _mk_stab(),
                      inputs=500, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_unk["fit"]["bulk"]["score"], 100.0, delta=0.1)
        self.assertEqual(g_unk["fit"]["bulk"]["letter"], "A")
        self.assertTrue(g_unk["fit"]["bulk"].get("note"))
        self.assertIn("cost", g_unk["fit"]["bulk"]["note"].lower())

        # Cost > $5/1k ($6/1k) -> raw score 87.68 (B), capped at C
        g_6 = grade(_mk_m(ipm=20000.0, cost_usd_1k=6.0, cost_basis="billed"), _mk_stab(),
                    inputs=500, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_6["fit"]["bulk"]["score"], 87.68, delta=0.1)
        self.assertEqual(g_6["fit"]["bulk"]["letter"], "C")
        self.assertTrue(any("$5" in c for c in g_6["fit"]["bulk"]["caps"]), g_6["fit"]["bulk"]["caps"])

        # Cost > $20/1k ($25/1k) -> raw score 82.83 (B), capped at F
        g_25 = grade(_mk_m(ipm=20000.0, cost_usd_1k=25.0, cost_basis="billed"), _mk_stab(),
                     inputs=500, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_25["fit"]["bulk"]["score"], 82.83, delta=0.1)
        self.assertEqual(g_25["fit"]["bulk"]["letter"], "F")
        self.assertTrue(any("$20" in c for c in g_25["fit"]["bulk"]["caps"]), g_25["fit"]["bulk"]["caps"])


class CanonicalInvarianceAndMetaTests(unittest.TestCase):
    def test_ungraded_and_formula2_unchanged(self):
        # Ungraded (< 20 inputs) -> fit letters are None, caps []
        g_u = grade(_mk_m(inputs_n=10), _mk_stab(), inputs=10, repeats=2, complete=True, falseok=FALSEOK)
        self.assertIsNone(g_u["letter"])
        for p in ("strict", "realtime", "bulk"):
            self.assertIsNone(g_u["fit"][p]["letter"])
            self.assertEqual(g_u["fit"][p]["caps"], [])

        # Formula 2 stays byte-for-byte unchanged (no fit key)
        m2 = {"coverage": {"value": 0.95}, "good_rows": {"value": 0.95}, "fields_filled": {"value": 0.90}, "required_min": 1.0}
        g2 = grade(m2, {"value": 1.0}, inputs=50, repeats=2, complete=True, falseok=FALSEOK, formula=2)
        self.assertNotIn("fit", g2)

    def test_canonical_grade_identical_with_and_without_weight_and_critical(self):
        """End-to-end via measure.evaluate(): weight & critical must NOT alter the canonical grade object."""
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            n = 100
            (d / "ids.txt").write_text("\n".join(str(i) for i in range(n)) + "\n", encoding="utf-8")

            def _make_cfg(extra_price: str, name: str):
                p = d / name
                p.write_text(
                    f"""config_version = 1
[bench]
name = "inv"
inputs = "ids.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0
speed_class = "api"

[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}
price = {{ type = "money"{extra_price} }}
extra1 = {{ type = "text" }}
extra2 = {{ type = "text" }}
extra3 = {{ type = "text" }}

[[scraper]]
name = "s1"
command = ["echo", "{{inputs:file}}"]
input_field = "id"
cost = {{ declared_per_1k = 0 }}

[[scraper]]
name = "s2"
command = ["echo", "{{inputs:file}}"]
input_field = "id"
cost = {{ declared_per_1k = 0 }}
""",
                    encoding="utf-8",
                )
                return config.load(p)

            cfg_plain = _make_cfg("", "plain.toml")
            cfg_weighted = _make_cfg(", weight = 4.0, critical = true", "weighted.toml")
            runs = [
                {"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
                {"scraper": "s1", "repeat": 1, "input_index": None, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
                {"scraper": "s2", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
                {"scraper": "s2", "repeat": 1, "input_index": None, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            ]
            rows = []
            # s1 misses price on 10 of 100 inputs (90% filled -> < 95% critical threshold); s2 fills everything
            for rep in (0, 1):
                for i in range(n):
                    rows.append({
                        "run": rep, "scraper": "s1", "repeat": rep, "input_index": i,
                        "row": {"id": str(i), "title": f"Item {i}", "price": None if i < 10 else "19.99",
                                "extra1": "a", "extra2": "b", "extra3": "c"},
                    })
                    rows.append({
                        "run": 2 + rep, "scraper": "s2", "repeat": rep, "input_index": i,
                        "row": {"id": str(i), "title": f"Item {i}", "price": "19.99",
                                "extra1": "a", "extra2": "b", "extra3": "c"},
                    })

            m_plain = measure.evaluate(cfg_plain, {"runs": runs}, rows)
            m_weighted = measure.evaluate(cfg_weighted, {"runs": runs}, rows)

            g_plain = dict(m_plain["scrapers"]["s1"]["grade"])
            g_weighted = dict(m_weighted["scrapers"]["s1"]["grade"])
            fit_plain = g_plain.pop("fit")
            fit_weighted = g_weighted.pop("fit")

            # Every single canonical grade key/value is 100% identical!
            self.assertEqual(g_plain, g_weighted)
            # Realtime & bulk are identical too (weight/critical used ONLY by strict)
            self.assertEqual(fit_plain["realtime"], fit_weighted["realtime"])
            self.assertEqual(fit_plain["bulk"], fit_weighted["bulk"])
            # Strict reflects weight=4.0 (lower score) and critical=true (<95% -> capped at C)
            self.assertLess(fit_weighted["strict"]["score"], fit_plain["strict"]["score"])
            self.assertEqual(fit_weighted["strict"]["letter"], "C")
            self.assertTrue(any("critical" in c.lower() for c in fit_weighted["strict"]["caps"]))


if __name__ == "__main__":
    unittest.main()
