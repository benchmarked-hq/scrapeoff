"""Fixes found by the paid Google Play probe (9 Dec 2026)."""
import unittest
from pathlib import Path
import tempfile

from scrapeoff.bench import run_bench
from scrapeoff.config import load
from scrapeoff.runners.apify import ApifyRunner, RunResult

EV = {"start": {"eventPriceUsd": 0.001}, "app-detail": {"eventTieredPricingUsd": {"FREE": {"tieredEventPriceUsd": 0.0007}}}}


def run_with(usd, cap, charged):
    r = RunResult(scraper="r", repeat=0, input_index=None, status="ok", cap_usd=cap)
    r.cost = {"usd": usd, "actor_usd": usd, "aborted_for_budget": False,
              "raw": {"chargedEventCounts": charged, "pricingInfo": {"pricingPerEvent": {"actorChargeEvents": EV}}}}
    ApifyRunner._mark_budget(r)
    return r.status


class CapDetection(unittest.TestCase):
    def test_stopped_when_next_event_does_not_fit(self):
        self.assertEqual(run_with(0.0024, 0.002827, {"start": 1, "app-detail": 2}), "budget_stopped")

    def test_complete_run_with_room_left(self):
        self.assertEqual(run_with(0.0185, 0.03, {"start": 1, "app-detail": 25}), "ok")

    def test_usage_only_runs_untouched(self):
        r = RunResult(scraper="r", repeat=0, input_index=None, status="ok", cap_usd=0.001)
        r.cost = {"usd": 0.002, "actor_usd": 0.0, "raw": {}}
        ApifyRunner._mark_budget(r)
        self.assertEqual(r.status, "ok")


class FakeApify:
    def __init__(self):
        self.caps = []
        self.current_run = None
        self.settle_s = 0

    def run(self, s, inp, timeout, cap, rep, idx):
        self.caps.append((s.name, idx, round(cap, 6)))
        return RunResult(scraper=s.name, repeat=rep, input_index=idx, status="ok", cap_usd=cap,
                         cost={"basis": "billed", "usd": 0.0})

    def settle_costs(self, runs):
        pass


class CapSharing(unittest.TestCase):
    def test_batch_run_gets_room_for_all_its_inputs(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "in.txt").write_text("\n".join(f"a{i}" for i in range(10)))
            (d / "c.toml").write_text('''config_version = 1
[bench]
name = "t"
inputs = "in.txt"
repeats = 1
repeat_delay_s = 0
[fields]
id = { type = "text" }
[[scraper]]
name = "batch"
apify = "x/batch"
input = { ids = "{inputs:list}" }
input_field = "id"
[[scraper]]
name = "single"
apify = "x/single"
input = { id = "{input}" }
''')
            fa = FakeApify()
            run_bench(load(d / "c.toml"), 2.0, apify=fa, log=lambda m: None)
            batch = [c for c in fa.caps if c[0] == "batch"][0][2]
            single = [c for c in fa.caps if c[0] == "single"][0][2]
            self.assertAlmostEqual(batch, 1.0, places=4)     # 10 of the 20 input-weights
            self.assertAlmostEqual(single, 0.2, places=4)     # batch spent nothing: 2.0 over the 10 single runs


if __name__ == "__main__":
    unittest.main()


class LineSeparatorInsideValues(unittest.TestCase):
    """9 Dec, App Store proof: a description held U+2028; splitlines() cut the row there and `report` could not
    rebuild the folder. JSONL is split on "\\n" only."""

    def test_rows_file_round_trip(self):
        import tempfile
        from pathlib import Path
        from scrapeoff.report import read_rows, rows_bytes
        rows = [{"run": 0, "row": {"d": "a b c\x85d\x0be"}}, {"run": 0, "row": {"d": "x"}}]
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "rows.jsonl.gz"
            p.write_bytes(rows_bytes(rows))
            back, _ = read_rows(p)
        self.assertEqual(back, rows)

    def test_command_jsonl_with_raw_separator(self):
        from scrapeoff.runners.command import parse_output
        text = '{"d": "a b"}\n{"d": "c"}\n'
        data, err = parse_output(text)
        self.assertEqual([r["d"] for r in data], ["a b", "c"])


