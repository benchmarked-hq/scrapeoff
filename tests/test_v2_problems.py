"""Step A: failing unit tests proving each of the 13 problems in docs/the 2.0 plan.md.

Each test asserts the desired v2 behavior and FAILS on v0.1.1 today (Step C will fix them).
Sub-claims checked in code and found NOT to be bugs are documented as notes in the docstrings
(not tested as failures):
- Problem 1: blocks.is_markup() only matches <!doctype / <html or whole JSON objects/arrays;
  HTML fragments like HN comment `<p>Hello <a href="...">world</a></p>` do NOT trigger it.
- Problem 7: report.redact() already skips bool values (so `useSessionPool = True` is NOT
  corrupted), and assert_no_secrets() already decompresses gzip bytes before scanning.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from scrapeoff import agree, bench, blocks, cli, config, fields, grade, link, measure, report
from scrapeoff.runners.apify import RunResult, compute_cost


ROOT = Path(__file__).resolve().parent.parent


def _make_cfg(
    *,
    mode: str = "detail",
    key: str | None = "id",
    repeats: int = 2,
    fields_raw: dict | None = None,
    scrapers_raw: list[dict] | None = None,
    inputs: list[config.Input] | None = None,
    parallel: int = 1,
) -> config.Config:
    if fields_raw is None:
        fields_raw = {
            "id": {"type": "text", "required": True},
            "title": {"type": "text"},
        }
    if scrapers_raw is None:
        scrapers_raw = [{
            "name": "s1",
            "command": ["echo", "{inputs:file}"],
            "input_field": "id",
        }]
    if inputs is None:
        inputs = [config.Input(str(i)) for i in range(1, 21)]
    raw = {
        "config_version": 1,
        "bench": {
            "name": "test",
            "inputs": "inputs.txt",
            "mode": mode,
            "repeats": repeats,
            "repeat_delay_s": 0,
            "parallel": parallel,
            **({"key": key} if key is not None else {}),
        },
        "fields": fields_raw,
        "scraper": scrapers_raw,
    }
    return config.from_raw(raw, Path("/tmp/scrapeoff.toml"), inputs=inputs)


class Problem01FakeRowFalsePositives(unittest.TestCase):
    """Problem 1: fake-row false positives on real data."""

    def test_01a_repeated_title_flags_real_distinct_hn_submissions(self):
        # 3 distinct real stories posted with the same title ("Ask HN: Who is hiring?") in a >=10-row run.
        inputs = [config.Input(str(100 + i)) for i in range(12)]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=1,
            fields_raw={
                "id": {"type": "text", "required": True},
                "author": {"type": "text", "required": True},
                "title": {"type": "text"},
            },
        )
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
             "row": {"id": str(100 + i), "author": f"user{i}",
                     "title": "Ask HN: Who is hiring?" if i < 3 else f"Story {i}"}}
            for i in range(12)
        ]
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_fakes(cfg, views)
        faked = [v for v in views if any(r.startswith("repeated_title:") for r in v.fake)]
        self.assertEqual(len(faked), 0, "distinct real submissions with the same title should not be flagged fake")

    def test_01b_block_text_flags_real_story_titled_are_you_a_human(self):
        # Real HN story (49304801) titled "Are You a Human?" with no long description field.
        inputs = [config.Input("49304801")]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=1,
            fields_raw={
                "id": {"type": "text", "required": True},
                "author": {"type": "text", "required": True},
                "title": {"type": "text"},
            },
        )
        rows = [{
            "run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
            "row": {"id": "49304801", "author": "petethomas", "title": "Are You a Human?"},
        }]
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_fakes(cfg, views)
        self.assertEqual(views[0].fake, [], "real story titled 'Are You a Human?' should not be flagged block_text")

    def test_01c_markup_flags_legitimate_json_or_html_doc_in_text_field(self):
        # Note: HTML fragments like `<p>hi</p>` do NOT trigger blocks.is_markup() (not a bug).
        # However, a legitimate text field containing an HTML document or JSON code snippet
        # (e.g. a technical post or API docs) IS flagged as markup:<field>.
        inputs = [config.Input("1")]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=1,
            fields_raw={
                "id": {"type": "text", "required": True},
                "body": {"type": "text"},
            },
        )
        rows = [{
            "run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
            "row": {"id": "1", "body": '{"example": "valid JSON snippet in a text field"}'},
        }]
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_fakes(cfg, views)
        self.assertEqual(views[0].fake, [], "valid JSON snippet in a text field should not unconditionally be marked fake")

    def test_01d_hollow_flags_minority_subtype_on_polymorphic_rows(self):
        # Polymorphic dataset: 15 stories (60%) fill story fields, 10 comments (40%) fill comment fields.
        inputs = [config.Input(str(i)) for i in range(25)]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=1,
            fields_raw={
                "id": {"type": "text", "required": True},
                "type": {"type": "text", "required": True},
                "title": {"type": "text"},
                "url": {"type": "url"},
                "score": {"type": "number"},
                "descendants": {"type": "number"},
                "parent": {"type": "text"},
                "comment_text": {"type": "text"},
            },
        )
        rows = []
        for i in range(15):
            rows.append({
                "run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
                "row": {"id": str(i), "type": "story", "title": f"Story {i}",
                        "url": f"https://example.com/{i}", "score": 42, "descendants": 5},
            })
        for i in range(15, 25):
            rows.append({
                "run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
                "row": {"id": str(i), "type": "comment", "parent": "1",
                        "comment_text": f"Thoughtful reply number {i}"},
            })
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_hollow(cfg, views)
        hollow_comments = [v for v in views[15:] if any(r.startswith("hollow:") for r in v.fake)]
        self.assertEqual(len(hollow_comments), 0, "valid comments in a polymorphic dataset should not be flagged hollow")


class Problem02OptionalFieldsCapGrade(unittest.TestCase):
    """Problem 2: sparse optional fields cap a 100%-perfect scraper below grade A."""

    def test_02_perfect_scraper_with_sparse_optional_fields_should_get_A(self):
        inputs = [config.Input(str(i)) for i in range(20)]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=2,
            fields_raw={
                "id": {"type": "text", "required": True},
                "author": {"type": "text", "required": True},
                "title": {"type": "text"},       # only stories have title
                "url": {"type": "url"},          # only stories have url
                "parent": {"type": "text"},      # only comments have parent
                "poll_opt": {"type": "text"},    # only pollopts have poll_opt
            },
        )
        runs = [
            {"scraper": "s1", "repeat": r, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}}
            for r in range(2)
        ]
        rows = []
        for r in range(2):
            for i in range(20):
                if i < 4:  # 20% stories
                    row = {"id": str(i), "author": f"u{i}", "title": f"Story {i}", "url": f"https://example.com/{i}"}
                else:      # 80% comments (legitimately have no title, url, or poll_opt)
                    row = {"id": str(i), "author": f"u{i}", "parent": "1"}
                rows.append({"run": r, "scraper": "s1", "repeat": r, "input_index": i, "row": row})
        m = measure.evaluate(cfg, {"runs": runs}, rows)
        g = m["scrapers"]["s1"]["grade"]
        self.assertEqual(g["letter"], "A", f"perfect scraper with sparse optional fields got {g['letter']} ({g['score']})")


class Problem03DeclaredCostIgnoresCoverage(unittest.TestCase):
    """Problem 3: declared cost cancels out coverage in per_1k_inputs_usd."""

    def test_03_declared_cost_per_resolved_input_should_reflect_coverage(self):
        # Scraper declares $1.00 / 1k attempts, resolves only 50% of inputs -> effective cost should be $2.00 / 1k resolved.
        inputs = [config.Input(str(i)) for i in range(20)]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=1,
            scrapers_raw=[{
                "name": "s1",
                "command": ["echo", "{inputs:file}"],
                "input_field": "id",
                "cost": {"declared_per_1k": 1.0},
            }],
        )
        runs = [{"scraper": "s1", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": "declared"}}]
        # Only 10 of 20 inputs resolved (50% coverage)
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
             "row": {"id": str(i), "title": f"Item {i}"}}
            for i in range(10)
        ]
        m = measure.evaluate(cfg, {"runs": runs}, rows)
        cost = m["scrapers"]["s1"]["cost"]
        self.assertAlmostEqual(
            cost["per_1k_inputs_usd"], 2.0, places=4,
            msg=f"at 50% coverage and $1/1k declared, cost per 1k resolved should be $2.00, got {cost['per_1k_inputs_usd']}",
        )


class Problem04ApifyOwnerVsBuyerAndRentalCost(unittest.TestCase):
    """Problem 4: Apify owner-run vs buyer-run both labelled 'billed'; flat monthly rental shows $0."""

    def test_04a_owner_run_should_not_be_labelled_same_billed_as_buyer_run(self):
        owner_run = {
            "usageTotalUsd": 0.01,
            "platformUsageBillingModel": "USER",
            "chargedEventCounts": {"item": 100},
            "accountedChargedEventCounts": {"item": 0},
            "pricingInfo": {
                "pricingModel": "PAY_PER_EVENT",
                "pricingPerEvent": {"actorChargeEvents": {"item": {"eventPriceUsd": 0.005}}},
            },
        }
        buyer_run = {
            "usageTotalUsd": 0.01,
            "platformUsageBillingModel": "DEVELOPER",
            "chargedEventCounts": {"item": 100},
            "accountedChargedEventCounts": {"item": 100},
            "pricingInfo": owner_run["pricingInfo"],
        }
        c_owner = compute_cost(owner_run, 100)
        c_buyer = compute_cost(buyer_run, 100)
        # Either owner run must be marked as owner_wholesale (not plain "billed") or compute buyer price ($0.50).
        self.assertTrue(
            c_owner["basis"] != c_buyer["basis"] or abs(c_owner["usd"] - c_buyer["usd"]) < 1e-6,
            f"owner wholesale ({c_owner['usd']}, {c_owner['basis']}) vs buyer retail ({c_buyer['usd']}, {c_buyer['basis']})",
        )

    def test_04b_flat_monthly_rental_should_not_report_zero_billed_actor_cost(self):
        rental_run = {
            "usageTotalUsd": 0.0,
            "platformUsageBillingModel": "USER",
            "pricingInfo": {"pricingModel": "FLAT_PRICE_PER_MONTH", "pricePerUnitUsd": 99.0},
        }
        c = compute_cost(rental_run, 100)
        self.assertNotEqual(
            (c["basis"], c["usd"]), ("billed", 0.0),
            "a $99/mo rental actor must not report $0.00 with plain basis='billed'",
        )


class Problem05ListModeYield(unittest.TestCase):
    """Problem 5: list mode rewards 1 good row per input over 50 rows per input."""

    def test_05_list_mode_50_rows_per_search_should_beat_broken_1_row_paginator(self):
        inputs = [config.Input(f"query-{i}") for i in range(20)]
        cfg = _make_cfg(
            mode="list",
            key="id",
            repeats=2,
            inputs=inputs,
            fields_raw={
                "id": {"type": "text", "required": True},
                "title": {"type": "text", "required": True},
                "extra": {"type": "text"},
            },
            scrapers_raw=[
                {"name": "one_row", "command": ["echo", "{inputs:file}"], "input_field": "q"},
                {"name": "fifty_rows", "command": ["echo", "{inputs:file}"], "input_field": "q"},
            ],
        )
        runs = [
            {"scraper": "one_row", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "fifty_rows", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "one_row", "repeat": 1, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "fifty_rows", "repeat": 1, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
        ]
        rows = []
        for rep in range(2):
            run_one = rep * 2
            run_fifty = rep * 2 + 1
            for i in range(20):
                q = f"query-{i}"
                rows.append({
                    "run": run_one, "scraper": "one_row", "repeat": rep, "input_index": i,
                    "row": {"q": q, "id": f"{i}-0", "title": f"Item {i}-0", "extra": "ok"},
                })
                for j in range(50):
                    # 49 of 50 rows perfect, 1 missing optional field `extra`
                    r = {"q": q, "id": f"{i}-{j}", "title": f"Item {i}-{j}"}
                    if j < 49:
                        r["extra"] = "ok"
                    rows.append({
                        "run": run_fifty, "scraper": "fifty_rows", "repeat": rep, "input_index": i, "row": r,
                    })
        m = measure.evaluate(cfg, {"runs": runs}, rows)
        s_one = m["scrapers"]["one_row"]["grade"]["score"]
        s_fifty = m["scrapers"]["fifty_rows"]["grade"]["score"]
        self.assertGreater(
            s_fifty, s_one,
            f"50-row paginator ({s_fifty}) should outscore 1-row broken paginator ({s_one})",
        )


class Problem06NumberEqualityNonTransitive(unittest.TestCase):
    """Problem 6: non-transitive number equality makes 3-scraper majority depend on scraper order."""

    def test_06_majority_disagreement_should_be_invariant_to_scraper_order(self):
        # 100.0 ~ 100.9 (within 1%), 100.9 ~ 101.8 (within 1%), but 100.0 != 101.8 (> 1%).
        vals = {"s_mid": 100.9, "s_low": 100.0, "s_high": 101.8}
        orders = [
            ["s_mid", "s_low", "s_high"],
            ["s_low", "s_mid", "s_high"],
        ]
        results = []
        for order in orders:
            cfg = _make_cfg(
                inputs=[config.Input("1")],
                repeats=1,
                fields_raw={
                    "id": {"type": "text", "required": True},
                    "price": {"type": "number"},
                },
                scrapers_raw=[
                    {"name": n, "command": ["echo", "{inputs:file}"], "input_field": "id"}
                    for n in order
                ],
            )
            views_by_scraper = {}
            for idx, n in enumerate(order):
                v = measure.view_rows(
                    cfg, cfg.scrapers[idx],
                    [{"run": idx, "scraper": n, "repeat": 0, "input_index": 0,
                      "row": {"id": "1", "price": vals[n]}}],
                )
                measure.mark_good(cfg, v)
                views_by_scraper[n] = v
            dis = agree.disagreement(cfg, views_by_scraper)
            results.append({n: dis["fields"][n]["price"]["deviates"] for n in vals})
        self.assertEqual(
            results[0], results[1],
            f"majority deviations changed with scraper order: {results[0]} vs {results[1]}",
        )


class Problem07RedactionAndEnvScan(unittest.TestCase):
    """Problem 7: secret redaction corrupts normal keys; env scan has false positives & misses proxies/keys."""

    def test_07a_redact_should_not_corrupt_normal_crawler_config_keys(self):
        # Note: bool values like `useSessionPool = True` are already skipped by redact().
        # Numeric/string crawler settings like maxSessionRotations, max_tokens, cookie_policy ARE corrupted.
        raw = {
            "scraper": [{
                "name": "a",
                "input": {
                    "maxSessionRotations": 5,
                    "max_tokens": 4096,
                    "cookie_policy": "accept_all",
                },
            }],
        }
        redacted, count = report.redact(raw)
        inp = redacted["scraper"][0]["input"]
        self.assertEqual(count, 0, f"normal crawler settings were redacted: {inp}")
        self.assertEqual(inp["maxSessionRotations"], 5)
        self.assertEqual(inp["max_tokens"], 4096)
        self.assertEqual(inp["cookie_policy"], "accept_all")

    def test_07b_env_scan_should_not_trigger_on_standard_linux_and_git_vars(self):
        env = {
            "XAUTHORITY": "/run/user/1000/.Xauthority",
            "SSH_AUTH_SOCK": "/run/user/1000/ssh-agent.socket",
            "GIT_AUTHOR_EMAIL": "alice@example.com",
            "GIT_AUTHOR_NAME": "Alice Exampleton",
        }
        secrets = report.secrets_from_env(env)
        self.assertEqual(secrets, [], f"standard non-secret Linux/Git env vars matched: {secrets}")

    def test_07c_env_scan_should_catch_proxy_credentials_bearer_and_private_key(self):
        env = {
            "HTTP_PROXY": "http://user:supersecretpass@proxy.example.com:8080",
            "HTTPS_PROXY": "http://user:anothersecret@proxy.example.com:8443",
            "BEARER": "my-bearer-value-123456",
            "PRIVATE_KEY": "-----BEGIN PRIVATE KEY-----abcdef123456",
        }
        secrets = report.secrets_from_env(env)
        for k, v in env.items():
            self.assertIn(v, secrets, f"{k} was missed by secrets_from_env")

    def test_07d_secret_in_output_should_not_discard_finished_run_on_disk(self):
        # Note: assert_no_secrets already decompresses rows.jsonl.gz before scanning.
        # However, cmd_run discards the entire finished run (exits 3 without writing anything)
        # instead of redacting in place and saving the work.
        with tempfile.TemporaryDirectory() as d:
            td = Path(d)
            (td / "inputs.txt").write_text("1\n", encoding="utf-8")
            (td / "scrapeoff.toml").write_text(
                'config_version = 1\n'
                '[bench]\nname = "t"\ninputs = "inputs.txt"\nrepeats = 1\nrepeat_delay_s = 0\n'
                '[fields]\nid = { type = "text", required = true }\n'
                '[[scraper]]\nname = "s1"\ncommand = ["python3", "-c", "import json; print(json.dumps([{\\"id\\": \\"1\\", \\"note\\": \\"leaked_secret_value_12345\\"}]))", "{inputs:file}"]\n'
                'input_field = "id"\n',
                encoding="utf-8",
            )
            out_dir = td / "out"
            with mock.patch.dict(os.environ, {"MY_API_TOKEN": "leaked_secret_value_12345"}):
                cli.main(["run", str(td / "scrapeoff.toml"), "--out", str(out_dir)])
            self.assertTrue(
                (out_dir / "rows.jsonl.gz").exists() or (out_dir / "report.json").exists(),
                "finished run outputs were completely discarded instead of redacted and saved",
            )


class Problem08MoneyZeroFiller(unittest.TestCase):
    """Problem 8: money 0 is treated as filler, breaking free apps/items."""

    def test_08_money_zero_should_be_valid_not_filler(self):
        spec = config.FieldSpec("price", type="money", required=True)
        for val in (0, 0.0, "0", "0.00", "$0", "$0.00", "0,00"):
            ok, reason = fields.check(val, spec)
            self.assertEqual((ok, reason), (True, "ok"), f"money value {val!r} failed with {reason!r}")


class Problem09NumberParsing(unittest.TestCase):
    """Problem 9: European thousands dot parsed as decimal; first number taken in multi-number text."""

    def test_09a_eu_integer_price_with_dot_thousands_separator(self):
        self.assertEqual(fields.parse_number("1.299 €"), 1299.0)
        self.assertEqual(fields.parse_number("1.299 lei"), 1299.0)

    def test_09b_price_after_pack_count_or_model_year(self):
        self.assertEqual(fields.parse_number("2-pack $19.99"), 19.99)
        self.assertEqual(fields.parse_number("2026 Model $499"), 499.0)


class Problem10InputCopiedAndRepeatedTitle(unittest.TestCase):
    """Problem 10: input_copied flags every row when a non-key field equals the input; repeated_title flags variants."""

    def test_10a_input_copied_without_bench_key_in_detail_mode(self):
        # Detail mode without bench.key is explicitly valid in config.md; npm package name equals input.
        inputs = [config.Input("express"), config.Input("lodash")]
        cfg = _make_cfg(
            mode="detail",
            key=None,
            repeats=1,
            inputs=inputs,
            fields_raw={
                "package_name": {"type": "text", "required": True},
                "version": {"type": "text", "required": True},
            },
            scrapers_raw=[{
                "name": "s1",
                "command": ["echo", "{inputs:file}"],
                "input_field": "package_name",
            }],
        )
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 0,
             "row": {"package_name": "express", "version": "4.21.0"}},
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": 1,
             "row": {"package_name": "lodash", "version": "4.17.21"}},
        ]
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_fakes(cfg, views)
        copied = [v for v in views if any(r.startswith("input_copied:") for r in v.fake)]
        self.assertEqual(len(copied), 0, "valid rows where package_name equals input should not all be flagged input_copied")

    def test_10b_repeated_title_flags_real_product_variants_or_job_openings(self):
        inputs = [config.Input(f"job-{i}") for i in range(12)]
        cfg = _make_cfg(
            mode="detail",
            key="id",
            repeats=1,
            inputs=inputs,
            fields_raw={
                "id": {"type": "text", "required": True},
                "title": {"type": "text", "required": True},
                "location": {"type": "text"},
            },
        )
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
             "row": {"id": f"job-{i}", "title": "Senior Software Engineer" if i < 4 else f"Role {i}",
                     "location": f"City {i}"}}
            for i in range(12)
        ]
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_fakes(cfg, views)
        rep = [v for v in views if any(r.startswith("repeated_title:") for r in v.fake)]
        self.assertEqual(len(rep), 0, "distinct job openings with the same title should not be flagged repeated_title")


class Problem11HollowBlindAbove50Pct(unittest.TestCase):
    """Problem 11: hollow detection goes completely blind above 50% block rate."""

    def test_11_hollow_should_still_fire_when_60_percent_of_rows_are_hollow(self):
        inputs = [config.Input(str(i)) for i in range(30)]
        cfg = _make_cfg(
            inputs=inputs,
            repeats=1,
            fields_raw={
                "id": {"type": "text", "required": True},
                "title": {"type": "text"},
                "price": {"type": "money"},
                "rating": {"type": "number"},
                "desc": {"type": "text"},
            },
        )
        rows = []
        # 12 real full rows (40%)
        for i in range(12):
            rows.append({
                "run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
                "row": {"id": str(i), "title": f"Prod {i}", "price": "$19.99", "rating": 4.5, "desc": f"Details {i}"},
            })
        # 18 hollow rows (60%): only id present, all other fields missing
        for i in range(12, 30):
            rows.append({
                "run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
                "row": {"id": str(i)},
            })
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_hollow(cfg, views)
        hollow_caught = sum(1 for v in views[12:] if any(r.startswith("hollow:") for r in v.fake))
        self.assertEqual(hollow_caught, 18, f"hollow went blind at 60% block rate (caught {hollow_caught}/18)")


class Problem12StabilityDatesAndUrlFragment(unittest.TestCase):
    """Problem 12: stability double-penalty, {input} vs {inputs:file} asymmetry, relative dates, URL #fragment."""

    def test_12a_stability_should_not_double_penalize_failed_runs_in_value_stability(self):
        # 10 inputs, 2 repeats; repeat 2 failed (coverage already drops from 100% to 50%).
        # Stability should not also halve quality by multiplying by runs_ok.
        inputs = [config.Input(str(i)) for i in range(10)]
        cfg = _make_cfg(inputs=inputs, repeats=2)
        runs = [
            {"scraper": "s1", "repeat": 0, "status": "ok", "duration_s": 1.0, "cost": {"basis": None}},
            {"scraper": "s1", "repeat": 1, "status": "timeout", "duration_s": 10.0, "cost": {"basis": None}},
        ]
        rows = [
            {"run": 0, "scraper": "s1", "repeat": 0, "input_index": i,
             "row": {"id": str(i), "title": f"Item {i}"}}
            for i in range(10)
        ]
        views = measure.view_rows(cfg, cfg.scrapers[0], rows)
        measure.mark_good(cfg, views)
        stab = agree.stability(cfg, "s1", runs, views)
        # In v1, stab["value"] == 0.5 because of runs_ok * 1.0, penalizing the failed run a second time on top of coverage.
        self.assertNotEqual(stab["value"], 0.5, "failed run is double-penalized via runs_ok inside stability")

    def test_12b_input_vs_inputs_file_asymmetry_on_one_failed_input(self):
        # Identical scraped data: 100 inputs in repeat 0, 99 identical inputs in repeat 1 (1 timed out).
        inputs = [config.Input(str(i)) for i in range(100)]
        cfg_one = _make_cfg(
            inputs=inputs, repeats=2,
            scrapers_raw=[{"name": "s1", "command": ["echo", "{input}"], "input_field": "id"}],
        )
        cfg_batch = _make_cfg(
            inputs=inputs, repeats=2,
            scrapers_raw=[{"name": "s1", "command": ["echo", "{inputs:file}"], "input_field": "id"}],
        )
        # Per-input runs: 199 ok, 1 timeout
        runs_one = [
            {"scraper": "s1", "repeat": r, "input_index": i,
             "status": "timeout" if (r == 1 and i == 99) else "ok",
             "duration_s": 0.1, "cost": {"basis": None}}
            for r in range(2) for i in range(100)
        ]
        # Batch runs: repeat 0 ok, repeat 1 timeout after producing 99 rows
        runs_batch = [
            {"scraper": "s1", "repeat": 0, "status": "ok", "duration_s": 10.0, "cost": {"basis": None}},
            {"scraper": "s1", "repeat": 1, "status": "timeout", "duration_s": 10.0, "cost": {"basis": None}},
        ]
        rows_one = []
        rows_batch = []
        for r in range(2):
            limit = 100 if r == 0 else 99
            for i in range(limit):
                rows_one.append({"run": r * 100 + i, "scraper": "s1", "repeat": r, "input_index": i,
                                 "row": {"id": str(i), "title": f"T{i}"}})
                rows_batch.append({"run": r, "scraper": "s1", "repeat": r, "input_index": i,
                                   "row": {"id": str(i), "title": f"T{i}"}})
        v_one = measure.view_rows(cfg_one, cfg_one.scrapers[0], rows_one)
        measure.mark_good(cfg_one, v_one)
        v_batch = measure.view_rows(cfg_batch, cfg_batch.scrapers[0], rows_batch)
        measure.mark_good(cfg_batch, v_batch)
        st_one = agree.stability(cfg_one, "s1", runs_one, v_one)["value"]
        st_batch = agree.stability(cfg_batch, "s1", runs_batch, v_batch)["value"]
        self.assertAlmostEqual(
            st_one, st_batch, delta=0.05,
            msg=f"same 99/100 outcome gave stability {st_one} for {{input}} vs {st_batch} for {{inputs:file}}",
        )

    def test_12c_relative_dates_across_repeat_delay_should_not_fail_strict_1s_check(self):
        # Scraper converts "3 hours ago" at repeat 1 and repeat 2 (10 minutes apart).
        spec = config.FieldSpec("posted_at", type="date")
        res = agree.compare("2026-12-09T10:00:00Z", "2026-12-09T10:10:00Z", spec)
        self.assertEqual(res, agree.EQUAL, "10-minute drift from relative timestamps should be tolerated when configured/relative")

    def test_12d_url_norm_should_not_collapse_spa_hash_routes(self):
        spec = config.FieldSpec("url", type="url")
        res = agree.compare("https://app.example.com/#/item/1", "https://app.example.com/#/item/2", spec)
        self.assertEqual(res, agree.DIFFER, "distinct SPA hash routes /#/item/1 and /#/item/2 were treated as equal")


