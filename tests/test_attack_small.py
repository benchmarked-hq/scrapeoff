"""Launch condition 7, the fast part: broken configs, scraper outputs and reports end in a clean message and exit code,
never a traceback; secrets stay out of every output; a second Ctrl-C cannot lose the partial report.
The full attack (>= 5,000 cases, hangs, Ctrl-C on a real process) is the probe in .tmp/atac/atac.py."""
import contextlib
import gzip
import io
import json
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scrapeoff.bench import BenchResult
from scrapeoff.cli import main

PY = sys.executable
SECRET = "sk-fake-attack-small-0123456789"

GEN = r'''
import json, os, sys, time
mode, ids = sys.argv[1], [x for x in sys.argv[2].split("\n") if x]
if mode == "ok":
    print(json.dumps([{"id": i, "title": "T " + i} for i in ids]))
elif mode == "deep":
    print("[" * 100000 + "]" * 100000)
elif mode == "bigint":
    print('[{"id": "id0", "title": %s}]' % ("9" * 5000))
elif mode == "surrogate":
    print("[" + ",".join('{"id": "%s", "title": "a\\ud800b"}' % i for i in ids) + "]")
elif mode == "secret_rows":
    print(json.dumps([{"id": i, "title": os.environ["FAKE_API_TOKEN"]} for i in ids]))
elif mode == "secret_stderr":
    sys.stderr.write("bad key " + os.environ["FAKE_API_TOKEN"])
    sys.exit(1)
elif mode == "orphan":
    if os.fork() == 0:
        time.sleep(3600)
        os._exit(0)
    print(json.dumps([{"id": i, "title": "T"} for i in ids]))
    sys.stdout.flush()
    os._exit(0)
'''


def toml(mode="ok", extra_bench="", extra_scraper="", inputs="in.txt"):
    return f"""config_version = 1
[bench]
name = "atk"
inputs = "{inputs}"
key = "id"
repeats = 1
repeat_delay_s = 0
timeout_s = 10
{extra_bench}
[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text" }}
[[scraper]]
name = "g"
command = ["{PY}", "gen.py", "{mode}", "{{inputs:lines}}"]
input_field = "id"
{extra_scraper}
"""


