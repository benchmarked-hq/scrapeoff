"""Proof-first tests for v3 views:
- Badge shows A? when provisional, unchanged shape
- HTML shows 6-axis tile strip, grade band, provisional A?, SPD[api]/SPD:—, CST A*/?, gone inputs + >20% warning
- Markdown shows 6 axes, grade band, provisional A?, gone inputs + >20% warning
- CLI _summary shows 6 axes, grade band, provisional A?
"""
from __future__ import annotations

import unittest

from scrapeoff import badge, cli, html, markdown


def _rep_v3(*, provisional=False, gone_count=0, total=200, speed_class="api", spd_score=95.0, spd_letter="A",
            spd_note=None, cst_display="A*", cst_letter="A"):
    gone_share = round(gone_count / total, 6) if total else 0.0
    spd_ax = {
        "score": spd_score,
        "letter": spd_letter,
        "speed_class": speed_class,
        "inputs_per_min": 5000.0,
        "vs_fastest": 2.5 if spd_note else 1.0,
        "note": spd_note,
    }
    cst_ax = {
        "score": 100.0 if cst_letter == "A" else None,
        "letter": cst_letter,
        "display": cst_display,
        "declared": cst_display.endswith("*"),
        "small_sample": cst_display == "?",
        "usd_per_1k_good_rows": 0.0 if cst_letter else None,
        "basis": "declared" if cst_display.endswith("*") else None,
    }
    return {
        "schema": 3,
        "tool": "scrapeoff",
        "versions": {"scrapeoff": "3.0.0", "falseok": "0.7.0", "python": "3.12"},
        "started_at": "2026-12-10T08:00:00Z",
        "finished_at": "2026-12-10T08:05:00Z",
        "bench": {"name": "v3-views", "mode": "detail", "key": "id", "repeats": 2, "speed_class": speed_class},
        "inputs": {"count": total, "fingerprint": "sha256:in", "gone": {"count": gone_count, "share": gone_share}},
        "money": {"budget_usd": 5.0, "spent_usd": 0.0},
        "complete": True,
        "interrupted": False,
        "runs_planned": 2,
        "rows_file": {"name": "rows.jsonl.gz", "fingerprint": "sha256:rows", "rows": 400},
        "falseok": {"version": "0.7.0", "rules_fingerprint": "sha256:fo"},
        "scrapers": {
            "alpha": {
                "scraper": "alpha",
                "kind": "command",
                "label": "self-reported",
                "runs": {"planned": 2, "by_status": {"ok": 2}},
                "rows": {"returned": 400, "linked": 400, "good": 390, "duplicates": 0, "fake": 0, "error_rows": 0},
                "coverage": {"value": 0.975, "numerator": 390, "denominator": 400, "n": 400},
                "good_rows": {"value": 0.975, "numerator": 390, "denominator": 400, "n": 400},
                "fields_filled": {"value": 1.0, "numerator": 390, "denominator": 390, "n": 390},
                "fake_rows": {"value": 0.0, "numerator": 0, "denominator": 400, "n": 400, "by_reason": {}, "examples": []},
                "fields": {"id": {"value": 1.0, "numerator": 390, "denominator": 390, "n": 390, "required": True, "failures": {}}},
                "stability": {"value": 1.0, "examples": []},
                "speed": {"duration_s": 4.68, "inputs_per_min": 5000.0},
                "cost": {"basis": "declared", "usd": 0.0, "per_1k_inputs_usd": 0.0, "per_1k_good_rows_usd": 0.0,
                         "resolved_inputs": 390, "small_sample": False},
                "inputs_gone": {"count": gone_count, "share": gone_share, "rows": gone_count * 2, "excluded": gone_count},
                "grade": {
                    "letter": "A",
                    "score": 93.86,
                    "quality": 97.5,
                    "parts": {"coverage": 97.5, "good_rows": 97.5, "fields_filled": 100.0, "stability": 100.0},
                    "caps": [],
                    "reason": "score 93.86 = 100 x cov 0.939 x int 1.000 x fld 1.000 x stb 1.000",
                    "identity": {"formula": 3, "falseok": "0.7.0", "falseok_rules": "sha256:fo"},
                    "provisional": provisional,
                    "grade_band": {"low": "B", "high": "A", "low_score": 84.5, "high_score": 98.9, "n": total - gone_count},
                    "axes": {
                        "cov": {"score": 93.86, "letter": "A"},
                        "int": {"score": 100.0, "letter": "A"},
                        "fld": {"score": 100.0, "letter": "A"},
                        "stb": {"score": 100.0, "letter": "A"},
                        "spd": spd_ax,
                        "cst": cst_ax,
                    },
                },
            }
        },
        "disagreement": {"mode": None, "reason": "one scraper"},
        "runs": [],
    }


class V3ViewsTests(unittest.TestCase):
    def test_badge_provisional_question_mark(self):
        rep_full = _rep_v3(provisional=False)
        self.assertTrue(badge.badge_message(rep_full, "alpha").startswith("A · "))
        rep_prov = _rep_v3(provisional=True, total=50)
        msg = badge.badge_message(rep_prov, "alpha")
        self.assertTrue(msg.startswith("A? · "), msg)
        self.assertEqual(badge.badge_color(rep_prov, "alpha"), badge.COLORS["A"])
        svg = badge.badge_svg(rep_prov, "alpha")
        self.assertIn("A?", svg)

    def test_html_axes_strip_band_provisional_and_gone_warning(self):
        rep = _rep_v3(provisional=True, total=50, gone_count=15, speed_class="api")  # 30% gone > 20%
        page = html.render_html(rep)
        self.assertIn("A?", page)
        self.assertIn("B–A", page)
        for lbl in ("COV", "INT", "FLD", "STB", "SPD[api]", "CST"):
            self.assertIn(lbl, page, lbl)
        self.assertIn("A*", page)
        self.assertIn("15", page)
        self.assertIn('class="warn"', page)
        self.assertIn("gone", page.lower())

        # speed_class = "none" with peer note
        rep_none = _rep_v3(speed_class="none", spd_score=None, spd_letter=None, spd_note="2.5x slower than the fastest",
                           cst_display="?", cst_letter=None)
        page_none = html.render_html(rep_none)
        self.assertIn("2.5x slower", page_none)
        self.assertIn("CST", page_none)

    def test_markdown_axes_band_provisional_and_gone_warning(self):
        rep = _rep_v3(provisional=True, total=50, gone_count=15, speed_class="api")
        md = markdown.render_markdown(rep)
        self.assertIn("A?", md)
        self.assertIn("B–A", md)
        self.assertIn("COV:A", md)
        self.assertIn("SPD[api]:A", md)
        self.assertIn("CST:A*", md)
        self.assertIn("Warning", md)
        self.assertIn("gone", md.lower())

    def test_cli_summary_shows_axes_band_and_provisional(self):
        rep = _rep_v3(provisional=True, total=50, speed_class="api")
        s = cli._summary(rep)
        self.assertIn("A?", s)
        self.assertIn("B–A", s)
        self.assertIn("COV:A", s)
        self.assertIn("SPD[api]:A", s)
        self.assertIn("CST:A*", s)


if __name__ == "__main__":
    unittest.main()
