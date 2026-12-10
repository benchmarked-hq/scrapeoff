"""Proof-first tests for scrapeoff 3.0 config options & field `nonzero = true`."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scrapeoff import config, fields, measure


def _write_cfg(td: Path, extra_bench: str = "", extra_fields: str = "", extra_top: str = "") -> Path:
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
{extra_bench}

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


class V3ConfigAndNonzeroTests(unittest.TestCase):
    def test_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config.load(_write_cfg(Path(td)))
            self.assertEqual(cfg.grade.formula, 3)
            self.assertEqual(cfg.bench.speed_class, "none")
            self.assertEqual(cfg.bench.gone_when, [])
            self.assertFalse(cfg.fields["price"].nonzero)

    def test_grade_formula_2_and_3_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg2 = config.load(_write_cfg(d, extra_top="[grade]\nformula = 2\n"))
            self.assertEqual(cfg2.grade.formula, 2)
            cfg3 = config.load(_write_cfg(d, extra_top="[grade]\nformula = 3\n"))
            self.assertEqual(cfg3.grade.formula, 3)
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_top="[grade]\nformula = 1\n"))
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_top="[grade]\nunknown_opt = \"strict\"\n"))

    def test_speed_class_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for sc in ("api", "http", "browser", "search", "none"):
                cfg = config.load(_write_cfg(d, extra_bench=f'speed_class = "{sc}"'))
                self.assertEqual(cfg.bench.speed_class, sc)
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_bench='speed_class = "turbo"'))

    def test_gone_when_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = config.load(
                _write_cfg(
                    d,
                    extra_bench='gone_when = [{field = "deleted", equals = true}, {field = "dead", equals = true}]',
                )
            )
            self.assertEqual(
                cfg.bench.gone_when,
                [{"field": "deleted", "equals": True}, {"field": "dead", "equals": True}],
            )
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_bench='gone_when = [{field = "deleted"}]'))
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_bench='gone_when = [{field = "", equals = true}]'))
            with self.assertRaises(config.ConfigError):
                config.load(_write_cfg(d, extra_bench='gone_when = "deleted == true"'))

    def test_nonzero_field_option_default_false_and_true(self):
        sp_default = config.FieldSpec("price", "money")
        sp_nz = config.FieldSpec("price", "money", nonzero=True)
        sp_num_nz = config.FieldSpec("qty", "number", nonzero=True)

        # Default: 0 stays valid
        for val in (0, 0.0, "0", "0.00", "$0", "$0.00"):
            self.assertEqual(fields.check(val, sp_default), (True, "ok"), val)
            self.assertEqual(fields.compile_checker(sp_default)(val), (True, "ok"), val)

        # nonzero=True: 0 fails with reason "nonzero"; positive/negative pass
        for val in (0, 0.0, -0.0, "0", "0.00", "$0", "$0.00"):
            self.assertEqual(fields.check(val, sp_nz), (False, "nonzero"), val)
            self.assertEqual(fields.compile_checker(sp_nz)(val), (False, "nonzero"), val)
        for val in (0.01, 10, "$19.99", -5):
            self.assertEqual(fields.check(val, sp_nz), (True, "ok"), val)
            self.assertEqual(fields.compile_checker(sp_nz)(val), (True, "ok"), val)

        self.assertEqual(fields.check(0, sp_num_nz), (False, "nonzero"))
        self.assertEqual(fields.check(0.0, sp_num_nz), (False, "nonzero"))
        self.assertEqual(fields.check("0", sp_num_nz), (False, "nonzero"))
        self.assertEqual(fields.check(5, sp_num_nz), (True, "ok"))

        with tempfile.TemporaryDirectory() as td:
            cfg = config.load(_write_cfg(Path(td), extra_fields=", nonzero = true"))
            self.assertTrue(cfg.fields["price"].nonzero)
            # Engine also enforces nonzero identically
            runs = [{"scraper": "s1", "repeat": 0, "input_index": 0, "status": "ok", "duration_s": 0.1, "cost": {"basis": None}},
                    {"scraper": "s1", "repeat": 0, "input_index": 1, "status": "ok", "duration_s": 0.1, "cost": {"basis": None}}]
            rows = [
                {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0, "row": {"id": "1", "price": "$0.00"}},
                {"run": 1, "scraper": "s1", "repeat": 0, "input_index": 1, "row": {"id": "2", "price": "$9.99"}},
            ]
            m = measure.evaluate(cfg, {"runs": runs}, rows)
            pf = m["scrapers"]["s1"]["fields"]["price"]
            self.assertEqual(pf["numerator"], 1)
            self.assertEqual(pf["denominator"], 2)
            self.assertEqual(pf["failures"].get("nonzero"), 1)


if __name__ == "__main__":
    unittest.main()
