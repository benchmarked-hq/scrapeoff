import copy
import re
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from scrapeoff.badge import (COLORS, LABEL_COLOR, badge_file_stem, badge_json, badge_message, badge_svg, fmt_usd,
                             text_width)
from scrapeoff.html import PALETTE, render_html
from scrapeoff.markdown import render_markdown

EVIL = "<script>alert(1)</script>"


def m(num, den):
    return {"value": (num / den) if den else None, "numerator": num, "denominator": den, "n": den}


def scraper(name, letter="A", cov=(40, 40), basis="billed", per_in=0.3, per_good=0.0045, good=100, inputs=None):
    return {"scraper": name, "kind": "apify", "label": "verifiable",
            "runs": {"planned": 2, "by_status": {"ok": 2}},
            "rows": {"returned": 120, "linked": 110, "good": good, "duplicates": 0, "fake": 1, "error_rows": 0},
            "coverage": m(*cov), "good_rows": m(good, 120), "fields_filled": m(9, 10),
            "fake_rows": {**m(1, 120), "by_reason": {"block_text": 1},
                          "examples": [{"input_index": 0, "reasons": ["block_text: " + EVIL], "values": {"title": EVIL}}]},
            "fields": {"title": {**m(9, 10), "required": True, "failures": {"missing": 1}},
                       "price": {**m(8, 10), "required": False, "failures": {}}},
            "required_min": 0.9,
            "inputs": inputs if inputs is not None else [
                {"index": 0, "state": "resolved", "resolved": 2, "good_rows": 2, "rows": 2, "errors": []},
                {"index": 1, "state": "missed", "resolved": 0, "good_rows": 0, "rows": 0, "errors": [EVIL]}],
            "speed": {"duration_s": 60.0, "inputs_per_min": 12.5},
            "cost": {"basis": basis, "usd": 0.01, "per_1k_inputs_usd": per_in, "per_1k_good_rows_usd": per_good,
                     "resolved_inputs": 40, "small_sample": False},
            "stability": {"value": 1.0, "examples": []},
            "grade": {"letter": letter, "score": 93.5 if letter else None,
                      "reason": "score 93.5" if letter else "ungraded: 6 inputs (needs 20)",
                      "identity": {"formula": "1", "falseok": "0.7.0", "falseok_rules": "sha256:x"}}}


def report(names=("ours", "rival"), mode="detail", **kw):
    rep = {"schema": 1, "tool": "scrapeoff", "versions": {"scrapeoff": "0.1", "falseok": "0.7.0", "python": "3.12"},
           "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T01:00:00Z",
           "bench": {"name": "bench " + EVIL, "mode": mode, "key": "id", "repeats": 2},
           "inputs": {"count": 2, "fingerprint": "sha256:in", "values": [{"value": "in0 " + EVIL}, {"value": "in1 " + EVIL}]},
           "money": {"budget_usd": 1.0, "spent_usd": 0.27}, "complete": True, "interrupted": False,
           "rows_file": {"name": "rows.jsonl.gz", "fingerprint": "sha256:rows", "rows": 10},
           "falseok": {"version": "0.7.0", "rules_fingerprint": "sha256:x"},
           "scrapers": {n: scraper(n, **kw) for n in names},
           "disagreement": {"mode": None, "reason": "one scraper"},
           "runs": [{"index": 0, "scraper": names[0], "repeat": 0, "input_index": 0, "status": "ok", "run_id": "r1",
                     "dataset_id": "d1", "duration_s": 3.2, "row_count": 2, "cost": {"basis": "billed", "usd": 0.001}}]}
    if len(names) == 2:
        a, b = names
        rep["disagreement"] = {"mode": "pair", "scrapers": [a, b], "matched_rows": 5, "only_" + a: 1, "only_" + b: 0,
                               "fields": {"title": {"compared": 5, "differ": 1, "share": 0.2, "not_comparable": 0,
                                                    "one_missing": 0, "volatile": False,
                                                    "examples": [{"match": "k1", a: EVIL, b: "plain B value"}]}}}
    elif len(names) >= 3:
        rep["disagreement"] = {"mode": "majority", "scrapers": list(names), "fields": {
            n: {"title": {"compared": 5, "deviates": 1, "share": 0.2,
                          "examples": [{"match": "k1", "value": "dev " + n, "majority": "maj"}]}} for n in names}}
    return rep


