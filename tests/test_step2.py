import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from scrapeoff.bench import run_bench
from scrapeoff.config import FieldSpec, load
from scrapeoff.fields import check, currency_of, is_filler, parse_date, parse_number
from scrapeoff.measure import measure_all
from scrapeoff.runners.command import CommandRunner, parse_output

PY = sys.executable


class FieldTests(unittest.TestCase):
    def test_numbers(self):
        cases = {"1,299.00": 1299.0, "1299": 1299.0, "1.299,00": 1299.0, "12,5": 12.5, "$ 1 299": 1299.0,
                 "USD 81,500 - 101,900": 81500.0, "1,299,000": 1299000.0, 7: 7.0, "abc": None, True: None,
                 float("nan"): None}
        for v, want in cases.items():
            with self.subTest(v=v):
                self.assertEqual(parse_number(v), want)

    def test_filler_and_types(self):
        for v in [None, "", " N/A ", "-", "null", "Unknown", [], {}]:
            self.assertTrue(is_filler(v), v)
        # Schema 2 (docs/v2-schema2.md #8): money 0 is valid (free items/apps), not filler
        self.assertFalse(is_filler(0, money=True))
        self.assertFalse(is_filler(0))
        self.assertEqual(check("0", FieldSpec("p", "money")), (True, "ok"))
        self.assertEqual(check("4.6", FieldSpec("r", "number", min=0, max=5)), (True, "ok"))
        self.assertEqual(check(7, FieldSpec("r", "number", min=0, max=5)), (False, "type"))
        self.assertEqual(check("ftp://x.com", FieldSpec("u", "url"))[0], False)
        self.assertEqual(check("https://x.com/a", FieldSpec("u", "url"))[0], True)
        self.assertEqual(check("Oct 18, 2010", FieldSpec("d", "date"))[0], True)
        self.assertEqual(check(1796051853583, FieldSpec("d", "date"))[0], True)
        self.assertEqual(check("yesterday", FieldSpec("d", "date"))[0], False)
        self.assertEqual(check("B", FieldSpec("e", "enum", values=["a", "b"]))[0], True)
        self.assertEqual(check("B0012", FieldSpec("x", "regex", pattern=r"B\d{4}"))[0], True)
        self.assertEqual(check("", FieldSpec("t")), (False, "filler"))
        self.assertEqual(check(None, FieldSpec("t")), (False, "missing"))
        self.assertEqual(currency_of("USD 1,299"), "USD")
        self.assertEqual(currency_of("€ 12,50"), "EUR")
        self.assertIsNotNone(parse_date("2026-11-30T15:17:33.583Z"))


def script(tmp, body):
    p = Path(tmp) / "s.py"
    p.write_text(textwrap.dedent(body))
    return p


class Spec:
    def __init__(self, **kw):
        self.name, self.declared_per_1k, self.rows, self.output_file = "S", None, None, None
        self.__dict__.update(kw)


class CommandTests(unittest.TestCase):
    def run_cmd(self, body, timeout=10, **kw):
        with tempfile.TemporaryDirectory() as t:
            p = script(t, body)
            return CommandRunner(Path(t), **{k: v for k, v in kw.items() if k == "max_output"}).run(
                Spec(**{k: v for k, v in kw.items() if k != "max_output"}), [PY, str(p), "x"], timeout, 0)

    def test_json_and_jsonl(self):
        r = self.run_cmd('import json; print(json.dumps({"data": {"items": [{"a": 1}, {"a": 2}]}}))', rows="data.items")
        self.assertEqual((r.status, r.rows), ("ok", [{"a": 1}, {"a": 2}]))
        r = self.run_cmd('print(\'{"a": 1}\'); print("junk"); print(\'{"a": 2}\')')
        self.assertEqual((r.status, len(r.rows)), ("ok", 2))
        self.assertIn("1 line", r.error)

    def test_failures(self):
        r = self.run_cmd('import sys; print("[]"); sys.stderr.write("boom"); sys.exit(3)')
        self.assertEqual(r.status, "failed")
        self.assertIn("exit code 3: boom", r.error)
        r = self.run_cmd('raise RuntimeError("HTTP Error 503: Service Unavailable " + "x" * 600)')
        self.assertTrue(r.error.startswith("exit code 1: RuntimeError: HTTP Error 503"), r.error[:80])  # traceback's last line first
        r = self.run_cmd('print("not json")')
        self.assertEqual(r.status, "failed")
        with tempfile.TemporaryDirectory() as t:
            r = CommandRunner(Path(t)).run(Spec(), ["/no/such/program"], 5, 0)
        self.assertEqual(r.status, "failed")

    def test_timeout_kills_children(self):
        t0 = time.monotonic()
        r = self.run_cmd('''
            import subprocess, sys, time
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            time.sleep(60)
        ''', timeout=1.5)
        self.assertEqual(r.status, "timeout")
        self.assertLess(time.monotonic() - t0, 10)

    def test_output_cap(self):
        r = self.run_cmd('import sys\nwhile True: sys.stdout.write("x" * 65536)', max_output=1024 * 1024)
        self.assertEqual(r.status, "failed")
        self.assertIn("output over", r.error)

    def test_parse(self):
        self.assertEqual(parse_output("  "), ([], "no output"))
        self.assertEqual(parse_output('[{"a":1}]')[0], [{"a": 1}])


