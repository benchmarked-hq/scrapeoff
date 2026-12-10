"""Proof-first tests for 2.0 feature 2b (v2 #4):
- Per-scraper rate-limit breaker: >40% 429/503/blocks over last 50 inputs OR 10 consecutive 429s
  -> stops THAT scraper only, records breaking point (at_input, after_s, sustained_rps)
- Local mock with exact limits: stops within 60 inputs, breaking point within +-5%
- Append-only journal + `scrapeoff run --resume`: kill at 50% + resume = identical report.json
- Deterministic seeded input shuffle + interleaved scrapers
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from scrapeoff.bench import plan_runs, run_bench
from scrapeoff.breaker import ScraperBreaker
from scrapeoff.cli import main
from scrapeoff.config import load
from scrapeoff.runners.command import CommandRunner


def _strip_volatile(rep: dict) -> dict:
    """Drop timestamps, durations, versions, and speeds for exact functional equivalence check."""
    out = json.loads(json.dumps(rep))
    for k in ("created_at", "started_at", "finished_at", "versions", "ci_attestation"):  # CI metadata holds the inputs file hash
        out.pop(k, None)
    for r in out.get("runs", []):
        for k in ("started_at", "finished_at", "duration_s"):
            r.pop(k, None)
    for s in (out.get("scrapers") or {}).values():
        s.pop("speed", None)
    if isinstance(out.get("inputs"), dict):
        out["inputs"].pop("file_fingerprint", None)  # inputs.jsonl.gz includes per-input wall-clock duration_s
    return out


class C3BreakerTests(unittest.TestCase):
    def test_breaker_10_consecutive_429_and_40pct_rolling_window(self):
        # 1. Consecutive 429s after 200 ok requests
        br = ScraperBreaker("throttled", window=50, min_pages=20, max_fail_rate=0.40, max_consecutive_429=10)
        for i in range(200):
            self.assertFalse(br.record(status=200, url=f"https://a.example/{i}"))
        stopped_at = None
        for i in range(200, 260):
            if br.record(status=429, url=f"https://a.example/{i}"):
                stopped_at = i + 1
                break
        self.assertIsNotNone(stopped_at)
        self.assertEqual(stopped_at, 210)
        # Breaking point (200 + 10 = 210) within +-5% of limit 200
        self.assertLessEqual(abs(stopped_at - 200) / 200, 0.05)
        info = br.summary()
        self.assertIn("rate-limited at input 210", info["message"])
        self.assertEqual(info["at_input"], 210)
        self.assertGreaterEqual(info["sustained_rps"], 0.0)

        # 2. Rolling >40% 503/429/blocks without ever hitting 10 consecutive 429s
        br2 = ScraperBreaker("flaky", window=50, min_pages=20, max_fail_rate=0.40, max_consecutive_429=10)
        tripped_at = None
        for i in range(60):
            st = 503 if (i % 2 == 0) else 200  # 50% 503s, max consecutive = 1
            if br2.record(status=st, url=f"https://b.example/{i}"):
                tripped_at = i + 1
                break
        self.assertIsNotNone(tripped_at)
        self.assertLessEqual(tripped_at, 60)
        self.assertEqual(tripped_at, 20)  # min_pages=20 reached with 50% > 40%

    def test_breaker_stops_only_rate_limited_scraper_in_bench(self):
        """Two scrapers on 40 inputs: 'limited' starts returning 429 at input 15 -> stops at ~25;
        'healthy' completes all 40/40 inputs."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            inputs = [f"item-{i:03d}" for i in range(40)]
            (tdp / "inputs.txt").write_text("\n".join(inputs) + "\n", encoding="utf-8")
            script = tdp / "mock_scraper.py"
            script.write_text(
                "import json, sys\n"
                "mode, inp = sys.argv[1], sys.argv[2]\n"
                "idx = int(inp.split('-')[1])\n"
                "if mode == 'limited' and idx >= 15:\n"
                "    print(json.dumps({'id': inp, 'title': None, 'status': 429, 'error': '429 Too Many Requests'}))\n"
                "else:\n"
                "    print(json.dumps({'id': inp, 'title': f'Title {idx}', 'status': 200}))\n",
                encoding="utf-8",
            )
            cfg_path = tdp / "scrapeoff.toml"
            cfg_path.write_text(
                f'''
config_version = 1
[bench]
name = "breaker test"
inputs = "inputs.txt"
mode = "detail"
key = "id"
repeats = 1
repeat_delay_s = 0

[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}
status = {{ type = "number" }}

[[scraper]]
name = "limited"
command = ["{sys.executable}", "mock_scraper.py", "limited", "{{input}}"]

[[scraper]]
name = "healthy"
command = ["{sys.executable}", "mock_scraper.py", "healthy", "{{input}}"]
''',
                encoding="utf-8",
            )
            out_dir = tdp / "out"
            rc = main(["run", str(cfg_path), "--out", str(out_dir)])
            self.assertEqual(rc, 0)
            rep = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            # healthy completed all 40 inputs
            self.assertEqual(rep["scrapers"]["healthy"]["coverage"]["numerator"], 40)
            self.assertEqual(rep["scrapers"]["healthy"]["coverage"]["denominator"], 40)
            # limited tripped after 10 consecutive 429s (at input 25: 15 ok + 10x 429), remaining 15 skipped as rate_limited
            lim_runs = [r for r in rep["runs"] if r["scraper"] == "limited"]
            rl_runs = [r for r in lim_runs if r["status"] == "rate_limited"]
            self.assertGreaterEqual(len(rl_runs), 10)
            self.assertIn("rate_limited", rep["scrapers"]["limited"])
            self.assertLessEqual(rep["scrapers"]["limited"]["rate_limited"]["at_input"], 30)