def luminance(hex_color):
    """WCAG 2.x relative luminance."""
    h = hex_color.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class Collect(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)


class Badge(unittest.TestCase):
    def test_message_detail(self):
        self.assertEqual(badge_message(report(), "ours"), "A · 100% covered · $0.30/1k · n=40")

    def test_list_uses_good_rows(self):
        self.assertEqual(badge_message(report(mode="list"), "ours"), "A · 100% covered · $0.0045/1k · n=100")

    def test_coverage_floor(self):
        rep = report(cov=(996, 1000))
        self.assertIn("99% covered", badge_message(rep, "ours"))
        rep = report(cov=(29, 100))  # 0.29 * 100 = 28.999... in floats
        self.assertIn("29% covered", badge_message(rep, "ours"))
        rep["scrapers"]["ours"]["coverage"] = {"value": 0.9999}
        self.assertIn("99% covered", badge_message(rep, "ours"))

    def test_cost_formats(self):
        self.assertEqual(fmt_usd(0.3), "$0.30")
        self.assertEqual(fmt_usd(0.1), "$0.10")
        self.assertEqual(fmt_usd(123.456), "$123.46")
        self.assertEqual(fmt_usd(0.0045), "$0.0045")
        self.assertEqual(fmt_usd(0.04567), "$0.046")
        self.assertEqual(fmt_usd(0.000012), "$0.000012")
        self.assertEqual(fmt_usd(0.020239), "$0.020")
        self.assertEqual(fmt_usd(0), "$0.00")

    def test_declared_or_null_cost_omitted(self):
        self.assertEqual(badge_message(report(basis="declared"), "ours"), "A · 100% covered · n=40")
        self.assertEqual(badge_message(report(per_in=None), "ours"), "A · 100% covered · n=40")

    def test_ungraded(self):
        rep = report(letter=None)
        self.assertTrue(badge_message(rep, "ours").startswith("ungraded · "))
        self.assertEqual(badge_json(rep, "ours")["color"], COLORS[None].lstrip("#"))

    def test_label_and_json(self):
        self.assertEqual(badge_json(report(names=("solo",)), "solo")["label"], "scrapeoff")
        j = badge_json(report(), "rival")
        self.assertEqual((j["schemaVersion"], j["label"]), (1, "scrapeoff · rival"))
        self.assertEqual(set(j), {"schemaVersion", "label", "message", "color"})

    def test_file_stem(self):
        self.assertEqual(badge_file_stem("Ours v2 (Apify)"), "badge-ours-v2-apify")
        self.assertEqual(badge_file_stem("ăîș"), "badge-scraper")
        stem = badge_file_stem("x" * 100)
        self.assertTrue(re.fullmatch(r"badge-[a-z0-9-]{1,40}", stem))
        self.assertTrue(re.fullmatch(r"badge-[a-z0-9-]{1,40}", badge_file_stem("a" * 39 + " b")))

    def test_svg_parses_escapes_and_fits(self):
        long_name = "W" * 15 + EVIL[:15]
        rep = report(names=(long_name, "x"), per_in=123.45)
        for name in rep["scrapers"]:
            svg = badge_svg(rep, name)
            root = ET.fromstring(svg)
            ns = "{http://www.w3.org/2000/svg}"
            self.assertIsNotNone(root.find(ns + "title"))
            self.assertIn("aria-label", root.attrib)
            self.assertNotIn("<script", svg)
            self.assertNotRegex(svg, r"href|url\(|@import|<image|<use")
            rects = root.findall(ns + "rect")
            label_w, msg_w = float(rects[0].get("width")) - float(rects[1].get("width")), float(rects[1].get("width"))
            texts = root.find(ns + "g").findall(ns + "text")
            self.assertLessEqual(float(texts[1].get("textLength")), label_w)
            self.assertLessEqual(float(texts[3].get("textLength")), msg_w)
            self.assertEqual(texts[1].text, "scrapeoff · " + name)
        self.assertIn("$123.45/1k", badge_message(rep, "x"))
        self.assertGreaterEqual(text_width("W" * 30), 30 * 11)

    def test_contrast(self):
        for c in list(COLORS.values()) + [LABEL_COLOR]:
            self.assertGreaterEqual(contrast(c, "#ffffff"), 4.5, c)
        for p in PALETTE.values():
            for fg, bg in (("fg", "bg"), ("muted", "bg"), ("fg", "head"), ("muted", "head"), ("warn_fg", "warn_bg")):
                self.assertGreaterEqual(contrast(p[fg], p[bg]), 4.5, (fg, bg, p))