TOML = """
config_version = 1
[bench]
name = "t"
inputs = "in.txt"
mode = "{mode}"
key = "id"
repeats = 1
repeat_delay_s = 0
[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}
price = {{ type = "money" }}
[[scraper]]
name = "S"
command = ["{py}", "s.py", "{{inputs:lines}}"]
input_field = "id"
cost = {{ declared_per_1k = 2.0 }}
"""


class MeasureTests(unittest.TestCase):
    def bench(self, mode, body, inputs):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "in.txt").write_text("\n".join(inputs))
            (d / "c.toml").write_text(TOML.format(mode=mode, py=PY))
            script(t, body)
            cfg = load(d / "c.toml")
            res = run_bench(cfg, 1.0, command_runner=CommandRunner(d), log=lambda m: None)
            runs = [r.to_json() for r in res.runs]
            rows = [{"run": i, "scraper": r.scraper, "repeat": r.repeat, "input_index": l.input_index,
                     "link": l.method, "row": l.row} for i, r in enumerate(res.runs) for l in res.linked[i]]
            return measure_all(cfg, runs, rows)["scrapers"]["S"]

    def test_detail(self):
        inputs = [f"id{i}" for i in range(12)]
        body = '''
            import json, sys
            ids = sys.argv[1].splitlines()
            rows = []
            for i, x in enumerate(ids):
                if i == 0: continue                                            # missing input
                if i == 1: rows.append({"id": x, "title": "Access Denied"}); continue   # block page
                if i == 2: rows.append({"id": x, "title": "N/A", "price": 3}); continue  # filler in required
                if i in (3, 4, 5): rows.append({"id": x, "title": "Same title"}); continue  # repeated title
                rows.append({"id": x, "title": "Product " + x, "price": "0" if i == 6 else 9.5})
            rows.append(dict(rows[-1]))                                         # duplicate key
            rows.append({"id": "stranger", "title": "who am I"})                # not linked
            print(json.dumps(rows))
        '''
        m = self.bench("detail", body, inputs)
        self.assertEqual(m["rows"]["returned"], 13)
        self.assertEqual(m["rows"]["duplicates"], 1)
        self.assertEqual(m["rows"]["linked"], 12)
        self.assertEqual(m["coverage"]["numerator"], 6)        # id6..id11
        self.assertEqual(m["fake_rows"]["by_reason"].get("block_text"), 1)
        self.assertEqual(m["fake_rows"]["by_reason"].get("repeated_title"), 3)
        self.assertEqual(m["fields"]["title"]["failures"].get("filler"), 1)
        # Schema 2 (docs/v2-schema2.md #8, #3): money "0" is valid (6/6) and declared cost counts attempted inputs (12)
        self.assertEqual(m["fields"]["price"]["numerator"], 6)
        self.assertEqual(m["fields"]["price"]["denominator"], 6)   # resolved inputs only (coverage punishes the rest)
        self.assertEqual(m["cost"]["basis"], "declared")
        self.assertEqual(m["cost"]["usd"], round(2.0 * 12 / 1000, 6))
        self.assertFalse(m["verifiable"])

    def test_list_mode_titles_may_repeat(self):
        inputs = ["nurse", "teacher"]
        body = '''
            import json, sys
            rows = [{"id": f"{q}-{i}", "q": q, "title": "Registered Nurse"} for q in sys.argv[1].splitlines() for i in range(10)]
            print(json.dumps(rows))
        '''
        with tempfile.TemporaryDirectory():
            m = self.bench("list", body.replace('"q": q', '"id2": q'), inputs)
        # ids "nurse-0" are not inputs -> unlinked; check only that repeated short titles are not fake in list mode
        self.assertEqual(m["fake_rows"]["numerator"], 0)


if __name__ == "__main__":
    unittest.main()
