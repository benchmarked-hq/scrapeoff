"""Launch condition 9: contrast >= 4.5:1 (light + dark), long names / big cost not cut, valid SVG, 0 outside requests.
Colours are parsed from the generated page and badge code, so this keeps guarding them."""
import json
import re
import unittest
import xml.etree.ElementTree as ET

from scrapeoff import badge, html


def lum(hex_):
    """WCAG relative luminance of #rrggbb."""
    c = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    """WCAG contrast ratio of two #rrggbb colours."""
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def page_vars():
    """CSS variables of the light and the dark style, read from the generated CSS."""
    css = html._css()
    light = dict(re.findall(r"--(\w+):(#[0-9a-fA-F]{6})", css.split("@media")[0]))
    dark = dict(re.findall(r"--(\w+):(#[0-9a-fA-F]{6})", css.split("@media")[1].split("}")[0]))
    return light, dark


def rep(name="ours", usd=0.3, letter="A"):
    return {"bench": {"mode": "detail"}, "scrapers": {name: {
        "grade": {"letter": letter}, "coverage": {"numerator": 98, "denominator": 100},
        "cost": {"basis": "billed", "per_1k_inputs_usd": usd, "resolved_inputs": 100}}}}


class Contrast(unittest.TestCase):
    def test_page_text_pairs(self):
        for style in page_vars():
            self.assertEqual(set(style), {"fg", "bg", "mu", "hd", "wf", "wb", "card", "rule", "acc", "trk", "bad"})
            # body, muted, card text, chips (hd), accent wordmark, bad-value text, warning box
            for fg, bg in [("fg", "bg"), ("mu", "bg"), ("fg", "hd"), ("mu", "hd"), ("wf", "wb"), ("fg", "card"),
                           ("mu", "card"), ("acc", "bg"), ("acc", "card"), ("bad", "hd"), ("bad", "card")]:
                self.assertGreaterEqual(ratio(style[fg], style[bg]), 4.5, (fg, bg, style))

    def test_grade_tile_letters(self):
        for letter, color in badge.COLORS.items():
            # the letter on the dark scoreboard tile (both halves), the ungraded dash too
            for tile in (html.TILE_TOP, "#1C2026"):
                self.assertGreaterEqual(ratio(html.on_dark(color), tile), 4.5, letter)
        self.assertGreaterEqual(ratio(html.TILE_OFF_FG, html.TILE_TOP), 4.5)

    def test_grade_chip_and_badges(self):
        for letter, color in badge.COLORS.items():
            self.assertGreaterEqual(ratio("#ffffff", color), 4.5, letter)  # badge message
        self.assertGreaterEqual(ratio("#ffffff", badge.LABEL_COLOR), 4.5)
        self.assertIn(html.on_dark(badge.COLORS["A"]), html.render_html(rep()))  # the tile really uses this colour


class Svg(unittest.TestCase):
    def check(self, svg):
        root = ET.fromstring(svg)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        w, h = root.get("width"), root.get("height")
        self.assertTrue(w and h)
        self.assertEqual(root.get("viewBox"), f"0 0 {w} {h}")
        return root, int(w)

    def test_valid_all_grades(self):
        for letter in list(badge.COLORS)[:-1] + [None]:
            self.check(badge.badge_svg(rep(letter=letter), "ours"))

    def test_long_name_big_cost_fits(self):
        name = "x" * 15 + "W" * 15  # 30 chars, wide letters
        r = rep(name, 123.45)
        r["scrapers"]["b"] = r["scrapers"][name]
        svg = badge.badge_svg(r, name)
        root, w = self.check(svg)
        self.assertIn("$123.45/1k", svg)
        self.assertIn(name, svg)
        rects = root.findall("{http://www.w3.org/2000/svg}rect")
        lw, mw = int(rects[1].get("x")), int(rects[1].get("width"))
        label, msg = badge.badge_label(r, name), badge.badge_message(r, name)
        self.assertEqual(lw + mw, w)
        self.assertLessEqual(badge.text_width(label) + 2 * badge.PAD, lw + 1)
        self.assertLessEqual(badge.text_width(msg) + 2 * badge.PAD, mw + 1)


class NoOutside(unittest.TestCase):
    def test_no_external_reference(self):
        page = html.render_html(rep())
        self.assertIsNone(re.search(r"(src|href)\s*=|url\(|@import|<script|<link|https?://", page, re.I))
        self.assertNotIn("http", badge.badge_svg(rep(), "ours").replace("http://www.w3.org/2000/svg", ""))


if __name__ == "__main__":
    unittest.main()
