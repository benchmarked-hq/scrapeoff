"""2.0 grades with formula 2: a 0.1.x report (schema 1 / formula 1) gets a clear 'use scrapeoff<2' message from verify,
never a list of mismatches that reads like tampering; a tampered schema-2 report still fails as before."""
import json, shutil, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scrapeoff import verify, grade  # noqa: E402
import test_step4_core as s4  # noqa: E402


class Formula2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s4.Step4Core.setUpClass()
        cls.src = s4.Step4Core.d / "out"

    @classmethod
    def tearDownClass(cls):
        s4.Step4Core.tearDownClass()

    def _copy(self, mutate):
        d = Path(tempfile.mkdtemp())
        for f in ("rows.jsonl.gz", "inputs.jsonl.gz"):
            shutil.copy(self.src / f, d / f)
        rep = json.loads((self.src / "report.json").read_text())
        mutate(rep)
        (d / "report.json").write_text(json.dumps(rep))
        return d / "report.json"

    def test_formula_is_2(self):
        # Pinned in 3.0.0: formula 3 is now default; formula 2 stays selectable via --formula 2
        self.assertEqual(grade.FORMULA, 3)
        rep = json.loads((self.src / "report.json").read_text())
        for s in rep["scrapers"].values():
            self.assertEqual(s["grade"]["identity"]["formula"], 3)

    def test_old_formula_report_gets_clear_message(self):
        def old(r):
            r["schema"] = 1
            for s in r["scrapers"].values():
                s["grade"]["identity"]["formula"] = 1
        ch = verify.verify(self._copy(old), online=False)
        fails = [c for c in ch.failed if c["check"] == "measures and grade"]
        self.assertEqual(len(fails), 1)
        self.assertIn("scrapeoff<2", fails[0]["detail"])
        self.assertNotIn(".coverage", fails[0]["detail"])

    def test_untouched_report_still_identical(self):
        ch = verify.verify(self._copy(lambda r: None), online=False)
        self.assertEqual(ch.failed, [], ch.items)


if __name__ == "__main__":
    unittest.main()
