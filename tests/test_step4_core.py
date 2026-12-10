"""Step 4 core: report.json from `run`, `report` rebuild, `check`, `verify` (offline), secrets, unknown keys."""
import contextlib
import copy
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scrapeoff.check import check
from scrapeoff.cli import main
from scrapeoff.report import redact
from scrapeoff.verify import verify

PY = sys.executable
N = 22

TOML = f"""
config_version = 1
[bench]
name = "two scripts"
inputs = "in.txt"
mode = "detail"
key = "id"
repeats = 2
repeat_delay_s = 0
timeout_s = 30
[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}
price = {{ type = "money" }}
[[scraper]]
name = "good"
command = ["{PY}", "s.py", "good", "{{inputs:lines}}"]
input_field = "id"
cost = {{ declared_per_1k = 2.0 }}
[[scraper]]
name = "weak"
command = ["{PY}", "s.py", "weak", "{{inputs:lines}}"]
input_field = "id"
env_note = {{ api_key = "should-not-show" }}
"""

SCRIPT = """
import json, sys
mode, ids = sys.argv[1], sys.argv[2].split("\\n")
out = []
for n, i in enumerate(ids):
    if mode == "weak" and n % 3 == 0:
        continue
    out.append({"id": i, "title": f"Item {i}", "price": f"${10 + n}.99" if mode == "good" or n % 2 else "N/A"})
print(json.dumps(out))
"""


def quiet(argv):
    err, out = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


@mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""})  # every test method too: `report` rebuilds read the environment
class Step4Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.d = Path(cls.tmp.name)
        (d / "in.txt").write_text("\n".join(f"id{i}" for i in range(N)))
        (d / "s.py").write_text(SCRIPT)
        (d / "c.toml").write_text(TOML.replace('env_note = { api_key = "should-not-show" }\n', ""))
        # outside GitHub Actions on purpose: there 2.0 labels command scrapers "ci-attested" (tested in test_v2_c3_stats_check)
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}):
            cls.code, _, cls.err = quiet(["run", str(d / "c.toml"), "--out", str(d / "out")])
        cls.rep = json.loads((d / "out" / "report.json").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_run_writes_everything(self):
        self.assertEqual(self.code, 0, self.err)
        names = {p.name for p in (self.d / "out").iterdir()}
        for f in ("report.json", "inputs.jsonl.gz", "report.html", "report.md", "rows.jsonl.gz", "badge-good.svg", "badge-weak.json"):
            self.assertIn(f, names)
        self.assertNotIn("runs.json", names)
        r = self.rep
        self.assertEqual(r["schema"], 3)  # Schema 3 in scrapeoff 3.0.0 (additive over Schema 2)
        self.assertTrue(r["complete"])
        self.assertEqual(r["scrapers"]["good"]["grade"]["letter"], "A")
        self.assertEqual(r["scrapers"]["good"]["label"], "self-reported")
        self.assertEqual(r["scrapers"]["good"]["cost"]["basis"], "declared")
        self.assertLess(r["scrapers"]["weak"]["coverage"]["value"], 0.7)
        inp_rows = [json.loads(l) for l in gzip.decompress((self.d / "out" / "inputs.jsonl.gz").read_bytes()).decode().splitlines() if l]
        missed = [i for i in inp_rows if i["scrapers"]["weak"]["state"] == "missed"]
        self.assertEqual(len(missed), len(range(0, N, 3)))
        self.assertEqual(len(r["runs"]), 4)
        self.assertTrue(all(x["rows_fingerprint"].startswith("sha256:") for x in r["runs"]))

    def _copy(self, rep=None, rows=None, inputs_gz=None):
        t = Path(tempfile.mkdtemp(dir=self.d))
        (t / "report.json").write_text(json.dumps(rep if rep is not None else self.rep))
        (t / "rows.jsonl.gz").write_bytes(rows if rows is not None else (self.d / "out" / "rows.jsonl.gz").read_bytes())
        src_inp = self.d / "out" / "inputs.jsonl.gz"
        if inputs_gz is not None:
            (t / "inputs.jsonl.gz").write_bytes(inputs_gz)
        elif src_inp.exists():
            (t / "inputs.jsonl.gz").write_bytes(src_inp.read_bytes())
        return t / "report.json"

    def test_verify_accepts_and_rejects(self):
        ch = verify(self.d / "out" / "report.json", online=False)
        self.assertEqual(ch.failed, [], ch.items)
        tamper = [
            lambda r: r["scrapers"]["weak"]["coverage"].__setitem__("value", 0.99),
            lambda r: r["scrapers"]["weak"]["grade"].__setitem__("letter", "A"),
            lambda r: r["scrapers"]["good"]["cost"].__setitem__("usd", 0.0),
            lambda r: r["scrapers"]["good"]["fields"]["price"].__setitem__("numerator", 40),
            lambda r: r["disagreement"]["fields"]["title"].__setitem__("compared", 3),
            lambda r: r["runs"][1].__setitem__("row_count", 1),
            lambda r: r["money"].__setitem__("spent_usd", 0.5),
            lambda r: r["inputs"].__setitem__("file_fingerprint", "sha256:0000"),
        ]
        for i, t in enumerate(tamper):
            rep = copy.deepcopy(self.rep)
            t(rep)
            self.assertTrue(verify(self._copy(rep), online=False).failed, f"tamper {i} not caught")
        lines = gzip.decompress((self.d / "out" / "rows.jsonl.gz").read_bytes()).decode().splitlines()
        row = json.loads(lines[3])
        row["row"]["price"] = "$1.00"
        lines[3] = json.dumps(row)
        self.assertTrue(verify(self._copy(rows=gzip.compress("\n".join(lines).encode(), mtime=0)), online=False).failed)

    def test_unknown_keys_pass(self):
        rep = copy.deepcopy(self.rep)
        rep["from_the_future"] = {"x": 1}
        rep["scrapers"]["good"]["new_measure"] = 3
        rep["runs"][0]["new_run_key"] = "y"
        rep["disagreement"]["fields"]["title"]["new_key"] = 1
        rep["scrapers"]["good"]["grade"]["new_grade_key"] = True
        self.assertEqual(verify(self._copy(rep), online=False).failed, [])
        self.assertEqual(check(rep, "F"), [])

    def test_check(self):
        self.assertEqual(check(self.rep, "D", scrapers=["good"]), [])
        self.assertTrue(check(self.rep, "A"))          # weak is below A
        base = copy.deepcopy(self.rep)
        base["scrapers"]["weak"]["grade"].update(letter="A", score=95.0)
        probs = check(self.rep, None, base)
        self.assertTrue(any("fell" in p for p in probs))
        self.assertEqual(check(self.rep, None, self.rep), [])
        ung = copy.deepcopy(self.rep)
        ung["scrapers"]["good"]["grade"].update(letter=None, reason="ungraded: 3 inputs")
        self.assertTrue(check(ung, "C", scrapers=["good"]))
        self.assertEqual(check(ung, "C", scrapers=["good"], allow_ungraded=True), [])
        rp = self.d / "out" / "report.json"
        self.assertEqual(quiet(["check", str(rp), "--min-grade", "F", "--baseline", str(self.d / "none.json")])[0], 0)
        self.assertEqual(quiet(["check", str(rp), "--min-grade", "A"])[0], 1)
        self.assertEqual(quiet(["check", str(self.d / "in.txt")])[0], 2)

    def test_rebuild_same_measures(self):
        out2 = self.d / "out2"
        out2.mkdir()
        for f in ("report.json", "rows.jsonl.gz"):
            (out2 / f).write_bytes((self.d / "out" / f).read_bytes())
        code, _, err = quiet(["report", str(self.d / "c.toml"), str(out2)])
        self.assertEqual(code, 0, err)
        new = json.loads((out2 / "report.json").read_text())
        self.assertEqual(new["scrapers"], self.rep["scrapers"])
        self.assertFalse(new["config_changed_since_run"])

    def test_secret_refused(self):
        d = Path(tempfile.mkdtemp(dir=self.d))
        for f in ("in.txt", "s.py"):
            (d / f).write_bytes((self.d / f).read_bytes())
        secret = "sk_live_abcdefghijklmnop"
        (d / "c.toml").write_text(TOML.replace("should-not-show", secret).replace(
            'env_note = { api_key = "' + secret + '" }\n', "") .replace('name = "two scripts"', f'name = "two {secret}"'))
        with mock.patch.dict(os.environ, {"MY_API_TOKEN": secret}):
            code, _, err = quiet(["run", str(d / "c.toml"), "--out", str(d / "out")])
        self.assertEqual(code, 3, err)
        self.assertFalse((d / "out" / "report.json").exists())

    def test_redact(self):
        cfg, n = redact({"scraper": [{"input": {"apiKey": "x1", "token": "t", "query": "q", "headers": {"Cookie": "c"}}}]})
        self.assertEqual(n, 3)
        self.assertEqual(cfg["scraper"][0]["input"]["query"], "q")
        self.assertNotIn("x1", json.dumps(cfg))


if __name__ == "__main__":
    unittest.main()


class PerInputLinkCheck(unittest.TestCase):
    def test_row_naming_another_input_is_not_linked(self):
        from scrapeoff.config import Input
        from scrapeoff.link import Linker
        lk = Linker([Input("com.whatsapp"), Input("org.mozilla.firefox")])
        got = lk.link([{"app_id": "com.facebook.lite"}, {"app_id": "com.whatsapp"}, {"title": "no id"},
                       {"app_id": "org.mozilla.firefox"}], "app_id", run_input=0)
        self.assertEqual([(g.input_index, g.method) for g in got],
                         [(None, "other_input"), (0, "run_checked"), (0, "run"), (None, "other_input")])
        self.assertEqual(lk.link([{"app_id": "x"}], None, run_input=1)[0].input_index, 1)
