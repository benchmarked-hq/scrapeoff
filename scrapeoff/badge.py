"""Badges, a view of report.json: one shields-like SVG and one shields.io endpoint JSON per scraper."""
from __future__ import annotations

import re
from xml.sax.saxutils import escape as _xml_escape

# White text sits on every one of these; each has WCAG contrast >= 4.5:1 with #ffffff (asserted in the tests).
COLORS = {"A": "#1a7f37", "B": "#3f7a00", "C": "#7a6300", "D": "#9a5b00", "E": "#c2410c", "F": "#b91c1c",
          None: "#57606a"}
LABEL_COLOR = "#3d444d"
FONT_PX = 11
PAD = 7  # space left and right of each text, px

# Verdana 11px advance widths in px, rounded up; anything not listed counts as a wide glyph.
_W = {" ": 3.9, ".": 3.9, ",": 3.9, ":": 4.7, ";": 4.7, "/": 4.9, "\\": 4.9, "$": 7.0, "%": 12.0, "·": 4.0,
      "-": 4.7, "_": 7.0, "=": 9.2, "+": 9.2, "(": 5.5, ")": 5.5, "[": 5.5, "]": 5.5, "{": 7.0, "}": 7.0,
      "&": 8.0, "@": 11.0, "#": 9.2, "'": 3.0, '"': 5.0, "<": 9.2, ">": 9.2, "?": 6.0, "!": 4.7, "*": 7.0,
      "~": 9.2, "|": 5.0, "^": 9.2, "`": 7.0,
      "a": 6.7, "b": 7.0, "c": 5.9, "d": 7.0, "e": 6.7, "f": 3.9, "g": 7.0, "h": 7.1, "i": 3.1, "j": 3.8,
      "k": 6.6, "l": 3.1, "m": 10.9, "n": 7.1, "o": 6.8, "p": 7.0, "q": 7.0, "r": 4.8, "s": 5.8, "t": 4.5,
      "u": 7.1, "v": 6.6, "w": 9.1, "x": 6.6, "y": 6.6, "z": 5.9,
      "A": 7.6, "B": 7.6, "C": 7.7, "D": 8.5, "E": 7.0, "F": 6.4, "G": 8.6, "H": 8.3, "I": 4.7, "J": 5.0,
      "K": 7.7, "L": 6.2, "M": 9.5, "N": 8.3, "O": 8.7, "P": 6.7, "Q": 8.7, "R": 7.7, "S": 7.6, "T": 6.9,
      "U": 8.1, "V": 7.6, "W": 11.2, "X": 7.6, "Y": 6.9, "Z": 7.6}
_W.update({d: 7.0 for d in "0123456789"})
_WIDE = 12.0


def text_width(s: str) -> float:
    """Estimated rendered width of s in Verdana 11px, with a 6 % margin so real fonts never come out wider."""
    return round(sum(_W.get(ch, _WIDE) for ch in s) * 1.06, 1)


