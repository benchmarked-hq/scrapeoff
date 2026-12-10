"""Proof-first tests for 3.1.0 fit grade views (CLI, Markdown, HTML, badges unchanged, verify)."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from scrapeoff import badge, cli, config, html, markdown, report, verify
from tests.test_v3_views import _rep_v3


def _rep_v31(*, provisional=False, profile=None):
    rep = _rep_v3(provisional=provisional, total=50 if provisional else 200)
    rep["scrapers"]["alpha"]["grade"]["fit"] = {
        "strict": {"score": 82.4, "letter": "B", "caps": []},
        "realtime": {"score": 74.1, "letter": "C", "caps": ["p95 unmeasured: at most C"]},
        "bulk": {"score": 94.5, "letter": "A", "caps": [], "note": "cost unknown"},
    }
    if profile is not None:
        rep["grade"] = {"profile": profile}
        rep.setdefault("config", {})["grade"] = {"profile": profile}
    return rep


class V31ViewsTests(unittest.TestCase):
    def test_cli_summary_fit_line_provisional_and_highlight(self):
        rep = _rep_v31()
        line = cli._summary(rep)
        self.assertIn("] fit S:B R:C K:A,", line)

        rep_prov = _rep_v31(provisional=True)
        line_p = cli._summary(rep_prov)
        self.assertIn("] fit S:B? R:C? K:A?,", line_p)

        rep_hi = _rep_v31(profile="strict")
        line_hi = cli._summary(rep_hi)
        self.assertIn("fit [S:B] R:C K:A", line_hi)

    def test_markdown_fit_column_provisional_and_highlight(self):
        rep = _rep_v31()
        md = markdown.render_markdown(rep)
        self.assertIn("| Fit |", md)
        self.assertIn("| S:B R:C K:A |", md)

        rep_prov = _rep_v31(provisional=True)
        md_p = markdown.render_markdown(rep_prov)
        self.assertIn("| S:B? R:C? K:A? |", md_p)

        rep_hi = _rep_v31(profile="realtime")
        md_hi = markdown.render_markdown(rep_hi)
        self.assertIn("| S:B **R:C** K:A |", md_hi)

        # Report without grade.fit omits Fit column
        md_old = markdown.render_markdown(_rep_v3())
        self.assertNotIn("| Fit |", md_old)

    def test_html_three_chip_row_hover_scores_provisional_and_highlight(self):
        rep = _rep_v31()
        page = html.render_html(rep)
        self.assertIn('class="fits"', page)
        # 3-chip row appears after the 6 sub-grade tiles
        self.assertLess(page.index('class="axes"'), page.index('class="fits"'))
        for lbl in ("strict", "realtime", "bulk"):
            self.assertIn(f"<small>{lbl}</small>", page)
        # Hover titles carry scores and cap/note
        self.assertIn("82.4", page)
        self.assertIn("74.1", page)
        self.assertIn("94.5", page)
        self.assertIn("p95 unmeasured", page)
        self.assertIn("cost unknown", page)

        # Provisional '?' on fit chip letters
        page_p = html.render_html(_rep_v31(provisional=True))
        self.assertIn(">B?</b>", page_p)
        self.assertIn(">C?</b>", page_p)
        self.assertIn(">A?</b>", page_p)

        # Highlighted profile chip
        page_hi = html.render_html(_rep_v31(profile="bulk"))
        self.assertIn('class="fit hi"', page_hi)
        # Only one chip highlighted
        self.assertEqual(page_hi.count('class="fit hi"'), 1)

    def test_badges_unchanged_canonical_only(self):
        rep_base = _rep_v3()
        rep_fit = _rep_v31(profile="strict")
        self.assertEqual(badge.badge_message(rep_base, "alpha"), badge.badge_message(rep_fit, "alpha"))
        self.assertEqual(badge.badge_color(rep_base, "alpha"), badge.badge_color(rep_fit, "alpha"))
        self.assertEqual(badge.badge_svg(rep_base, "alpha"), badge.badge_svg(rep_fit, "alpha"))
        self.assertEqual(badge.badge_json(rep_base, "alpha"), badge.badge_json(rep_fit, "alpha"))

    def test_verify_checks_fit_and_allows_300_reports_without_fit(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            n = 25
            (d / "ids.txt").write_text("\n".join(str(i) for i in range(n)) + "\n", encoding="utf-8")
            (d / "b.toml").write_text(
                """config_version = 1
[bench]
name = "v31-verify"
inputs = "ids.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0

[grade]
profile = "strict"

[fields]
id = { type = "text", required = true }
title = { type = "text", required = true, weight = 2.0, critical = true }

[[scraper]]
name = "s1"
command = ["echo", "{inputs:file}"]
input_field = "id"
cost = { declared_per_1k = 0 }
""",
                encoding="utf-8",
            )
            cfg = config.load(d / "b.toml")
            runs = [
                {"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "row_count": n, "duration_s": 1.0, "cost": {"basis": None}},
                {"scraper": "s1", "repeat": 1, "input_index": None, "status": "ok", "row_count": n, "duration_s": 1.0, "cost": {"basis": None}},
            ]
            rows = [
                {"run": rep_i, "scraper": "s1", "repeat": rep_i, "input_index": i,
                 "row": {"id": str(i), "title": f"Post {i}"}}
                for rep_i in (0, 1) for i in range(n)
            ]
            rb = report.rows_bytes(rows)
            doc = {
                "versions": {"scrapeoff": "3.1.0", "falseok": "0.7.0", "python": "3.12"},
                "started_at": "2026-12-10T10:00:00Z", "finished_at": "2026-12-10T10:01:00Z",
                "config_fingerprint": cfg.fingerprint, "inputs_fingerprint": cfg.inputs_fingerprint,
                "budget_usd": 5.0, "spent_usd": 0.0, "interrupted": False, "runs": runs,
            }
            from scrapeoff.util import sha256_of
            rep = report.build(cfg, doc, rows, sha256_of(rb))
            out_dir = d / "out"
            report.write_all(rep, out_dir, rows_blob=rb)

            # 1. Valid 3.1.0 report verifies cleanly
            ch = verify.verify(out_dir / "report.json", online=False)
            self.assertEqual(ch.failed, [], ch.items)

            # 2. Tampering grade.fit is caught by verify
            tampered = copy.deepcopy(json.loads((out_dir / "report.json").read_text(encoding="utf-8")))
            tampered["scrapers"]["s1"]["grade"]["fit"]["realtime"]["letter"] = "A"
            ch_bad, _, _ = verify.verify_offline(tampered, out_dir)
            self.assertTrue(ch_bad.failed, ch_bad.items)

            # 3. A 3.0.0 report (versions.scrapeoff == "3.0.0", no grade.fit) still verifies
            rep_300 = copy.deepcopy(json.loads((out_dir / "report.json").read_text(encoding="utf-8")))
            rep_300["versions"]["scrapeoff"] = "3.0.0"
            rep_300["scrapers"]["s1"]["grade"].pop("fit", None)
            ch_300, _, _ = verify.verify_offline(rep_300, out_dir)
            self.assertEqual(ch_300.failed, [], ch_300.items)

    def test_version_is_310_in_cli_and_pyproject(self):
        proc = subprocess.run([sys.executable, "-m", "scrapeoff", "--version"], capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "scrapeoff 3.2.0")
        pyp = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyp["project"]["version"], "3.2.0")


if __name__ == "__main__":
    unittest.main()
