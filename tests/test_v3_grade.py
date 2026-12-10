"""Proof-first tests for Formula 3 grading math, calibration table [1] & [6], all 13 caps [4],
6 axes [3], provisional [5A.3], grade_band [5A], and Formula 2 preservation."""
from __future__ import annotations

import unittest

from scrapeoff.grade import FORMULA, attach_peer_speed, grade
from scrapeoff.stats import wilson_ci

FALSEOK = {"version": "0.7.0", "rules_fingerprint": "sha256:test"}


def _mk_m(
    *,
    cov=1.0,
    yld=None,
    rows_ret=1000,
    fake=0,
    fake_by_conf=None,
    noise=0,
    req_fail=0,
    fields_f3=None,
    req_min_linked=1.0,
    good_rows_val=None,
    ipm=1000.0,
    latency_s=None,
    runs_planned=2,
    runs_ok=2,
    runs_timeout=0,
    runs_429=0,
    cost_usd_1k=0.0,
    cost_basis="declared",
    cost_small=False,
    inputs_n=1000,
):
    good_cnt = max(0, rows_ret - fake - noise - req_fail)
    if good_rows_val is None:
        good_rows_val = good_cnt / max(rows_ret, 1)
    if fields_f3 is None:
        fields_f3 = {
            f"f{i}": {"support": max(good_cnt, 100), "valid": max(good_cnt, 100), "filler": 0, "other": 0,
                      "e": 0.0, "phi": 0.0, "F": 1.0, "required": i == 0}
            for i in range(6)
        }
    ff_mean = sum(d["F"] for d in fields_f3.values()) / max(len(fields_f3), 1)
    fake_d = {"value": fake / max(rows_ret, 1), "numerator": fake, "denominator": rows_ret, "n": rows_ret}
    if fake_by_conf is not None:
        fake_d["by_confidence"] = fake_by_conf
    by_status = {"ok": runs_ok}
    if runs_timeout:
        by_status["timeout"] = runs_timeout
    if runs_429:
        by_status["rate_limited"] = runs_429
    other_fail = runs_planned - runs_ok - runs_timeout - runs_429
    if other_fail > 0:
        by_status["error"] = other_fail
    m = {
        "runs": {"planned": runs_planned, "by_status": by_status},
        "rows": {"returned": rows_ret, "linked": rows_ret, "good": good_cnt, "duplicates": 0, "fake": fake, "error_rows": 0},
        "coverage": {"value": cov, "numerator": int(round(cov * inputs_n * 2)), "denominator": inputs_n * 2,
                     "n": inputs_n * 2, "wilson_95": wilson_ci(cov * inputs_n, inputs_n)},
        "good_rows": {"value": good_rows_val, "numerator": good_cnt, "denominator": rows_ret, "n": rows_ret,
                      "wilson_95": wilson_ci(good_rows_val * inputs_n, inputs_n)},
        "fake_rows": fake_d,
        "fields_filled": {"value": ff_mean, "numerator": 100, "denominator": 100, "n": 100},
        "required_min": 1.0,
        "required_min_linked": req_min_linked,
        "integrity": {"rows_returned": rows_ret, "fake": fake, "noise": noise, "req_fail": req_fail},
        "fields_f3": fields_f3,
        "speed": {"duration_s": 60.0, "inputs_per_min": ipm},
        "cost": {"basis": cost_basis, "usd": 0.0 if cost_usd_1k == 0 else cost_usd_1k,
                 "per_1k_inputs_usd": cost_usd_1k, "per_1k_good_rows_usd": cost_usd_1k,
                 "resolved_inputs": inputs_n * 2, "small_sample": cost_small},
    }
    if latency_s is not None:
        m["speed"]["latency_s"] = latency_s
    if yld is not None:
        m["yield"] = {"value": yld, "numerator": int(round(yld * 100)), "denominator": 100, "n": 100}
    return m


def _mk_stab(s_runs=1.0, s_rows=1.0, s_vals=1.0, runs_planned=2):
    ok = int(round(s_runs * runs_planned))
    return {
        "runs_ok": {"value": s_runs, "numerator": ok, "denominator": runs_planned, "n": runs_planned},
        "values_same": {"value": s_vals, "numerator": int(round(s_vals * 1000)), "denominator": 1000, "n": 1000},
        "value": s_vals,
        "same_rows_between_repeats": s_rows,
        "examples": [],
    }