class BadgeCommandGuardsSecrets(unittest.TestCase):
    def test_badge_refuses_secret_value(self):
        import os, subprocess, sys, json
        from pathlib import Path
        rep = Path(__file__).resolve().parent.parent / ".tmp" / "proba-store" / "out" / "report.json"
        if not rep.exists():
            self.skipTest("probe report not present")
        with tempfile.TemporaryDirectory() as t:
            env = dict(os.environ, MY_TOKEN="100% covered")
            r = subprocess.run([sys.executable, "-m", "scrapeoff", "badge", str(rep), "--out", t], env=env,
                               capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertEqual(list(Path(t).iterdir()), [])


class BatchScraperNeedsInputField(unittest.TestCase):
    def test_missing_input_field_is_an_error(self):
        from scrapeoff.config import ConfigError
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "in.txt").write_text("\n".join(str(i) for i in range(20)))
            (d / "c.toml").write_text('config_version = 1\n[bench]\nname = "x"\ninputs = "in.txt"\nmode = "detail"\n'
                                      'key = "id"\n[fields]\nid = { type = "text", required = true }\n'
                                      '[[scraper]]\nname = "bulk"\ncommand = ["python3", "s.py", "{inputs:lines}"]\n')
            with self.assertRaises(ConfigError) as e:
                load(d / "c.toml")
            self.assertIn("input_field", str(e.exception))


class InputsFilePlaceholder(unittest.TestCase):
    """`{inputs:file}`: the inputs go to a temp file, one per line, so 100k ids do not hit the argument size limit."""

    def _cfg(self, d, n, cmd='["python3", "s.py", "{inputs:file}"]', extra=""):
        (d / "in.txt").write_text("\n".join(str(i) for i in range(n)))
        (d / "c.toml").write_text('config_version = 1\n[bench]\nname = "x"\ninputs = "in.txt"\nmode = "detail"\n'
                                  'key = "id"\nrepeats = 1\n[fields]\nid = { type = "text", required = true }\n'
                                  f'[[scraper]]\nname = "bulk"\ncommand = {cmd}\ninput_field = "id"\n{extra}')
        return load(d / "c.toml")

    def test_file_has_the_inputs_and_is_removed(self):
        from scrapeoff.runners.command import CommandRunner
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "s.py").write_text("import sys, json\np = sys.argv[1]\n"
                                    "open('seen.txt', 'w').write(p)\n"
                                    "for l in open(p, encoding='utf-8').read().split('\\n'):\n"
                                    "    if l: print(json.dumps({'id': l}))\n")
            cfg = self._cfg(d, 30)
            res = run_bench(cfg, 1.0, command_runner=CommandRunner(d), log=lambda m: None)
            r = res.runs[0]
            self.assertEqual(r.status, "ok")
            self.assertEqual([x["id"] for x in r.rows], [str(i) for i in range(30)])
            self.assertFalse(Path((d / "seen.txt").read_text()).exists())

    def test_100k_lines_pass(self):
        from scrapeoff.runners.command import CommandRunner
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "s.py").write_text("import sys, json\nfor l in open(sys.argv[1]):\n"
                                    "    print(json.dumps({'id': l.strip()}))\n")
            cfg = self._cfg(d, 100_000)
            res = run_bench(cfg, 1.0, command_runner=CommandRunner(d), log=lambda m: None)
            self.assertEqual(res.runs[0].status, "ok")
            self.assertEqual(len(res.runs[0].rows), 100_000)

    def test_must_be_whole_value_and_not_for_apify(self):
        from scrapeoff.config import ConfigError
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            with self.assertRaises(ConfigError):
                self._cfg(d, 20, cmd='["python3", "s.py", "--f={inputs:file}"]')
            with self.assertRaises(ConfigError):
                self._cfg(d, 20, cmd='["python3"]', extra="")  # no placeholder at all still fails
            (d / "c2.toml").write_text((d / "c.toml").read_text().split("[[scraper]]")[0]
                                       + '[[scraper]]\nname = "a"\napify = "u/a"\ninput = { f = "{inputs:file}" }\ninput_field = "id"\n')
            with self.assertRaises(ConfigError):
                load(d / "c2.toml")
