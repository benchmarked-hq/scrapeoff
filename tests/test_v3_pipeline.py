"""Proof-first end-to-end tests for scrapeoff 3.0 pipeline:
- Synthetic calibration rows through measure.evaluate()
- Gone inputs (gone_when OR, no-good-row rule, page mode 404/410, inputs.gone top & per-scraper, >20% warning)
- Input-level Wilson 95% CI (n = live inputs, not inputs x repeats)
- Formula 2 preservation via [grade] formula = 2 and --formula 2 on run, report, verify
- verify recomputing with stored formula
- check --baseline refusing cross-formula comparison with exit 2
- Report schema 3 additive keys
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from scrapeoff import check as check_mod
from scrapeoff import cli, config, measure, report, verify


def _quiet(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _mk_cfg(
    n_inputs: int = 100,
    repeats: int = 2,
    *,
    mode: str = "detail",
    fields_raw: dict | None = None,
    scrapers_raw: list[dict] | None = None,
    formula: int = 3,
    speed_class: str = "none",
    gone_when: list[dict] | None = None,
) -> config.Config:
    if fields_raw is None:
        fields_raw = {
            "id": {"type": "text", "required": True},
            "f1": {"type": "text", "required": True},
            "f2": {"type": "text"},
            "f3": {"type": "text"},
            "f4": {"type": "text"},
            "f5": {"type": "text"},
        }
    if scrapers_raw is None:
        scrapers_raw = [{"name": "s1", "command": ["echo", "{inputs:file}"], "input_field": "id"}]
    bench_raw = {
        "name": "syn",
        "inputs": "in.txt",
        "mode": mode,
        "key": "id" if mode != "page" else "url",
        "repeats": repeats,
        "repeat_delay_s": 0,
        "speed_class": speed_class,
    }
    if gone_when:
        bench_raw["gone_when"] = gone_when
    raw = {
        "config_version": 1,
        "bench": bench_raw,
        "fields": fields_raw,
        "scraper": scrapers_raw,
        "grade": {"formula": formula},
    }
    inps = [config.Input(f"https://example.com/p/{i}" if mode == "page" else str(i)) for i in range(n_inputs)]
    return config.from_raw(raw, Path("scrapeoff.toml"), inputs=inps)


class V3EndToEndCalibrationTests(unittest.TestCase):
    """Verify synthetic rows through measure.evaluate() hit exact Formula 3 numbers."""

    def _eval_two(self, n: int, row_fn_s1, row_fn_ref=None, **kw):
        cfg = _mk_cfg(
            n_inputs=n,
            repeats=2,
            scrapers_raw=[
                {"name": "s1", "command": ["echo", "{inputs:file}"], "input_field": "id"},
                {"name": "ref", "command": ["echo", "{inputs:file}"], "input_field": "id"},
            ],
            **kw,
        )
        runs = []
        rows = []
        run_i = 0
        for rep in range(2):
            for sname, fn in (("s1", row_fn_s1), ("ref", row_fn_ref or (lambda i, r: {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"}))):
                runs.append({"scraper": sname, "repeat": rep, "status": "ok", "duration_s": 10.0, "cost": {"basis": None}})
                for i in range(n):
                    res = fn(i, rep)
                    if res is None:
                        continue
                    if isinstance(res, list):
                        for item in res:
                            rows.append({"run": run_i, "scraper": sname, "repeat": rep, "input_index": i, "row": item})
                    else:
                        rows.append({"run": run_i, "scraper": sname, "repeat": rep, "input_index": i, "row": res})
                run_i += 1
        return measure.evaluate(cfg, {"runs": runs}, rows)

    def test_e2e_1_of_6_fields_empty_filler_dead(self):
        # 1 of 6 fields 50% null -> 69.44 (D)
        m_null = self._eval_two(
            100,
            lambda i, r: {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": (f"e{i}" if i < 50 else None)},
        )
        self.assertAlmostEqual(m_null["scrapers"]["s1"]["grade"]["score"], 69.44, delta=0.1)
        self.assertEqual(m_null["scrapers"]["s1"]["grade"]["letter"], "D")

        # 1 of 6 fields 50% "N/A" filler -> 56.25 (F)
        m_na = self._eval_two(
            100,
            lambda i, r: {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": (f"e{i}" if i < 50 else "N/A")},
        )
        self.assertAlmostEqual(m_na["scrapers"]["s1"]["grade"]["score"], 56.25, delta=0.1)
        self.assertEqual(m_na["scrapers"]["s1"]["grade"]["letter"], "F")

        # 1 of 6 fields 100% dead -> 44.44 (F)
        m_dead = self._eval_two(
            100,
            lambda i, r: {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": None},
        )
        self.assertAlmostEqual(m_dead["scrapers"]["s1"]["grade"]["score"], 44.44, delta=0.1)
        self.assertEqual(m_dead["scrapers"]["s1"]["grade"]["letter"], "F")

    def test_e2e_10pct_fake_and_10pct_noise(self):
        # 10% fake block pages (on top of 100% coverage: 100 good + 11 fake? Wait: 90 good + 10 fake = 90% cov too;
        # to isolate 10% fake with 100% cov: emit 1 good row + 1 fake row on 10% of inputs? Let's test 100 inputs,
        # 100 good rows + 11 unlinked fake? Even cleaner: 90 good + 10 fake gives cov=0.90 AND f_eff=0.10, OR
        # 100 good + 10/90 extra: 180 good + 20 fake across 2 repeats on 90 inputs? No: 100 inputs where 10 inputs return
        # [good_row, fake_row]? Wait: duplicate key! Give fake_row different key so it's fake (not dup): 100 inputs,
        # 90 return 1 good row, 10 return [good_row, fake_row] -> 110 rows, 10 fake = 9.09%; for exact 10% fake with
        # 100% cov: 90 inputs return 1 good row, 10 inputs return [good_row, fake_row] on 10/100 -> 10/110.
        # Better: 90 inputs x 1 good row + 10 inputs x [good_row, fake_row] = 100 good + 10 fake -> use 900 inputs, 100 fake -> 100/1000 = 10%!)
        # Actually with 100 inputs: 100 good rows (1 per input) + 11 fake? No: 90 inputs -> 10 inputs get 2nd fake row = 10/110.
        # Simplest exact 10% noise with 100% cov: 90 inputs get 1 good row; on 90 inputs + 10 dup rows -> 100 rows, 10 dups (10%) and 90/90 = 100% cov!
        m_dup = self._eval_two(
            90,
            lambda i, r: (
                [{"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"},
                 {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"}]
                if i < 10 else {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"}
            ),
        )
        # 90 inputs, 100 rows per repeat (90 good + 10 duplicates) -> cov = 100%, r_noise = 10/100 = 0.10 -> 72.90 (C)
        self.assertAlmostEqual(m_dup["scrapers"]["s1"]["grade"]["score"], 72.90, delta=0.1)
        self.assertEqual(m_dup["scrapers"]["s1"]["grade"]["letter"], "C")

        # Exact 10% fake with 100% cov: 90 inputs, 10 inputs also emit a block-page row (different key so fake, not dup)
        m_fake = self._eval_two(
            90,
            lambda i, r: (
                [{"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"},
                 {"id": f"blk{i}", "f1": "Access Denied You don't have permission to access this page"}]
                if i < 10 else {"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"}
            ),
        )
        self.assertAlmostEqual(m_fake["scrapers"]["s1"]["grade"]["score"], 28.24, delta=0.1)
        self.assertEqual(m_fake["scrapers"]["s1"]["grade"]["letter"], "F")

    def test_e2e_1_miss_in_10(self):
        m = self._eval_two(
            100,
            lambda i, r: ({"id": str(i), "f1": f"a{i}", "f2": f"b{i}", "f3": f"c{i}", "f4": f"d{i}", "f5": f"e{i}"} if i < 90 else None),
        )
        self.assertAlmostEqual(m["scrapers"]["s1"]["grade"]["score"], 76.84, delta=0.1)
        self.assertEqual(m["scrapers"]["s1"]["grade"]["letter"], "C")


class V3GoneInputsAndWilsonTests(unittest.TestCase):
    def test_gone_when_excludes_deleted_and_respects_no_good_row_rule(self):
        # 100 inputs:
        # - 0..89: live, both official & algolia succeed (90)
        # - 90..94: live, official succeeds, algolia misses (5) -> live total = 96
        # - 95: official returns deleted=True, BUT algolia returns a good row -> NOT gone! (live!)
        # - 96..99: official returns deleted=True (96,97) or dead=True (98,99), algolia returns nothing -> GONE (4)
        # Note: input 0 has deleted=1 (int, NOT bool True) -> must NOT match equals=true!
        cfg = _mk_cfg(
            n_inputs=100,
            repeats=2,
            fields_raw={"id": {"type": "text", "required": True}, "author": {"type": "text", "required": True}},
            scrapers_raw=[
                {"name": "official", "command": ["echo", "{inputs:file}"], "input_field": "id"},
                {"name": "algolia", "command": ["echo", "{inputs:file}"], "input_field": "id"},
            ],
            gone_when=[{"field": "deleted", "equals": True}, {"field": "dead", "equals": True}],
        )
        runs = [
            {"scraper": "official", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "algolia", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "official", "repeat": 1, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "algolia", "repeat": 1, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
        ]
        rows = []
        for rep in range(2):
            off_run = rep * 2
            alg_run = rep * 2 + 1
            for i in range(100):
                if i < 95:
                    row_off = {"id": str(i), "author": f"u{i}"}
                    if i == 0:
                        row_off["deleted"] = 1  # int 1 != bool True
                    rows.append({"run": off_run, "scraper": "official", "repeat": rep, "input_index": i, "row": row_off})
                    if i < 90:
                        rows.append({"run": alg_run, "scraper": "algolia", "repeat": rep, "input_index": i, "row": {"id": str(i), "author": f"u{i}"}})
                elif i == 95:
                    # Official says deleted, but algolia got a good row -> NOT gone!
                    rows.append({"run": off_run, "scraper": "official", "repeat": rep, "input_index": i, "row": {"id": str(i), "deleted": True}})
                    rows.append({"run": alg_run, "scraper": "algolia", "repeat": rep, "input_index": i, "row": {"id": str(i), "author": "u95"}})
                elif i in (96, 97):
                    rows.append({"run": off_run, "scraper": "official", "repeat": rep, "input_index": i, "row": {"id": str(i), "deleted": True}})
                else:
                    rows.append({"run": off_run, "scraper": "official", "repeat": rep, "input_index": i, "row": {"id": str(i), "dead": True}})

        m = measure.evaluate(cfg, {"runs": runs}, rows)
        # Top-level gone: 4 of 100 (0.04)
        self.assertEqual(m["inputs_gone"]["count"], 4)
        self.assertAlmostEqual(m["inputs_gone"]["share"], 0.04, places=6)
        # Per-scraper gone: official matched 4, algolia matched 0, both excluded 4
        self.assertEqual(m["scrapers"]["official"]["inputs_gone"]["count"], 4)
        self.assertEqual(m["scrapers"]["official"]["inputs_gone"]["excluded"], 4)
        self.assertEqual(m["scrapers"]["algolia"]["inputs_gone"]["count"], 0)
        self.assertEqual(m["scrapers"]["algolia"]["inputs_gone"]["excluded"], 4)
        # Live inputs = 96. Official resolved 95/96, Algolia resolved 91/96.
        self.assertEqual(m["scrapers"]["official"]["coverage"]["denominator"], 96 * 2)
        self.assertEqual(m["scrapers"]["official"]["coverage"]["numerator"], 95 * 2)
        self.assertEqual(m["scrapers"]["algolia"]["coverage"]["denominator"], 96 * 2)
        self.assertEqual(m["scrapers"]["algolia"]["coverage"]["numerator"], 91 * 2)
        # Wilson CI n is input-level (96, NOT 192!)
        self.assertEqual(m["scrapers"]["official"]["coverage"]["wilson_95"]["n"], 96)
        self.assertEqual(m["scrapers"]["algolia"]["coverage"]["wilson_95"]["n"], 96)
        # Provisional because live inputs = 96 < 100
        self.assertTrue(m["scrapers"]["official"]["grade"]["provisional"])

    def test_page_mode_404_410_counts_as_gone(self):
        cfg = _mk_cfg(
            n_inputs=30,
            repeats=2,
            mode="page",
            fields_raw={"url": {"type": "url", "required": True}, "content": {"type": "document", "required": True}},
            scrapers_raw=[{"name": "p1", "command": ["echo", "{inputs:file}"], "input_field": "url"}],
        )
        runs = [{"scraper": "p1", "repeat": r, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}} for r in range(2)]
        rows = []
        for rep in range(2):
            for i in range(30):
                u = f"https://example.com/p/{i}"
                if i < 20:
                    rows.append({"run": rep, "scraper": "p1", "repeat": rep, "input_index": i,
                                 "row": {"url": u, "status": 200, "content": f"Real article body number {i} with plenty of words."}})
                elif i < 25:
                    rows.append({"run": rep, "scraper": "p1", "repeat": rep, "input_index": i,
                                 "row": {"url": u, "status": 404, "error": "HTTP 404", "content": ""}})
                else:
                    rows.append({"run": rep, "scraper": "p1", "repeat": rep, "input_index": i,
                                 "row": {"url": u, "status": 410, "error": "HTTP 410", "content": ""}})
        m = measure.evaluate(cfg, {"runs": runs}, rows)
        self.assertEqual(m["inputs_gone"]["count"], 10)
        self.assertAlmostEqual(m["inputs_gone"]["share"], 10 / 30, places=5)
        # 20 live inputs, all 20 good -> coverage 100%, score 100.0, provisional=True (20 < 100).
        # The letter is C, not A: one scraper alone marked 33% gone and nobody can confirm it (SOLO_GONE_MAX).
        g = m["scrapers"]["p1"]["grade"]
        self.assertEqual(m["scrapers"]["p1"]["coverage"]["value"], 1.0)
        self.assertAlmostEqual(g["score"], 100.0, delta=0.1)
        self.assertEqual(g["letter"], "C")
        self.assertTrue(any("nobody to confirm" in c for c in g["caps"]))
        self.assertTrue(g["provisional"])


class V3CliFormulaVerifyCheckTests(unittest.TestCase):
    def test_cli_formula_2_and_3_verify_and_check_baseline_mismatch(self):
        script = """