def _fields_6(rates_e=None, rates_phi=None, support=1000):
    rates_e = rates_e or [0.0] * 6
    rates_phi = rates_phi or [0.0] * 6
    out = {}
    for i, (e, phi) in enumerate(zip(rates_e, rates_phi)):
        f_val = max(0.0, 1.0 - e - 1.5 * phi)
        out[f"f{i}"] = {
            "support": support,
            "valid": int(round((1.0 - e - phi) * support)),
            "filler": int(round(phi * support)),
            "other": int(round(e * support)),
            "e": e,
            "phi": phi,
            "F": f_val,
            "required": i == 0,
        }
    return out


class V3CalibrationTableTests(unittest.TestCase):
    """Every row of the Formula 2 vs Formula 3 design table + the 3 worked cases (HN official, HN Algolia, 10% fake)."""

    def test_default_formula_is_3(self):
        self.assertEqual(FORMULA, 3)

    def test_row01_spotless(self):
        g = grade(_mk_m(), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g["identity"]["formula"], 3)
        self.assertAlmostEqual(g["score"], 100.0, delta=0.1)
        self.assertEqual(g["letter"], "A")
        self.assertEqual(g["caps"], [])

    def test_row02_elite_real_world(self):
        # 99% cov, 0% fake, 99% fields mean / worst 95% (five at 99.8%, one at 95.0%), 99.5% stab
        f3 = _fields_6(rates_e=[0.002, 0.002, 0.002, 0.002, 0.002, 0.05])
        g = grade(_mk_m(cov=0.99, fields_f3=f3), _mk_stab(s_vals=0.995), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 93.1, delta=0.1)
        self.assertEqual(g["letter"], "A")

    def test_row03_pretty_good(self):
        # 97% cov, 0.2% fake (2/1000), 97% fields mean / worst 90% (five at 98.4%, one at 90%), 99% stab
        # Note: the design table said 81.4; the exact computed value is 81.04.
        f3 = _fields_6(rates_e=[0.016, 0.016, 0.016, 0.016, 0.016, 0.10])
        g = grade(_mk_m(cov=0.97, rows_ret=1000, fake=2, fields_f3=f3), _mk_stab(s_vals=0.99),
                  inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 81.04, delta=0.1)
        self.assertEqual(g["letter"], "B")

    def test_row04_one_miss_in_10(self):
        g = grade(_mk_m(cov=0.90), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 76.84, delta=0.1)
        self.assertEqual(g["letter"], "C")

    def test_row05_1pct_fake(self):
        g = grade(_mk_m(rows_ret=1000, fake=10), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 88.64, delta=0.1)
        self.assertEqual(g["letter"], "B")

    def test_row06_2pct_fake(self):
        g = grade(_mk_m(rows_ret=1000, fake=20), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 78.47, delta=0.1)
        self.assertEqual(g["letter"], "C")

    def test_row07_5pct_fake(self):
        g = grade(_mk_m(rows_ret=1000, fake=50), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 54.04, delta=0.1)
        self.assertEqual(g["letter"], "F")

    def test_row08_10pct_fake(self):
        g = grade(_mk_m(rows_ret=1000, fake=100), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 28.24, delta=0.1)
        self.assertEqual(g["letter"], "F")

    def test_row09_10pct_duplicate_error_rows(self):
        g = grade(_mk_m(rows_ret=1000, noise=100), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 72.9, delta=0.1)
        self.assertEqual(g["letter"], "C")

    def test_row10_1_of_6_fields_50pct_empty(self):
        f3 = _fields_6(rates_e=[0, 0, 0, 0, 0, 0.50])
        g = grade(_mk_m(fields_f3=f3), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 69.44, delta=0.1)
        self.assertEqual(g["letter"], "D")

    def test_row11_1_of_6_fields_50pct_na_filler(self):
        f3 = _fields_6(rates_phi=[0, 0, 0, 0, 0, 0.50])
        g = grade(_mk_m(fields_f3=f3), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 56.25, delta=0.1)
        self.assertEqual(g["letter"], "F")

    def test_row12_1_of_6_fields_100pct_dead(self):
        f3 = _fields_6(rates_e=[0, 0, 0, 0, 0, 1.0])
        g = grade(_mk_m(fields_f3=f3), _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 44.44, delta=0.1)
        self.assertEqual(g["letter"], "F")

    def test_row13_mediocre(self):
        f3 = _fields_6(rates_e=[0, 0, 0, 0, 0, 0.30])
        g = grade(_mk_m(cov=0.92, rows_ret=1000, fake=20, fields_f3=f3), _mk_stab(s_vals=0.97),
                  inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g["score"], 48.55, delta=0.1)
        self.assertEqual(g["letter"], "F")

    def test_case_a_hn_official_raw_and_gone(self):
        # Raw: cov=0.9679, req_fail=6420/200000=0.0321, ipm=26434, api class
        m_raw = _mk_m(cov=0.9679, rows_ret=200000, req_fail=6420, req_min_linked=0.9679,
                      good_rows_val=0.9679, ipm=26434.0, inputs_n=100000)
        g_raw = grade(m_raw, _mk_stab(), inputs=100000, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_raw["score"], 89.21, delta=0.1)
        self.assertEqual(g_raw["letter"], "B")
        self.assertEqual(g_raw["caps"], [])
        self.assertEqual(g_raw["axes"]["cov"]["letter"], "A")
        self.assertEqual(g_raw["axes"]["int"]["letter"], "A")
        self.assertEqual(g_raw["axes"]["spd"]["letter"], "A")
        self.assertEqual(g_raw["axes"]["cst"]["letter"], "A")
        self.assertTrue(g_raw["axes"]["cst"]["declared"])

        # With gone_when: cov=1.0, req_fail=0
        m_gone = _mk_m(cov=1.0, rows_ret=200000, req_fail=0, req_min_linked=1.0,
                       good_rows_val=1.0, ipm=26434.0, inputs_n=96790)
        g_gone = grade(m_gone, _mk_stab(), inputs=96790, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_gone["score"], 100.0, delta=0.1)
        self.assertEqual(g_gone["letter"], "A")

    def test_case_b_hn_algolia_raw_and_gone(self):
        m_raw = _mk_m(cov=0.8889, rows_ret=177780, ipm=1000.0, inputs_n=100000)
        g_raw = grade(m_raw, _mk_stab(), inputs=100000, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_raw["score"], 74.50, delta=0.1)
        self.assertEqual(g_raw["letter"], "C")
        self.assertAlmostEqual(g_raw["axes"]["spd"]["score"], 82.84, delta=0.1)
        self.assertEqual(g_raw["axes"]["spd"]["letter"], "B")

        m_gone = _mk_m(cov=0.8889 / 0.9679, rows_ret=177780, ipm=1000.0, inputs_n=96790)
        g_gone = grade(m_gone, _mk_stab(), inputs=96790, repeats=2, complete=True, falseok=FALSEOK, speed_class="api")
        self.assertAlmostEqual(g_gone["score"], 80.83, delta=0.1)
        self.assertEqual(g_gone["letter"], "B")

    def test_case_c_10pct_fake_high_and_medium(self):
        # All high confidence
        g_hi = grade(_mk_m(rows_ret=1000, fake=100, fake_by_conf={"high": 100, "medium": 0, "low": 0}),
                     _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_hi["score"], 28.24, delta=0.1)
        self.assertEqual(g_hi["letter"], "F")
        # Half high, half medium -> f_eff = 0.075 -> 0.925^12 = 39.24 F
        g_mix = grade(_mk_m(rows_ret=1000, fake=100, fake_by_conf={"high": 50, "medium": 50, "low": 0}),
                      _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)
        self.assertAlmostEqual(g_mix["score"], 39.24, delta=0.1)
        self.assertEqual(g_mix["letter"], "F")


