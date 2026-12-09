import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scrapeoff.bench import run_bench
from scrapeoff.config import ConfigError, Input, load, substitute
from scrapeoff.link import Linker, extract_rows, norm_url
from scrapeoff.runners.apify import ApifyRunner, compute_cost
from scrapeoff.util import get_path

BASE = """
config_version = 1
[bench]
name = "t"
inputs = "in.txt"
key = "id"
repeats = 2
repeat_delay_s = 0
[fields]
id = { type = "text", required = true }
price = { type = "money", volatile = true }
[[scraper]]
name = "A"
apify = "me/a"
input = { ids = "{inputs:list}", n = "{inputs:count}" }
input_field = "id"
map = { price = "offer.price" }
"""


def write(tmp, toml, inputs="X1\nX2\nX3\n", name="in.txt"):
    d = Path(tmp)
    (d / name).write_text(inputs)
    (d / "c.toml").write_text(toml)
    return d / "c.toml"


class ConfigTests(unittest.TestCase):
    def test_ok_and_typed_substitution(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = load(write(t, BASE))
        self.assertEqual([i.value for i in cfg.inputs], ["X1", "X2", "X3"])
        s = cfg.scrapers[0]
        self.assertFalse(s.per_input)
        self.assertEqual(substitute(s.input, cfg.inputs), {"ids": ["X1", "X2", "X3"], "n": 3})
        self.assertTrue(any("no grade" in w for w in cfg.warnings))  # 3 inputs < 20

    def test_errors(self):
        cases = {
            "typo key": BASE.replace("repeats = 2", "repeat = 2"),
            "bad toml": BASE + "[[[",
            "no placeholder": BASE.replace('ids = "{inputs:list}", n = "{inputs:count}"', 'ids = ["x"]'),
            "mixed": BASE.replace('n = "{inputs:count}"', 'n = "{input}"'),
            "partial list": BASE.replace('"{inputs:list}"', '"a {inputs:list}"'),
            "map unknown field": BASE.replace("map = { price", "map = { cost"),
            "both kinds": BASE.replace('apify = "me/a"', 'apify = "me/a"\ncommand = ["x", "{input}"]'),
            "wrong version": BASE.replace("config_version = 1", "config_version = 2"),
            "bad type": BASE.replace('type = "money"', 'type = "cash"'),
            "key not a field": BASE.replace('key = "id"', 'key = "sku"'),
            "cmd as string": BASE.replace('apify = "me/a"\ninput = { ids = "{inputs:list}", n = "{inputs:count}" }',
                                          'command = "python x.py {input}"'),
        }
        for name, toml in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as t:
                with self.assertRaises(ConfigError):
                    load(write(t, toml))

    def test_duplicate_and_jsonl_inputs(self):
        with tempfile.TemporaryDirectory() as t, self.assertRaises(ConfigError):
            load(write(t, BASE, "a\nb\na\n"))
        with tempfile.TemporaryDirectory() as t:
            cfg = load(write(t, BASE.replace("in.txt", "in.jsonl"), '{"input":"u1","key":"K1"}\n"u2"\n', "in.jsonl"))
        self.assertEqual([(i.value, i.key) for i in cfg.inputs], [("u1", "K1"), ("u2", None)])

    def test_per_input_command(self):
        toml = BASE.replace('apify = "me/a"\ninput = { ids = "{inputs:list}", n = "{inputs:count}" }',
                            'command = ["python", "s.py", "--q={input}"]')
        with tempfile.TemporaryDirectory() as t:
            cfg = load(write(t, toml))
        s = cfg.scrapers[0]
        self.assertTrue(s.per_input)
        self.assertEqual(substitute(s.command, cfg.inputs, cfg.inputs[1]), ["python", "s.py", "--q=X2"])


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.l = Linker([Input("AAPL"), Input("https://apps.apple.com/us/app/facebook/id284882215"),
                         Input("https://shop.example.com/p/1?variant=2&utm_source=x"), Input("MSFT", key="m-1")])

    def test_methods(self):
        self.assertEqual(self.l.find("AAPL"), (0, "exact"))
        self.assertEqual(self.l.find(" aapl "), (0, "normalized"))
        self.assertEqual(self.l.find("http://www.shop.example.com/p/1/?variant=2&fbclid=z"), (2, "url"))
        self.assertEqual(self.l.find("https://shop.example.com/p/1?variant=3")[0], None)  # variant matters
        self.assertEqual(self.l.find("284882215"), (1, "contains"))
        self.assertEqual(self.l.find("m-1"), (3, "exact"))
        self.assertEqual(self.l.find("https://finance.example.com/quote/msft/"), (3, "url_part"))
        self.assertEqual(self.l.find("https://x.com/a?sym=AAPL"), (0, "url_part"))
        self.assertEqual(self.l.find(None), (None, "no_value"))
        self.assertEqual(self.l.find("GOOG"), (None, "none"))
        self.assertEqual(self.l.find("AAP"), (None, "none"))  # too short to contain-match

    def test_ambiguous(self):
        l = Linker([Input("apple pie"), Input("apple tart")])
        self.assertEqual(l.find("apple"), (None, "ambiguous"))

    def test_link_rows(self):
        rows = extract_rows({"data": {"items": [{"s": "AAPL"}, {"s": "zzz"}, 5]}}, "data.items")
        out = self.l.link(rows, "s")
        self.assertEqual([(x.input_index, x.method) for x in out], [(0, "exact"), (None, "none"), (None, "not_object")])
        self.assertEqual([x.input_index for x in self.l.link([{"a": 1}], None, run_input=3)], [3])

    def test_paths(self):
        self.assertEqual(get_path({"a": [{"b": 2}]}, "a.0.b"), 2)
        self.assertIsNone(get_path({"a": []}, "a.0.b"))
        self.assertEqual(norm_url("https://WWW.X.com/a/?utm_medium=1&b=2"), "x.com/a?b=2")


EVENTS = {"pricingModel": "PAY_PER_EVENT", "pricingPerEvent": {"actorChargeEvents": {
    "quote": {"eventPriceUsd": 0.0004}, "start": {"eventTieredPricingUsd": {"FREE": {"tieredEventPriceUsd": 0.01},
                                                                           "GOLD": {"tieredEventPriceUsd": 0.005}}}}}}


class CostTests(unittest.TestCase):
    def test_owner_runs_own_ppe_actor(self):
        c = compute_cost({"usageTotalUsd": 0.00028, "platformUsageBillingModel": "USER", "pricingInfo": EVENTS,
                          "chargedEventCounts": {"quote": 2}, "accountedChargedEventCounts": {"quote": 0}}, 2)
        self.assertAlmostEqual(c["usd"], 0.00028)
        self.assertEqual(c["actor_usd"], 0)

    def test_buyer_developer_pays_platform(self):
        c = compute_cost({"usageTotalUsd": 0.5, "platformUsageBillingModel": "DEVELOPER", "pricingInfo": EVENTS,
                          "chargedEventCounts": {"quote": 100, "start": 1},
                          "accountedChargedEventCounts": {"quote": 100, "start": 1}}, 100)
        self.assertAlmostEqual(c["usd"], 0.04 + 0.01)
        self.assertEqual(c["platform_usd"], 0)
        self.assertTrue(any("tiered" in n for n in c["notes"]))

    def test_per_item_and_usage(self):
        c = compute_cost({"usageTotalUsd": 0.1, "platformUsageBillingModel": "USER",
                          "pricingInfo": {"pricingModel": "PRICE_PER_DATASET_ITEM", "pricePerUnitUsd": 0.002}}, 50)
        self.assertAlmostEqual(c["usd"], 0.2)
        c = compute_cost({"usageTotalUsd": 0.123}, 5)
        self.assertEqual((c["usd"], c["pricing_model"]), (0.123, "PAY_PER_USAGE"))


class FakeClient:
    """Plays Apify: a run that is RUNNING once, then SUCCEEDED, with a dataset and a cost that settles later."""

    def __init__(self, rows, final_status="SUCCEEDED"):
        self.rows, self.final = rows, final_status
        self.calls, self.slept, self.gets = [], [], 0
        self.fin = datetime.now(timezone.utc) - timedelta(seconds=10)

    def sleep(self, s):
        self.slept.append(s)

    def _run(self, status, usage):
        return {"id": "R1", "status": status, "defaultDatasetId": "D1", "buildNumber": "0.1.1",
                "startedAt": "2026-12-09T10:00:00Z", "finishedAt": self.fin.isoformat().replace("+00:00", "Z"),
                "usageTotalUsd": usage, "platformUsageBillingModel": "USER", "statusMessage": "boom"}

    def call(self, method, path, params=None, body=None, timeout=90):
        self.calls.append((method, path, params, body))
        if path.startswith("/acts/") and method == "GET":
            return {"data": {"id": "ACT1", "pricingInfos": []}}
        if path.endswith("/runs"):
            return {"data": self._run("RUNNING", 0.0)}
        if path.startswith("/datasets/"):
            off = params["offset"]
            return self.rows[off:off + params["limit"]]
        if path.startswith("/actor-runs/R1"):
            self.gets += 1
            return {"data": self._run(self.final, 0.001 if self.gets < 3 else 0.0012)}
        raise AssertionError(path)


class RunnerTests(unittest.TestCase):
    def cfg(self, t):
        return load(write(t, BASE))

    def test_run_settle_link(self):
        fc = FakeClient([{"id": "X1", "offer": {"price": 3}}, {"id": "X3"}, {"id": "nope"}])
        runner = ApifyRunner(fc, poll_s=1)
        with tempfile.TemporaryDirectory() as t:
            cfg = self.cfg(t)
            res = run_bench(cfg, 1.0, apify=runner, log=lambda m: None, sleep=lambda s: None)
        self.assertEqual(len(res.runs), 2)                       # 2 repeats x 1 scraper
        start = [c for c in fc.calls if c[1] == "/acts/ACT1/runs"][0]
        self.assertEqual(start[3], {"ids": ["X1", "X2", "X3"], "n": 3})
        self.assertEqual(start[2]["maxTotalChargeUsd"], "0.5000")   # cap split over 2 runs
        self.assertEqual(start[2]["timeout"], 900)
        r = res.runs[0]
        self.assertEqual((r.status, len(r.rows)), ("ok", 3))
        self.assertFalse(r.cost["provisional"])
        self.assertEqual(r.cost["usd"], 0.0012)                    # settled figure, not the first
        self.assertTrue(any(s > 40 for s in fc.slept))             # waited until >= 60 s after finish
        self.assertEqual([l.input_index for l in res.linked[0]], [0, 2, None])

    def test_failed_run(self):
        fc = FakeClient([], final_status="FAILED")
        with tempfile.TemporaryDirectory() as t:
            res = run_bench(self.cfg(t), 1.0, apify=ApifyRunner(fc, poll_s=1), log=lambda m: None, sleep=lambda s: None)
        self.assertEqual((res.runs[0].status, res.runs[0].error), ("failed", "boom"))


if __name__ == "__main__":
    unittest.main()