def badge_file_stem(name) -> str:
    """File name without extension for a scraper's badge: `badge-<slug>`, slug [a-z0-9-], at most 40 chars."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40].strip("-")
    return "badge-" + (slug or "scraper")


def badge_stems(names) -> dict:
    """Scraper name -> unique file stem (a later clash gets -2, -3: "A b" and "a-b" never overwrite each other)."""
    out, used = {}, set()
    for n in names:
        stem = base = badge_file_stem(n)
        k = 2
        while stem in used:
            stem, k = f"{base}-{k}", k + 1
        used.add(stem)
        out[n] = stem
    return out


def fmt_usd(v) -> str:
    """Dollar amount: 2 decimals from $0.10 up, else 2 significant digits ($0.0045)."""
    v = float(v)
    if v >= 0.1 or v <= 0:
        return f"${max(v, 0.0):,.2f}"
    s = f"{v:#.2g}"  # '#' keeps the trailing zero: 0.020, not 0.02
    if "e" in s:  # very small: write it out
        mant, exp = s.split("e")
        s = f"{v:.{max(0, -int(exp) + len(mant.replace('.', '')) - 1)}f}"
    return "$" + s


def _d(x) -> dict:
    return x if isinstance(x, dict) else {}


def coverage_pct(measure) -> int | None:
    """Coverage as a whole percent, always rounded down (99.6 % -> 99, never a false 100)."""
    m = _d(measure)
    num, den = m.get("numerator"), m.get("denominator")
    if isinstance(num, int) and isinstance(den, int) and not isinstance(num, bool) and den > 0:
        return 100 * num // den
    v = m.get("value")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return int(v * 100 + 1e-9)
    return None


def badge_cost(rep: dict, name: str) -> tuple[float | None, int | None]:
    """Cost per 1k for the badge and its n: detail mode per resolved inputs, list mode per good rows; cost only when billed."""
    s = _d(_d(rep.get("scrapers")).get(name))
    cost = _d(s.get("cost"))
    if _d(rep.get("bench")).get("mode") == "list":
        usd, n = cost.get("per_1k_good_rows_usd"), _d(s.get("rows")).get("good")
    else:
        usd, n = cost.get("per_1k_inputs_usd"), cost.get("resolved_inputs")
    if cost.get("basis") != "billed" or not isinstance(usd, (int, float)) or isinstance(usd, bool):
        usd = None
    return usd, (n if isinstance(n, int) and not isinstance(n, bool) else None)


def _letter(rep: dict, name: str):
    letter = _d(_d(_d(rep.get("scrapers")).get(name)).get("grade")).get("letter")
    return letter if letter in COLORS and letter is not None else None


def badge_label(rep: dict, name: str) -> str:
    """`scrapeoff` when the report has one scraper, else `scrapeoff · <name>`."""
    return "scrapeoff" if len(_d(rep.get("scrapers"))) <= 1 else f"scrapeoff · {name}"


def badge_message(rep: dict, name: str) -> str:
    """Badge text, e.g. `A · 98% covered · $0.30/1k · n=100` (`A?` when provisional)."""
    s = _d(_d(rep.get("scrapers")).get(name))
    letter = _letter(rep, name)
    provisional = bool(_d(s.get("grade")).get("provisional"))
    head = (f"{letter}?" if provisional else letter) if letter else "ungraded"
    parts = [head]
    cov = coverage_pct(s.get("coverage"))
    if cov is not None:
        parts.append(f"{cov}% covered")
    usd, n = badge_cost(rep, name)
    if usd is not None:
        parts.append(f"{fmt_usd(usd)}/1k")
    if n is not None:
        parts.append(f"n={n}")
    return " · ".join(parts)


def badge_color(rep: dict, name: str) -> str:
    """Message background: one color per grade letter, gray when ungraded."""
    return COLORS[_letter(rep, name)]


def badge_svg(rep: dict, name: str) -> str:
    """Flat shields-like SVG, self-contained (no external or internal url references)."""
    label, msg = badge_label(rep, name), badge_message(rep, name)
    lt, mt = text_width(label), text_width(msg)
    lw, mw = round(lt + 2 * PAD), round(mt + 2 * PAD)
    w, h = lw + mw, 20
    title = _xml_escape(f"{label}: {msg}", {'"': "&quot;"})
    color = badge_color(rep, name)

    def text(x, tl, s):
        e = _xml_escape(s)
        return (f'<text x="{x}" y="15" fill="#010101" fill-opacity=".3" textLength="{tl}" lengthAdjust="spacing">{e}</text>'
                f'<text x="{x}" y="14" textLength="{tl}" lengthAdjust="spacing">{e}</text>')

    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{title}">'
            f'<title>{title}</title>'
            f'<rect width="{w}" height="{h}" rx="3" fill="{LABEL_COLOR}"/>'
            f'<rect x="{lw}" width="{mw}" height="{h}" rx="3" fill="{color}"/>'
            f'<rect x="{lw}" width="4" height="{h}" fill="{color}"/>'
            f'<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" '
            f'text-rendering="geometricPrecision" font-size="{FONT_PX}">'
            + text(lw / 2, lt, label) + text(lw + mw / 2, mt, msg) +
            '</g></svg>\n')


def badge_json(rep: dict, name: str) -> dict:
    """shields.io endpoint document for the same badge."""
    return {"schemaVersion": 1, "label": badge_label(rep, name), "message": badge_message(rep, name),
            "color": badge_color(rep, name).lstrip("#")}