class Problem13DocAndParallelMismatches(unittest.TestCase):
    """Problem 13: doc mismatches (measure vs report, parallel missing from README table, parallel off when any Apify)."""

    def test_13a_measures_md_should_reference_report_not_legacy_measure_cmd(self):
        text = (ROOT / "docs" / "measures.md").read_text(encoding="utf-8")
        self.assertNotIn("`scrapeoff measure`", text, "docs/measures.md still refers to `scrapeoff measure` instead of `scrapeoff report`")

    def test_13b_readme_bench_table_should_list_parallel_key(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        bench_row = next((line for line in text.splitlines() if line.startswith("| `[bench]` |")), "")
        self.assertIn("`parallel`", bench_row, "README.md [bench] key table omits `parallel`")

    def test_13c_parallel_should_not_be_disabled_for_command_scrapers_when_an_apify_scraper_is_present(self):
        # 2 command scrapers + 1 apify scraper with parallel = 2: the 2 command scrapers should run concurrently.
        cfg = _make_cfg(
            inputs=[config.Input("1")],
            repeats=1,
            parallel=2,
            scrapers_raw=[
                {"name": "cmd1", "command": ["echo", "{inputs:file}"], "input_field": "id"},
                {"name": "cmd2", "command": ["echo", "{inputs:file}"], "input_field": "id"},
                {"name": "api1", "apify": "user/actor", "input": {"ids": "{inputs:list}"}, "input_field": "id"},
            ],
        )
        active = 0
        max_active = 0
        lock = threading.Lock()

        class FakeCmd:
            def run(self, scraper, args, timeout_s, repeat, input_index=None, inputs=None):
                nonlocal active, max_active
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.15)
                with lock:
                    active -= 1
                return RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index, status="ok",
                                 rows=[{"id": "1", "title": "ok"}], cost={"basis": None})

        class FakeApify:
            current_run = None
            settle_s = 0.0
            def run(self, scraper, actor_input, timeout_s, cap_usd, repeat, input_index=None):
                return RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index, status="ok",
                                 rows=[{"id": "1", "title": "ok"}], cost={"basis": "billed", "usd": 0.001})
            def settle_costs(self, runs):
                pass

        bench.run_bench(cfg, max_cost_usd=1.0, apify=FakeApify(), command_runner=FakeCmd(), log=lambda _: None)
        self.assertGreaterEqual(
            max_active, 2,
            "parallel=2 was completely disabled for command scrapers just because an Apify scraper was in the bench",
        )


if __name__ == "__main__":
    unittest.main()