class C3ResumeAndShuffleTests(unittest.TestCase):
    def test_interrupt_at_50pct_and_resume_equals_full_run(self):
        """v2 #4 proof: stop at 50% of inputs, then `scrapeoff run --resume` -> identical report.json."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            inputs = [f"pkg-{i:02d}" for i in range(12)]
            (tdp / "inputs.txt").write_text("\n".join(inputs) + "\n", encoding="utf-8")
            script = tdp / "worker.py"
            script.write_text(
                "import json, sys\n"
                "inp = sys.argv[1]\n"
                "print(json.dumps({'id': inp, 'title': f'Package {inp}', 'price': 10.0}))\n",
                encoding="utf-8",
            )
            cfg_path = tdp / "scrapeoff.toml"
            cfg_path.write_text(
                f'''
config_version = 1
[bench]
name = "resume test"
inputs = "inputs.txt"
mode = "detail"
key = "id"
repeats = 1
repeat_delay_s = 0

[fields]
id = {{ type = "text", required = true }}
title = {{ type = "text", required = true }}
price = {{ type = "money" }}

[[scraper]]
name = "s1"
command = ["{sys.executable}", "worker.py", "{{input}}"]
''',
                encoding="utf-8",
            )
            # 1. Full uninterrupted run
            full_dir = tdp / "full"
            self.assertEqual(main(["run", str(cfg_path), "--out", str(full_dir)]), 0)
            full_rep = json.loads((full_dir / "report.json").read_text(encoding="utf-8"))

            # 2. Interrupted run at 50% (6 of 12 inputs) using a wrapper runner that raises KeyboardInterrupt on #7
            res_dir = tdp / "resumed"
            res_dir.mkdir()
            cfg = load(cfg_path)
            real_runner = CommandRunner(cfg.path.parent.resolve())

            class InterruptAtHalf:
                def __init__(self):
                    self.count = 0

                def run(self, *args, **kwargs):
                    if self.count >= 6:
                        raise KeyboardInterrupt()
                    self.count += 1
                    return real_runner.run(*args, **kwargs)

            from scrapeoff.breaker import RunJournal
            journal = RunJournal(res_dir / "journal.jsonl", cfg.fingerprint, cfg.inputs_fingerprint)
            r_half = run_bench(cfg, 5.0, command_runner=InterruptAtHalf(), log=lambda _: None, journal=journal)
            self.assertTrue(r_half.interrupted)
            self.assertEqual(len(r_half.runs), 6)
            self.assertTrue((res_dir / "journal.jsonl").exists())

            # 3. Resume via CLI `scrapeoff run --resume`
            self.assertEqual(main(["run", str(cfg_path), "--out", str(res_dir), "--resume"]), 0)
            res_rep = json.loads((res_dir / "report.json").read_text(encoding="utf-8"))

            # Verify --offline passes on resumed report
            self.assertEqual(main(["verify", "--offline", str(res_dir / "report.json")]), 0)
            # Compare every non-volatile field (measures, rows_file fingerprint, inputs, runs count/status, grade)
            self.assertEqual(_strip_volatile(res_rep), _strip_volatile(full_rep))

    def test_seeded_shuffle_is_deterministic_and_covers_all_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            inputs = [f"u-{i}" for i in range(20)]
            (tdp / "inputs.txt").write_text("\n".join(inputs) + "\n", encoding="utf-8")
            base_toml = '''
config_version = 1
[bench]
name = "shuffle"
inputs = "inputs.txt"
repeats = 1
repeat_delay_s = 0
shuffle = true
seed = {seed}
[fields]
id = {{ type = "text", required = true }}
[[scraper]]
name = "s1"
command = ["echo", "{{input}}"]
[[scraper]]
name = "s2"
command = ["echo", "{{input}}"]
'''
            p1 = tdp / "a.toml"
            p1.write_text(base_toml.format(seed=42), encoding="utf-8")
            p2 = tdp / "b.toml"
            p2.write_text(base_toml.format(seed=99), encoding="utf-8")
            plan_a1 = [(rep, s.name, idx) for rep, s, idx in plan_runs(load(p1))]
            plan_a2 = [(rep, s.name, idx) for rep, s, idx in plan_runs(load(p1))]
            plan_b = [(rep, s.name, idx) for rep, s, idx in plan_runs(load(p2))]
            self.assertEqual(plan_a1, plan_a2)
            self.assertNotEqual(plan_a1, plan_b)
            # All 20 inputs covered for each scraper, and order is not 0..19
            s1_idxs = [idx for _, name, idx in plan_a1 if name == "s1"]
            self.assertEqual(sorted(s1_idxs), list(range(20)))
            self.assertNotEqual(s1_idxs, list(range(20)))


if __name__ == "__main__":
    unittest.main()
