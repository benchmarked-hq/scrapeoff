"""Proof-first tests for scrapeoff check --min-fit and --profile (3.1.0)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scrapeoff.check import ProfileRequiredError, check


def _rep(*, letter="A", score=92.0, fit_s=("B", 82.0), fit_r=("C", 75.0), fit_k=("A", 94.0),
         profile=None, in_config_only=False, include_fit=True):
    g = {
        "letter": letter,
        "score": score,
        "identity": {"formula": 3},
        "reason": None if letter else "ungraded: too few inputs",
    }
    if include_fit:
        g["fit"] = {
            "strict": {"letter": fit_s[0], "score": fit_s[1], "caps": []},
            "realtime": {"letter": fit_r[0], "score": fit_r[1], "caps": []},
            "bulk": {"letter": fit_k[0], "score": fit_k[1], "caps": []},
        }
    rep = {
        "schema": 3,
        "complete": True,
        "bench": {"mode": "detail"},
        "config": {"config_version": 1},
        "scrapers": {"s1": {"grade": g, "coverage": {"value": 0.98}}},
    }
    if profile is not None:
        rep["config"]["grade"] = {"profile": profile}
        if not in_config_only:
            rep["grade"] = {"profile": profile}
    return rep


class CheckMinFitTests(unittest.TestCase):
    def test_no_profile_anywhere_raises_error_and_exits_2(self):
        rep = _rep(profile=None)
        with self.assertRaises(ProfileRequiredError):
            check(rep, min_fit="B")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "report.json"
            p.write_text(json.dumps(rep), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "scrapeoff", "check", str(p), "--min-fit", "B"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("profile", proc.stderr.lower())

    def test_uses_report_profile_and_cli_override(self):
        # Report has profile="strict", fit strict=B (82.0), realtime=C (75.0), bulk=A (94.0)
        rep = _rep(profile="strict")
        self.assertEqual(check(rep, min_fit="B"), [])
        probs = check(rep, min_fit="A")
        self.assertEqual(len(probs), 1)
        self.assertIn("strict", probs[0])
        self.assertIn("B", probs[0])

        # Also works when profile is only inside report.config.grade.profile
        rep_cfg = _rep(profile="strict", in_config_only=True)
        self.assertEqual(check(rep_cfg, min_fit="B"), [])
        self.assertEqual(len(check(rep_cfg, min_fit="A")), 1)

        # CLI --profile overrides report profile
        self.assertEqual(check(rep, min_fit="A", profile="bulk"), [])
        probs_rt = check(rep, min_fit="B", profile="realtime")
        self.assertEqual(len(probs_rt), 1)
        self.assertIn("realtime", probs_rt[0])

    def test_cli_exit_codes_0_and_1(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "report.json"
            p.write_text(json.dumps(_rep(profile="strict")), encoding="utf-8")
            # Pass: strict is B, min-fit B -> exit 0
            r0 = subprocess.run(
                [sys.executable, "-m", "scrapeoff", "check", str(p), "--min-fit", "B"],
                capture_output=True, text=True,
            )
            self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)

            # Fail: strict is B, min-fit A -> exit 1
            r1 = subprocess.run(
                [sys.executable, "-m", "scrapeoff", "check", str(p), "--min-fit", "A"],
                capture_output=True, text=True,
            )
            self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)
            self.assertIn("FAIL", r1.stdout)
            self.assertIn("strict", r1.stdout)

            # Override with --profile bulk (A) -> exit 0
            r2 = subprocess.run(
                [sys.executable, "-m", "scrapeoff", "check", str(p), "--min-fit", "A", "--profile", "bulk"],
                capture_output=True, text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)

    def test_without_min_fit_never_gates_on_fit(self):
        # strict is F, canonical is A; without --min-fit, --min-grade A still passes
        rep = _rep(letter="A", score=95.0, fit_s=("F", 40.0), profile="strict")
        self.assertEqual(check(rep, min_grade="A"), [])

    def test_ungraded_fit_and_allow_ungraded(self):
        rep_u = _rep(letter=None, score=95.0, fit_s=(None, 90.0), profile="strict")
        self.assertEqual(len(check(rep_u, min_fit="B")), 1)
        self.assertEqual(check(rep_u, min_fit="B", allow_ungraded=True), [])

        # Missing fit dict entirely (e.g. old 3.0.0 report)
        rep_old = _rep(letter="A", score=95.0, profile="strict", include_fit=False)
        self.assertEqual(len(check(rep_old, min_fit="B")), 1)
        self.assertEqual(check(rep_old, min_fit="B", allow_ungraded=True), [])

    def test_min_grade_and_min_fit_combined(self):
        # Canonical B, strict C -> checking --min-grade B --min-fit B fails only on fit
        rep = _rep(letter="B", score=85.0, fit_s=("C", 74.0), profile="strict")
        probs = check(rep, min_grade="B", min_fit="B")
        self.assertEqual(len(probs), 1)
        self.assertIn("fit strict", probs[0])


if __name__ == "__main__":
    unittest.main()