def call(argv):
    """main() in-process; any exception escaping it fails the test (that is the crash this file guards against)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(argv)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


class AttackSmall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / "gen.py").write_text(GEN)
        (self.d / "in.txt").write_text("id0\nid1\nid2")
        env = mock.patch.dict(os.environ, {"FAKE_API_TOKEN": SECRET})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("APIFY_TOKEN", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cfg(self, text, raw=None, out="out"):
        p = self.d / "c.toml"
        p.write_bytes(raw) if raw is not None else p.write_text(text)
        return call(["run", str(p), "--out", str(self.d / out)])

    def no_secret_anywhere(self, out, err):
        self.assertNotIn(SECRET, out + err)
        o = self.d / "out"
        for f in (o.rglob("*") if o.exists() else []):
            data = f.read_bytes()
            if f.suffix == ".gz":
                data = gzip.decompress(data)
            self.assertNotIn(SECRET.encode(), data, f.name)

    # -- config and inputs: exit 2 with a message
    def test_bad_configs_exit_2(self):
        cases = {
            "binary toml": (None, bytes(range(256))),
            "deep toml": (None, b"a = " + b"[" * 10000 + b"]" * 10000),
            "delay nan": (toml(extra_bench="").replace("repeat_delay_s = 0", "repeat_delay_s = nan"), None),
            "delay inf": (toml().replace("repeat_delay_s = 0", "repeat_delay_s = inf"), None),
            "delay huge": (toml().replace("repeat_delay_s = 0", "repeat_delay_s = 1e300"), None),
            "inputs NUL": (toml(inputs="a\\u0000b"), None),
            "inputs dir": (toml(inputs="."), None),
            "inputs empty path": (toml(inputs=""), None),
            "inputs long name": (toml(inputs="x" * 5000), None),
            "output_file NUL": (toml(extra_scraper='output_file = "a\\u0000b"'), None),
            "apify without token": (toml() + '[[scraper]]\nname = "ap"\napify = "a/b"\ninput = { q = "{input}" }\n', None),
            "secret in a config value": (toml().replace('name = "atk"', f'name = "atk"\nmode = "{SECRET}"'), None),
        }
        for name, (text, raw) in cases.items():
            with self.subTest(name):
                code, out, err = self.run_cfg(text, raw)
                self.assertEqual(code, 2, err)
                self.assertIn("scrapeoff", err)
                self.assertNotIn("Traceback", err)
                self.assertNotIn(SECRET, err)

    def test_bad_inputs_files_exit_2(self):
        (self.d / "bin.txt").write_bytes(b"\xff\xfe\x00bad")
        (self.d / "deep.jsonl").write_text("[" * 100000 + "]" * 100000)
        (self.d / "big.jsonl").write_text('{"input": ' + "9" * 5000 + "}")
        (self.d / "dir.txt").mkdir()
        for f in ("bin.txt", "deep.jsonl", "big.jsonl", "dir.txt"):
            with self.subTest(f):
                code, _, err = self.run_cfg(toml(inputs=f))
                self.assertEqual(code, 2, err)

    def test_config_paths_and_out(self):
        (self.d / "c.toml").write_text(toml())
        (self.d / "afile").write_text("x")
        for argv in (["run", str(self.d)], ["run", str(self.d / "c.toml") + "\x00x"],
                     ["run", str(self.d / "c.toml"), "--out", str(self.d / "afile")],
                     ["run", str(self.d / "c.toml"), "--out", str(self.d / "afile" / "sub")]):
            with self.subTest(argv[-1][-20:]):
                code, _, err = call(argv)
                self.assertEqual(code, 2, err)

    # -- scraper output: never a traceback
    def test_hostile_outputs_do_not_crash(self):
        for mode in ("deep", "bigint", "surrogate"):
            with self.subTest(mode):
                code, _, err = self.run_cfg(toml(mode), out=f"out-{mode}")
                self.assertIn(code, (0, 4), err)
        rep = json.loads((self.d / "out-surrogate" / "report.json").read_text())
        self.assertEqual(rep["runs"][0]["status"], "ok")

    def test_secret_in_rows_is_refused(self):
        code, out, err = self.run_cfg(toml("secret_rows"))
        self.assertEqual(code, 3, err)
        # Schema 2 (docs/v2-schema2.md #7): refuse report.json, redact secret in place, preserve raw rows
        self.assertFalse((self.d / "out" / "report.json").exists())
        self.assertTrue((self.d / "out" / "rows.jsonl.gz").exists())
        self.no_secret_anywhere(out, err)

    def test_secret_in_scraper_stderr_never_printed(self):
        code, out, err = self.run_cfg(toml("secret_stderr"))
        self.assertIn(code, (0, 3), err)
        self.no_secret_anywhere(out, err)

    @unittest.skipIf(os.name == "nt", "fork")
    def test_child_holding_stdout_is_killed(self):
        t0 = time.monotonic()
        code, _, err = self.run_cfg(toml("orphan"))
        self.assertEqual(code, 0, err)
        self.assertLess(time.monotonic() - t0, 9)

    # -- reports: check / verify / badge end in 1 or 2
    def test_broken_reports(self):
        code, _, err = self.run_cfg(toml("ok"))
        self.assertEqual(code, 0, err)
        good = json.loads((self.d / "out" / "report.json").read_text())
        rows = (self.d / "out" / "rows.jsonl.gz").read_bytes()

        def with_run(r):
            r["runs"][0] = "x"
            return r

        def with_inputs(r):
            r["inputs"]["file"] = 123
            return r

        def with_grade(r):
            r["scrapers"]["g"]["grade"] = "A"
            return r
        inputs_gz = (self.d / "out" / "inputs.jsonl.gz").read_bytes() if (self.d / "out" / "inputs.jsonl.gz").exists() else None
        reports = {"deep": b'{"schema": 1, "x": ' + b"[" * 100000 + b"]" * 100000 + b"}",
                   "run is a string": json.dumps(with_run(json.loads(json.dumps(good)))).encode(),
                   "input value is a string": json.dumps(with_inputs(json.loads(json.dumps(good)))).encode(),
                   "grade is a string": json.dumps(with_grade(json.loads(json.dumps(good)))).encode()}
        bad_rows = {"row without run": gzip.compress(b'{"row": {}}'), "truncated": rows[:20],
                    "run is text": gzip.compress(b'{"run": "0", "row": {}}')}
        n = 0
        for name, data in list(reports.items()) + [(k, json.dumps(good).encode()) for k in bad_rows]:
            d = self.d / f"r{n}"
            d.mkdir()
            n += 1
            (d / "report.json").write_bytes(data)
            (d / "rows.jsonl.gz").write_bytes(bad_rows.get(name, rows))
            if inputs_gz is not None:
                (d / "inputs.jsonl.gz").write_bytes(inputs_gz)
            (d / "file").write_text("x")
            for argv in (["check", str(d / "report.json"), "--min-grade", "B"], ["verify", str(d / "report.json"), "--offline"],
                         ["badge", str(d / "report.json")], ["badge", str(d / "report.json"), "--out", str(d / "file")]):
                with self.subTest(name, cmd=argv[0]):
                    code, _, err = call(argv)
                    self.assertIn(code, (0, 1, 2), err)

    # -- Ctrl-C: once interrupted, a second Ctrl-C is ignored until the report is written; the handler comes back
    def test_second_ctrl_c_is_held(self):
        (self.d / "c.toml").write_text(toml())
        seen = {}

        def fake_bench(*a, **k):
            return BenchResult(interrupted=True, budget_usd=5.0)

        real_build = __import__("scrapeoff.cli", fromlist=["build"]).build

        def build_spy(*a, **k):
            seen["during"] = signal.getsignal(signal.SIGINT)
            return real_build(*a, **k)
        before = signal.getsignal(signal.SIGINT)
        with mock.patch("scrapeoff.cli.run_bench", fake_bench), mock.patch("scrapeoff.cli.build", build_spy):
            code, _, err = call(["run", str(self.d / "c.toml"), "--out", str(self.d / "out")])
        self.assertEqual(code, 130, err)
        self.assertEqual(seen["during"], signal.SIG_IGN)
        self.assertEqual(signal.getsignal(signal.SIGINT), before)
        rep = json.loads((self.d / "out" / "report.json").read_text())
        self.assertFalse(rep["complete"])
        self.assertTrue(all(s["grade"]["letter"] is None for s in rep["scrapers"].values()))


if __name__ == "__main__":
    unittest.main()