class V3CapsAxesProvisionalTests(unittest.TestCase):
    def test_fake_cap_guard_single_fake_row_does_not_trigger_percentage_cap(self):
        # 1 fake row in 50 rows = 2% fake, but fake_count=1 < 2 -> percentage cap does NOT fire
        g = grade(_mk_m(rows_ret=50, fake=1, inputs_n=25), _mk_stab(), inputs=25, repeats=2, complete=True, falseok=FALSEOK)
        self.assertFalse(any("fake" in c.lower() for c in g["caps"]), g["caps"])
        # 2 fake rows in 100 rows = 2% fake, fake_count=2 >= 2 -> cap DOES fire (max C)
        g2 = grade(_mk_m(rows_ret=100, fake=2, inputs_n=50), _mk_stab(), inputs=50, repeats=2, complete=True, falseok=FALSEOK)
        self.assertTrue(any("fake" in c.lower() for c in g2["caps"]), g2["caps"])
        self.assertEqual(g2["letter"], "C")

    def test_all_13_caps(self):
        # 1-3: fake >= 5% F, >= 2% max C, >= 1% max B
        self.assertEqual(grade(_mk_m(rows_ret=1000, fake=50), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)["letter"], "F")
        self.assertEqual(grade(_mk_m(rows_ret=1000, fake=20), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)["letter"], "C")
        self.assertEqual(grade(_mk_m(rows_ret=1000, fake=10), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)["letter"], "B")
        # 4-6: coverage < 60% F, < 75% max D, < 90% max C
        g_c59 = grade(_mk_m(cov=0.59), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_c59["letter"], "F")
        self.assertTrue(any("60%" in c for c in g_c59["caps"]), g_c59["caps"])
        g_c74 = grade(_mk_m(cov=0.74), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_c74["letter"], "F")  # 0.74^2.5 = 47.13 (already F; cap never raises F to D)
        self.assertTrue(any("75%" in c for c in g_c74["caps"]), g_c74["caps"])
        g_c89 = grade(_mk_m(cov=0.89), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_c89["letter"], "C")
        self.assertTrue(any("90%" in c for c in g_c89["caps"]), g_c89["caps"])
        # 7-8: required field fill rate over linked rows < 75% F, < 90% max C
        g_r74 = grade(_mk_m(req_min_linked=0.74), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_r74["letter"], "F")
        self.assertTrue(any("required" in c.lower() for c in g_r74["caps"]), g_r74["caps"])
        g_r89 = grade(_mk_m(req_min_linked=0.89), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_r89["letter"], "C")
        self.assertTrue(any("required" in c.lower() for c in g_r89["caps"]), g_r89["caps"])
        # 9: good_rows < 75% F
        g_gr74 = grade(_mk_m(good_rows_val=0.74), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_gr74["letter"], "F")
        self.assertTrue(any("good rows" in c.lower() for c in g_gr74["caps"]), g_gr74["caps"])
        # 10: dead optional field F_i < 10% with support >= max(20, 5% of N) -> max D
        f20 = {f"f{i}": {"support": 1000, "valid": 1000, "filler": 0, "other": 0, "e": 0.0, "phi": 0.0, "F": 1.0, "required": i == 0}
               for i in range(20)}
        f20["f19"] = {"support": 1000, "valid": 90, "filler": 0, "other": 910, "e": 0.91, "phi": 0.0, "F": 0.09, "required": False}
        g_dead = grade(_mk_m(fields_f3=f20), _mk_stab(), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertGreaterEqual(g_dead["score"], 60.0)
        self.assertEqual(g_dead["letter"], "D")
        self.assertTrue(any("dead" in c.lower() for c in g_dead["caps"]), g_dead["caps"])
        # 11-12: runs_ok < 100% -> max C; runs_ok < 75% -> F
        g_run90 = grade(_mk_m(runs_planned=10, runs_ok=9), _mk_stab(s_runs=0.90, runs_planned=10),
                        inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_run90["letter"], "C")
        self.assertTrue(any("run" in c.lower() for c in g_run90["caps"]), g_run90["caps"])
        g_run50 = grade(_mk_m(runs_planned=2, runs_ok=1), _mk_stab(s_runs=0.50, runs_planned=2),
                        inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_run50["letter"], "F")
        self.assertTrue(any("75%" in c for c in g_run50["caps"]), g_run50["caps"])
        # 13: repeat stability S_rows * S_vals < 0.85 -> max D
        g_stb84 = grade(_mk_m(), _mk_stab(s_rows=1.0, s_vals=0.84), inputs=500, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_stb84["letter"], "D")
        self.assertTrue(any("stability" in c.lower() for c in g_stb84["caps"]), g_stb84["caps"])

    def test_spd_classes_health_and_peer_none(self):
        # speed_class = browser: 60 ipm -> 90 (A), 2 ipm -> 60 (D)
        g_br = grade(_mk_m(ipm=60.0), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK, speed_class="browser")
        self.assertAlmostEqual(g_br["axes"]["spd"]["score"], 90.0, delta=0.1)
        self.assertEqual(g_br["axes"]["spd"]["letter"], "A")
        self.assertEqual(g_br["axes"]["spd"]["speed_class"], "browser")
        # speed health: p95/p50 = 12 -> sqrt(3/12) = 0.5 -> 90 * 0.5 = 45 (F)
        g_jit = grade(_mk_m(ipm=60.0, latency_s={"p50": 1.0, "p95": 12.0}), _mk_stab(),
                      inputs=200, repeats=2, complete=True, falseok=FALSEOK, speed_class="browser")
        self.assertAlmostEqual(g_jit["axes"]["spd"]["score"], 45.0, delta=0.1)
        self.assertEqual(g_jit["axes"]["spd"]["letter"], "F")
        # speed_class = none -> score/letter null + peer vs_fastest (ignoring broken fast scraper with fake >= 5%)
        s_fast_clean = {"grade": grade(_mk_m(ipm=200.0), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK),
                        "speed": {"inputs_per_min": 200.0}, "fake_rows": {"value": 0.0}}
        s_slow_clean = {"grade": grade(_mk_m(ipm=50.0), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK),
                        "speed": {"inputs_per_min": 50.0}, "fake_rows": {"value": 0.0}}
        s_fast_fake = {"grade": grade(_mk_m(ipm=5000.0, rows_ret=1000, fake=100), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK),
                       "speed": {"inputs_per_min": 5000.0}, "fake_rows": {"value": 0.10}}
        attach_peer_speed({"fast": s_fast_clean, "slow": s_slow_clean, "fake": s_fast_fake})
        self.assertIsNone(s_slow_clean["grade"]["axes"]["spd"]["score"])
        self.assertIsNone(s_slow_clean["grade"]["axes"]["spd"]["letter"])
        self.assertAlmostEqual(s_slow_clean["grade"]["axes"]["spd"]["vs_fastest"], 4.0, delta=0.01)
        self.assertIn("4.0x slower", s_slow_clean["grade"]["axes"]["spd"]["note"])
        self.assertAlmostEqual(s_fast_clean["grade"]["axes"]["spd"]["vs_fastest"], 1.0, delta=0.01)

    def test_cst_bands_declared_and_unknown(self):
        for usd, want in [(0.0, "A"), (0.25, "A"), (0.50, "B"), (1.0, "B"), (3.0, "C"), (5.0, "C"), (15.0, "D"), (20.0, "D"), (25.0, "F")]:
            g = grade(_mk_m(cost_usd_1k=usd, cost_basis="billed"), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK)
            self.assertEqual(g["axes"]["cst"]["letter"], want, usd)
            self.assertEqual(g["axes"]["cst"]["display"], want)
        g_dec = grade(_mk_m(cost_usd_1k=0.0, cost_basis="declared"), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g_dec["axes"]["cst"]["display"], "A*")
        g_sm = grade(_mk_m(cost_usd_1k=0.0, cost_basis="billed", cost_small=True), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK)
        self.assertIsNone(g_sm["axes"]["cst"]["letter"])
        self.assertEqual(g_sm["axes"]["cst"]["display"], "?")
        g_unk = grade(_mk_m(cost_usd_1k=None, cost_basis=None), _mk_stab(), inputs=200, repeats=2, complete=True, falseok=FALSEOK)
        self.assertIsNone(g_unk["axes"]["cst"]["letter"])
        self.assertEqual(g_unk["axes"]["cst"]["display"], "?")

    def test_provisional_and_grade_band(self):
        # n=20 spotless -> A, provisional=True, band D..A
        g20 = grade(_mk_m(inputs_n=20), _mk_stab(), inputs=20, repeats=2, complete=True, falseok=FALSEOK)
        self.assertEqual(g20["letter"], "A")
        self.assertTrue(g20["provisional"])
        self.assertEqual(g20["grade_band"]["low"], "D")
        self.assertEqual(g20["grade_band"]["high"], "A")
        self.assertEqual(g20["grade_band"]["n"], 20)
        # n=99 -> provisional=True
        g99 = grade(_mk_m(inputs_n=99), _mk_stab(), inputs=99, repeats=2, complete=True, falseok=FALSEOK)
        self.assertTrue(g99["provisional"])
        # n=100 -> provisional=False, band A..A
        g100 = grade(_mk_m(inputs_n=100), _mk_stab(), inputs=100, repeats=2, complete=True, falseok=FALSEOK)
        self.assertFalse(g100["provisional"])
        self.assertEqual(g100["grade_band"]["low"], "A")
        self.assertEqual(g100["grade_band"]["high"], "A")

    def test_formula_2_unchanged_byte_for_byte(self):
        m = {"coverage": {"value": 0.95}, "good_rows": {"value": 0.95}, "fields_filled": {"value": 0.90}, "required_min": 1.0}
        g2 = grade(m, {"value": 1.0}, inputs=50, repeats=2, complete=True, falseok=FALSEOK, formula=2)
        self.assertEqual(g2["identity"]["formula"], 2)
        self.assertEqual(g2["score"], 89.54)
        self.assertEqual(g2["letter"], "B")
        self.assertNotIn("axes", g2)
        self.assertNotIn("provisional", g2)
        self.assertNotIn("grade_band", g2)


if __name__ == "__main__":
    unittest.main()
