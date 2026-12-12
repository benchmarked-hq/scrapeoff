"""The required-field fill-rate cap names the worst required field and its fill rate (lowest: <field> <pct>%)."""
from __future__ import annotations

import unittest

from scrapeoff import measure
from scrapeoff.grade import grade

from test_v3_grade import FALSEOK, _mk_m, _mk_stab
from test_v3_pipeline import _mk_cfg

OLD_C = "required field fill rate under 90% over linked rows: at most C"
OLD_F = "required field fill rate under 75% over linked rows: F"


def _req_caps(g):
    return [c for c in g["caps"] if c.startswith("required field fill rate")]


class CapNamesFieldTests(unittest.TestCase):
    def _grade(self, m):
        return grade(m, _mk_stab(), inputs=1000, repeats=2, complete=True, falseok=FALSEOK)

    def test_under_90_names_field(self):
        m = _mk_m(req_min_linked=0.82)
        m["required_min_linked_field"] = "salary"
        g = self._grade(m)
        self.assertEqual(_req_caps(g), [OLD_C + " (lowest: salary 82%)"])
        self.assertEqual(g["letter"], "C")
        for prof in ("strict", "realtime", "bulk"):
            self.assertIn(OLD_C + " (lowest: salary 82%)", g["fit"][prof]["caps"])

    def test_under_75_names_field(self):
        m = _mk_m(req_min_linked=0.6)
        m["required_min_linked_field"] = "salary"
        g = self._grade(m)
        self.assertEqual(_req_caps(g), [OLD_F + " (lowest: salary 60%)"])
        self.assertEqual(g["letter"], "F")

    def test_no_key_keeps_old_text(self):
        self.assertEqual(_req_caps(self._grade(_mk_m(req_min_linked=0.82))), [OLD_C])
        self.assertEqual(_req_caps(self._grade(_mk_m(req_min_linked=0.6))), [OLD_F])

    def test_end_to_end_worst_required_field(self):
        n = 100
        cfg = _mk_cfg(n_inputs=n, repeats=2, fields_raw={
            "id": {"type": "text", "required": True},
            "f1": {"type": "text", "required": True},
            "f2": {"type": "text", "required": True},
            "f3": {"type": "text"},
        })
        runs, rows = [], []
        for rep in range(2):
            runs.append({"scraper": "s1", "repeat": rep, "status": "ok", "duration_s": 10.0, "cost": {"basis": None}})
            for i in range(n):
                row = {"id": str(i), "f1": f"a{i}" if i >= 12 else None, "f2": f"b{i}" if i < 82 else None,
                       "f3": f"c{i}"}
                rows.append({"run": rep, "scraper": "s1", "repeat": rep, "input_index": i, "row": row})
        sm = measure.evaluate(cfg, {"runs": runs}, rows)["scrapers"]["s1"]
        self.assertEqual(_req_caps(sm["grade"]), [OLD_C + " (lowest: f2 82%)"])
        self.assertNotIn("required_min_linked_field", sm)  # internal, popped like required_min_linked


if __name__ == "__main__":
    unittest.main()
