import sys
import tempfile
import time
import unittest
from pathlib import Path

from scrapeoff.bench import run_bench
from scrapeoff.config import ConfigError, load
from scrapeoff.runners.command import CommandRunner

PY = sys.executable
SCRIPT = "import json, sys, time\ntime.sleep(1)\nfor x in sys.argv[1].splitlines(): print(json.dumps({'id': x, 'title': sys.argv[2]}))\n"


def toml(parallel, n=4, repeats=2):
    s = f'config_version = 1\n[bench]\nname = "p"\ninputs = "in.txt"\nkey = "id"\nrepeats = {repeats}\nrepeat_delay_s = 0\nparallel = {parallel}\n'
    s += '[fields]\nid = { type = "text", required = true }\ntitle = { type = "text" }\n'
    for i in range(n):
        s += f'[[scraper]]\nname = "s{i}"\ncommand = ["{PY}", "s.py", "{{inputs:lines}}", "t{i}"]\ninput_field = "id"\n'
    return s


class ParallelTests(unittest.TestCase):
    def bench(self, parallel):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "in.txt").write_text("a\nb\nc\n")
            (d / "s.py").write_text(SCRIPT)
            (d / "c.toml").write_text(toml(parallel))
            cfg = load(d / "c.toml")
            t0 = time.monotonic()
            res = run_bench(cfg, 1.0, command_runner=CommandRunner(d), log=lambda m: None)
            return time.monotonic() - t0, res

    def test_parallel_is_faster_and_keeps_order(self):
        slow, one = self.bench(1)
        fast, par = self.bench(4)
        self.assertGreater(slow, 7.5)          # 8 runs of 1 s one by one
        self.assertLess(fast, 4.5)             # 2 repeats of 4 runs started together
        key = lambda res: [(r.scraper, r.repeat, r.status, len(r.rows)) for r in res.runs]
        self.assertEqual(key(one), key(par))
        self.assertEqual([[l.row["title"] for l in res.linked[i]] for i, res in [(0, par)]],
                         [[l.row["title"] for l in one.linked[0]]])

    def test_limits(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "in.txt").write_text("a\n")
            for bad in (0, 33):
                (d / "c.toml").write_text(toml(bad))
                with self.assertRaises(ConfigError):
                    load(d / "c.toml")
            (d / "c.toml").write_text(toml(1).replace("parallel = 1\n", ""))
            self.assertEqual(load(d / "c.toml").bench.parallel, 1)


if __name__ == "__main__":
    unittest.main()
