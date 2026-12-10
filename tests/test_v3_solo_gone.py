"""A scraper alone cannot hide its misses as "deleted": over 20% gone with one scraper caps the grade at C."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRAPER = """import json,sys
for i in sys.argv[1].split():
    n=int(i)
    print(json.dumps({"id":i,"deleted":True} if n>NGOOD else {"id":i,"title":"post "+i,"deleted":False}))
"""
TOML = """config_version = 1
[bench]
name = "solo gone"
inputs = "ids.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0
gone_when = [{ field = "deleted", equals = true }]
[fields]
id = { type = "text", required = true }
title = { type = "text", required = true }
[[scraper]]
name = "solo"
command = ["%s", "s.py", "{inputs:lines}"]
input_field = "id"
"""


def run(n_inputs: int, n_good: int) -> dict:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d)
        (p / "ids.txt").write_text("\n".join(str(i) for i in range(1, n_inputs + 1)) + "\n")
        (p / "s.py").write_text(SCRAPER.replace("NGOOD", str(n_good)))
        (p / "b.toml").write_text(TOML % sys.executable)
        subprocess.run([sys.executable, "-m", "scrapeoff", "run", "b.toml", "--out", "o"], cwd=d, capture_output=True, check=False)
        return json.loads((p / "o" / "report.json").read_text())["scrapers"]["solo"]["grade"]


class SoloGone(unittest.TestCase):
    def test_many_gone_alone_capped_at_c(self):
        g = run(100, 60)  # 40% gone, the 60 left are perfect
        self.assertEqual(g["letter"], "C")
        self.assertTrue(any("nobody to confirm" in c for c in g["caps"]))

    def test_few_gone_alone_not_capped(self):
        g = run(100, 90)  # 10% gone: under the limit
        self.assertEqual(g["letter"], "A")
        self.assertFalse(any("nobody to confirm" in c for c in g["caps"]))


if __name__ == "__main__":
    unittest.main()


class Calibration(unittest.TestCase):
    """Calibration on real runs (10 Dec): list-mode row turnover is not instability; one failed run in 50 is not a C."""

    def test_list_mode_row_turnover_not_graded(self):
        from scrapeoff.grade import grade
        m = {"coverage": {"value": 1.0}, "yield": {"value": 1.0}, "rows": {"returned": 100, "linked": 100, "good": 100,
             "duplicates": 0, "fake": 0, "error_rows": 0}, "good_rows": {"value": 1.0}, "fields_filled": {"value": 1.0}, "fields": {}}
        stab = {"runs_ok": {"value": 1.0}, "values_same": {"value": 1.0}, "value": 1.0, "same_rows_between_repeats": 0.84}
        g = grade(m, stab, inputs=200, repeats=2, complete=True, falseok={"version": "x"})
        self.assertEqual(g["letter"], "A", g)

    def test_one_failed_run_in_fifty_not_capped(self):
        from scrapeoff.grade import grade
        m = {"coverage": {"value": 0.98}, "rows": {"returned": 49, "linked": 49, "good": 49, "duplicates": 0, "fake": 0,
             "error_rows": 0}, "good_rows": {"value": 1.0}, "fields_filled": {"value": 1.0}, "fields": {}}
        stab = {"runs_ok": {"value": 0.98}, "values_same": {"value": 1.0}, "value": 1.0, "same_rows_between_repeats": 1.0}
        g = grade(m, stab, inputs=200, repeats=2, complete=True, falseok={"version": "x"})
        self.assertFalse(any("failed runs" in c for c in g["caps"]), g["caps"])