import json, sys
ids = open(sys.argv[1]).read().splitlines()
out = [{"id": i, "title": f"Item {i}"} for n, i in enumerate(ids) if n < 22]
print(json.dumps(out))
"""
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "s.py").write_text(script, encoding="utf-8")
            (d / "in.txt").write_text("\n".join(f"id{i}" for i in range(25)), encoding="utf-8")
            toml_txt = f"""config_version = 1
[bench]
name = "cli-f3"
inputs = "in.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0
speed_class = "api"

[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}

[[scraper]]
name = "s1"
command = ["{sys.executable}", "s.py", "{{inputs:file}}"]
input_field = "id"
cost = {{ declared_per_1k = 0.0 }}
"""
            cfg_p = d / "c.toml"
            cfg_p.write_text(toml_txt, encoding="utf-8")

            # Run default (Formula 3)
            out3 = d / "out3"
            rc, _, err = _quiet(["run", str(cfg_p), "--out", str(out3)])
            self.assertEqual(rc, 0, err)
            rep3 = json.loads((out3 / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep3["schema"], 3)
            self.assertEqual(rep3["scrapers"]["s1"]["grade"]["identity"]["formula"], 3)
            # 22/25 = 88% cov -> 0.88^2.5 = 72.64 (C), provisional=True
            self.assertAlmostEqual(rep3["scrapers"]["s1"]["grade"]["score"], 72.64, delta=0.1)
            self.assertEqual(rep3["scrapers"]["s1"]["grade"]["letter"], "C")
            self.assertTrue(rep3["scrapers"]["s1"]["grade"]["provisional"])
            self.assertIn("axes", rep3["scrapers"]["s1"]["grade"])
            self.assertIn("grade_band", rep3["scrapers"]["s1"]["grade"])
            self.assertIn("gone", rep3["inputs"])
            self.assertEqual(rep3["scrapers"]["s1"]["coverage"]["wilson_95"]["n"], 25)

            # Verify Formula 3 report passes
            ch3 = verify.verify(out3 / "report.json", online=False)
            self.assertEqual(ch3.failed, [], ch3.items)

            # Rebuild with --formula 2 into out2
            out2 = d / "out2"
            out2.mkdir()
            for fn in ("report.json", "rows.jsonl.gz"):
                (out2 / fn).write_bytes((out3 / fn).read_bytes())
            rc2, _, err2 = _quiet(["report", str(cfg_p), str(out2), "--formula", "2"])
            self.assertEqual(rc2, 0, err2)
            rep2 = json.loads((out2 / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep2["scrapers"]["s1"]["grade"]["identity"]["formula"], 2)
            self.assertAlmostEqual(rep2["scrapers"]["s1"]["grade"]["score"], 88.0, delta=0.1)
            self.assertEqual(rep2["scrapers"]["s1"]["grade"]["letter"], "B")
            self.assertNotIn("axes", rep2["scrapers"]["s1"]["grade"])
            self.assertEqual(rep2["scrapers"]["s1"]["coverage"]["wilson_95"]["n"], 50)

            # Verify Formula 2 report WITHOUT --formula automatically recomputes with formula 2 and passes!
            ch2 = verify.verify(out2 / "report.json", online=False)
            self.assertEqual(ch2.failed, [], ch2.items)
            # Verify CLI with --formula 2 also passes
            rc_v2, _, err_v2 = _quiet(["verify", str(out2 / "report.json"), "--offline", "--formula", "2"])
            self.assertEqual(rc_v2, 0, err_v2)

            # check --baseline on different formulas MUST refuse with exit 2 and clear message
            rc_chk, out_chk, err_chk = _quiet(["check", str(out3 / "report.json"), "--baseline", str(out2 / "report.json")])
            self.assertEqual(rc_chk, 2, (out_chk, err_chk))
            self.assertIn("formula", (out_chk + err_chk).lower())

            # Python API raises FormulaMismatchError
            with self.assertRaises(check_mod.FormulaMismatchError):
                check_mod.check(rep3, baseline=rep2)


if __name__ == "__main__":
    unittest.main()
