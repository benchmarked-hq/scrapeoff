"""Proof-first tests for scrapeoff 3.1.0 config options:
- [fields] weight (default 1.0, bounded 0.25..4.0, else ConfigError)
- [fields] critical (default false)
- [grade] profile ("strict" | "realtime" | "bulk", optional; rejects custom/ci/unknown)
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scrapeoff import config


def _write_cfg(td: Path, extra_fields: str = "", extra_top: str = "") -> Path:
    (td / "in.txt").write_text("1\n2\n", encoding="utf-8")
    p = td / "scrapeoff.toml"
    p.write_text(
        f"""config_version = 1
[bench]
name = "t"
inputs = "in.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0

[fields]
id = {{ type = "text", required = true }}
price = {{ type = "money"{extra_fields} }}

{extra_top}

[[scraper]]
name = "s1"
command = ["echo", "{{input}}"]
""",
        encoding="utf-8",
    )
    return p


class V31ConfigTests(unittest.TestCase):
    def test_field_weight_and_critical_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config.load(_write_cfg(Path(td)))
            self.assertEqual(cfg.fields["price"].weight, 1.0)
            self.assertFalse(cfg.fields["price"].critical)
            self.assertIsNone(cfg.grade.profile)

    def test_field_weight_valid_bounds_and_int(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for w in (0.25, 0.5, 1, 2.5, 4, 4.0):
                cfg = config.load(_write_cfg(d, extra_fields=f", weight = {w}"))
                self.assertAlmostEqual(cfg.fields["price"].weight, float(w), places=6)

    def test_field_weight_out_of_bounds_and_bad_type(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for bad in ("0.24", "0.0", "-1.0", "4.01", "10", "nan", "inf", "true", '"2.0"'):
                with self.assertRaises(config.ConfigError, msg=f"weight={bad} should fail"):
                    config.load(_write_cfg(d, extra_fields=f", weight = {bad}"))

    def test_field_critical_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = config.load(_write_cfg(d, extra_fields=", critical = true"))
            self.assertTrue(cfg.fields["price"].critical)
            cfg_f = config.load(_write_cfg(d, extra_fields=", critical = false"))
            self.assertFalse(cfg_f.fields["price"].critical)
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_fields=', critical = "yes"'))

    def test_grade_profile_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for prof in ("strict", "realtime", "bulk"):
                cfg = config.load(_write_cfg(d, extra_top=f'[grade]\nprofile = "{prof}"\n'))
                self.assertEqual(cfg.grade.profile, prof)
                self.assertEqual(cfg.grade.formula, 3)
            # Out-of-scope or unknown profiles must be rejected
            for bad in ('"custom"', '"ci"', '"none"', '"fast"', '123', 'true'):
                with self.assertRaises(config.ConfigError, msg=f"profile={bad} should fail"):
                    config.load(_write_cfg(d, extra_top=f"[grade]\nprofile = {bad}\n"))
            # [profile.custom] is explicitly out of scope
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_top="[profile.custom]\ncoverage_power = 2.5\n"))


if __name__ == "__main__":
    unittest.main()