class Html(unittest.TestCase):
    def check_page(self, page):
        self.assertNotIn("<script", page)
        self.assertNotRegex(page, r"src=|href=|url\(|@import")
        p = Collect()
        p.feed(page)
        p.close()
        self.assertIn("table", p.tags)

    def test_pair_escaped(self):
        rep = report(names=("ours", EVIL))
        rep["complete"] = False
        page = render_html(rep)
        self.check_page(page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("Incomplete test", page)
        self.assertIn("plain B value", page)
        self.assertIn("in1 &lt;script&gt;", page)  # unresolved input shown by its value

    def test_majority_and_null(self):
        page = render_html(report(names=("a", "b", "c")))
        self.check_page(page)
        self.assertIn("dev c", page)
        page = render_html(report(names=("solo",)))
        self.check_page(page)
        self.assertIn("one scraper", page)

    def test_ungraded_and_cap(self):
        many = [{"index": i, "state": "missed", "resolved": 0, "errors": []} for i in range(60)]
        page = render_html(report(letter=None, inputs=many))
        self.assertIn("ungraded: 6 inputs", page)
        self.assertIn("and 10 more", page)

    def test_missing_and_unknown_keys(self):
        for rep in ({}, {"scrapers": {"x": {}}}, {"scrapers": {"x": {"grade": None, "cost": None}}, "runs": [None, {}],
                     "disagreement": {"mode": "pair"}, "inputs": None}):
            self.check_page_lenient(render_html(rep))
            render_markdown(rep)
        rep = report()
        rep["future_key"] = {"a": [1, 2]}
        rep["scrapers"]["ours"]["new_measure"] = 3
        rep["runs"][0]["extra"] = "z"
        self.check_page(render_html(rep))
        render_markdown(rep)

    def check_page_lenient(self, page):
        self.assertNotIn("<script", page)
        Collect().feed(page)


class Markdown(unittest.TestCase):
    def test_table_and_escape(self):
        rep = report(names=("a|b", "c"))
        md = render_markdown(rep)
        self.assertIn("a\\|b", md)
        self.assertNotIn("<script", md)
        self.assertIn("sha256:rows", md)
        header = [l for l in md.splitlines() if l.startswith("| Scraper")][0]
        for line in [l for l in md.splitlines() if l.startswith("| ")]:
            self.assertEqual(len(re.findall(r"(?<!\\)\|", line)), len(re.findall(r"(?<!\\)\|", header)), line)

    def test_unresolved_cap(self):
        many = [{"index": i, "state": "partial", "resolved": 1, "errors": ["boom"]} for i in range(25)]
        md = render_markdown(report(names=("solo",), inputs=many))
        self.assertIn("and 5 more", md)
        self.assertEqual(md.count("partial"), 20)


if __name__ == "__main__":
    unittest.main()
