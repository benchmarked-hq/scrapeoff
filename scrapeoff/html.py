"""report.html, a view of report.json in the Benchmarked look: one self-contained page (inline CSS and SVG, no JS, no external references)."""
from __future__ import annotations

import re
from html import escape as _escape

from .badge import COLORS, badge_cost, fmt_usd

UNRESOLVED_CAP = 50
# Text/background pairs used by the page; each must reach WCAG 4.5:1 (asserted in the tests).
PALETTE = {"light": {"fg": "#15181C", "bg": "#FAFAF7", "muted": "#565B63", "head": "#F0F0EA", "card": "#FFFFFF",
                     "rule": "#DADAD2", "acc": "#C2410C", "trk": "#E4E4DE", "bad": "#B91C1C",
                     "warn_fg": "#4d2d00", "warn_bg": "#fff1b8"},
           "dark": {"fg": "#FAFAF7", "bg": "#15181C", "muted": "#A3A8B0", "head": "#22262D", "card": "#1C2026",
                    "rule": "#2A2F36", "acc": "#FF8A4C", "trk": "#2A2F36", "bad": "#FF7B72",
                    "warn_fg": "#f2cc60", "warn_bg": "#3a2d00"}}


def _d(x) -> dict:
    return x if isinstance(x, dict) else {}


def _l(x) -> list:
    return x if isinstance(x, list) else []


def e(v) -> str:
    """HTML-escaped text of any value; None becomes a dash."""
    return "–" if v is None else _escape(str(v), quote=True)


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def pct(measure) -> str:
    """A measure (or a bare share) as a percent with one decimal."""
    v = measure.get("value") if isinstance(measure, dict) else measure
    return f"{v * 100:.1f}%" if _num(v) else "–"


def usd(v) -> str:
    return fmt_usd(v) if _num(v) else "–"


def _resolve_inputs_view(rep: dict, names: list[str], cap: int, base_dir=None):
    """Return an InputsView from rep._inputs_view or base_dir/inputs.jsonl.gz when per-input data is out-of-line."""
    view = getattr(rep, "_inputs_view", None)
    if view is not None:
        return view
    if base_dir is None:
        return None
    inp_meta = _d(rep.get("inputs"))
    if isinstance(inp_meta.get("values"), list):
        return None
    inp_file = inp_meta.get("file")
    if not isinstance(inp_file, str) or not inp_file:
        return None
    from pathlib import Path
    from .report import read_inputs_for_views
    base = Path(base_dir).resolve()
    p = (base / inp_file).resolve()
    if p.parent != base or not p.is_file():
        return None
    need: set[int] = set()
    for n in names:
        for x in _l(_d(_d(_d(rep.get("scrapers")).get(n)).get("fake_rows")).get("examples")):
            if isinstance(x, dict) and isinstance(x.get("input_index"), int):
                need.add(x["input_index"])
    for r in _l(rep.get("runs")):
        if isinstance(r, dict) and isinstance(r.get("input_index"), int):
            need.add(r["input_index"])
    try:
        return read_inputs_for_views(p, names, cap=cap, need_indices=need)
    except Exception:
        return None


def input_value(rep: dict, index, inputs_view=None) -> str:
    """The input text for an input index, or the index itself when unknown."""
    if isinstance(index, int) and not isinstance(index, bool):
        view = inputs_view if inputs_view is not None else getattr(rep, "_inputs_view", None)
        if view is not None:
            got = view.get_value(index)
            if got is not None:
                return str(got)
        vals = _l(_d(rep.get("inputs")).get("values"))
        if 0 <= index < len(vals):
            v = vals[index]
            return str(v.get("value")) if isinstance(v, dict) else str(v)
    return f"#{index}" if index is not None else "–"


def format_grade_letter(g: dict) -> str | None:
    letter = _d(g).get("letter")
    if not letter:
        return None
    return f"{letter}?" if _d(g).get("provisional") else str(letter)


def format_grade_band(g: dict) -> str:
    gb = _d(_d(g).get("grade_band"))
    lo, hi = gb.get("low"), gb.get("high")
    if lo and hi:
        return f"{lo}–{hi}"
    return ""


def report_profile(rep: dict) -> str | None:
    """Return the configured fit profile of a report ('strict'|'realtime'|'bulk'), or None."""
    rep = _d(rep)
    p = _d(rep.get("grade")).get("profile")
    if p is None:
        p = _d(_d(rep.get("config")).get("grade")).get("profile")
    return p if p in ("strict", "realtime", "bulk") else None


def format_fit_text(fit: dict, *, provisional: bool = False, profile: str | None = None, markdown: bool = False) -> str:
    """Compact summary of the three fit profiles: 'S:B R:C K:A' (with '?' if provisional, highlight if profile set)."""
    fit = _d(fit)
    if not fit:
        return ""
    has_any = any(bool(_d(fit.get(k)).get("letter")) for k in ("strict", "realtime", "bulk"))
    if not has_any:
        return ""
    bits: list[str] = []
    for key, code in (("strict", "S"), ("realtime", "R"), ("bulk", "K")):
        entry = _d(fit.get(key))
        ltr = entry.get("letter")
        disp = (f"{ltr}?" if provisional else str(ltr)) if ltr else "—"
        tok = f"{code}:{disp}"
        if profile == key:
            tok = f"**{tok}**" if markdown else f"[{tok}]"
        bits.append(tok)
    return " ".join(bits)


def _fmt_ipm(v) -> str:
    if not _num(v):
        return "–"
    fv = float(v)
    if fv >= 1000:
        return f"{fv / 1000:.1f}k/m"
    return f"{fv:.1f}/m"


def _tile_num(v: float, unit: str = "") -> str:
    """At most 5 characters for a sub-grade tile: 65.3 -> 65, 5952 -> 6.0k, 26433 -> 26k, 0.015 -> .015."""
    if v >= 10000:
        return f"{v / 1000:.0f}k"
    if v >= 1000:
        return f"{v / 1000:.1f}k"
    if v >= 10:
        return f"{v:.0f}"
    if v == 0:
        return f"{unit}0"
    t = f"{v:.3g}"
    t = t[1:] if t.startswith("0.") else t
    return (unit + t) if len(unit + t) <= 5 else t


def format_axes_text(axes: dict, *, ipm=None) -> str:
    """Compact single-line summary of the 6 Formula 3 sub-grades for Markdown and CLI."""
    axes = _d(axes)
    if not axes:
        return ""
    left: list[str] = []
    for key, label in (("cov", "COV"), ("int", "INT"), ("fld", "FLD"), ("stb", "STB")):
        ax = _d(axes.get(key))
        ltr = ax.get("letter")
        sc = ax.get("score")
        if ltr and _num(sc):
            left.append(f"{label}:{ltr} {round(float(sc))}")
        elif ltr:
            left.append(f"{label}:{ltr}")
    right: list[str] = []
    spd = _d(axes.get("spd"))
    if spd:
        scls = spd.get("speed_class") or "none"
        sltr = spd.get("letter")
        ssc = spd.get("score")
        raw_ipm = ipm if _num(ipm) else spd.get("inputs_per_min")
        note = spd.get("note")
        lbl = f"SPD[{scls}]" if scls != "none" else "SPD"
        if sltr and _num(ssc):
            bits = f"{lbl}:{sltr} {round(float(ssc))}"
            extra = [x for x in (_fmt_ipm(raw_ipm) if _num(raw_ipm) else None, note) if x]
            if extra:
                bits += f" ({', '.join(extra)})"
        else:
            extra = [x for x in (_fmt_ipm(raw_ipm) if _num(raw_ipm) else None, note) if x]
            bits = f"{lbl}:—" + (f" ({', '.join(extra)})" if extra else "")
        right.append(bits)
    cst = _d(axes.get("cst"))
    if cst:
        disp = cst.get("display") or cst.get("letter") or "?"
        right.append(f"CST:{disp}" + (f" ({cst['reason']})" if cst.get("reason") else ""))
    if left and right:
        return " ".join(left) + " | " + " ".join(right)
    return " ".join(left + right)


def summary_cells(rep: dict, name: str) -> list[str]:
    """Plain-text cells of one summary row (not escaped), shared with report.md."""
    s = _d(_d(rep.get("scrapers")).get(name))
    g = _d(s.get("grade"))
    disp_letter = format_grade_letter(g)
    if disp_letter:
        band = format_grade_band(g)
        if _num(g.get("score")):
            grade = f"{disp_letter} ({g['score']}, {band})" if band else f"{disp_letter} ({g['score']})"
        else:
            grade = disp_letter
    else:
        grade = "ungraded" + (f": {g['reason'].removeprefix('ungraded: ')}" if isinstance(g.get("reason"), str) else "")
    cost = _d(s.get("cost"))
    per, _n = badge_cost(rep, name)
    unit = "good rows" if _d(rep.get("bench")).get("mode") == "list" else "inputs"
    key = "per_1k_good_rows_usd" if unit == "good rows" else "per_1k_inputs_usd"
    raw = cost.get(key) if per is None else per
    if _num(raw):
        c = f"{fmt_usd(raw)} / 1k {unit} ({cost.get('basis') or 'no basis'})"
        if cost.get("small_sample"):
            c += f" (n={cost.get('resolved_inputs')})"
    else:
        c = "–"
    fake = _d(s.get("fake_rows"))
    fake_n = _d(s.get("rows")).get("fake")
    ipm = _d(s.get("speed")).get("inputs_per_min")
    return [str(name), grade, pct(s.get("coverage")), pct(s.get("good_rows")), pct(s.get("fields_filled")),
            pct(_d(s.get("stability")).get("value")),
            f"{fake_n if fake_n is not None else '–'} ({pct(fake)})", c,
            f"{ipm:.1f}" if _num(ipm) else "–", str(s.get("label") or "–")]


SUMMARY_HEAD = ["Scraper", "Grade", "Coverage", "Good rows", "Fields filled", "Stability", "Fake rows", "Cost",
                "Inputs/min", "Label"]

MONO = 'ui-monospace,"SF Mono",Menlo,Consolas,"DejaVu Sans Mono",monospace'
SANS = 'system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif'
# The scoreboard tile is dark in both themes; its letters are the grade colours lightened until they read on it.
TILE_TOP, TILE_OFF_FG = "#22262D", "#A3A8B0"
# The "flap" logo (docs/poze/logo-64.svg), inline; no xmlns needed inside HTML.
LOGO = ('<svg width="40" height="40" viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="12" fill="#15181C"/>'
        '<rect x="6" y="6" width="52" height="25" rx="5" fill="#2A2F36"/><rect x="6" y="33" width="52" height="25" rx="5" fill="#2A2F36"/>'
        '<path transform="translate(17.42 51) scale(0.046 -0.046)" d="M18 0 202 700H432L616 0H480L442 154H192L154 0ZM223 276H411L326 617H308Z" fill="#FF8A4C"/>'
        '<rect x="4" y="31" width="56" height="2" fill="#15181C"/><circle cx="6" cy="32" r="2" fill="#5B6068"/>'
        '<circle cx="58" cy="32" r="2" fill="#5B6068"/></svg>')

_VARS = {"fg": "fg", "bg": "bg", "mu": "muted", "hd": "head", "wf": "warn_fg", "wb": "warn_bg", "card": "card",
         "rule": "rule", "acc": "acc", "trk": "trk", "bad": "bad"}

_STATIC_CSS = """
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 %(sans)s;overflow-wrap:anywhere}
.wrap{max-width:76rem;margin:0 auto;padding:2rem 1.25rem 3rem}
code{font-family:%(mono)s;font-size:.92em}
.wm{display:flex;align-items:center;gap:.7rem}
.wm svg{flex:none;display:block;border-radius:19%%;box-shadow:0 0 0 1px var(--rule)}
.wmt{font:700 1.7rem/1 %(sans)s;letter-spacing:-.04em}.wmt span{color:var(--acc)}
h1{font-size:clamp(1.6rem,3.2vw,2.4rem);line-height:1.1;letter-spacing:-.03em;margin:1.4rem 0 .5rem;text-wrap:balance}
.sub{margin:0;color:var(--mu);font-size:.9rem}
.warn{color:var(--wf);background:var(--wb);padding:.6rem .8rem;border-radius:8px;font-weight:600;margin:1rem 0 0}
h2{font:600 .78rem/1 %(mono)s;letter-spacing:.08em;text-transform:uppercase;color:var(--mu);margin:2.6rem 0 .9rem;
padding-top:1rem;border-top:1px solid var(--rule)}
h3{font-size:.95rem;margin:0 0 .5rem;line-height:1.3}
.mu{color:var(--mu)}
.cards,.dgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(16rem,1fr));gap:1rem}
.cards{margin-top:2rem}.dgrid{grid-template-columns:repeat(auto-fill,minmax(20rem,1fr))}
.card{background:var(--card);border:1px solid var(--rule);border-radius:12px;padding:1.1rem;min-width:0}
.card h3 small{display:block;font-weight:400;color:var(--mu);font-size:.78rem}
.gr{display:flex;gap:1rem;align-items:center;margin:.8rem 0 1rem}
.tile{flex:none;width:4.6rem;height:5.6rem;border-radius:10px;background:linear-gradient(#22262D 0 49%%,#0E1013 49%% 51%%,#1C2026 51%%);
box-shadow:inset 0 0 0 1px #2A2F36;display:grid;place-items:center;font:700 3.2rem/1 %(mono)s;color:%(off)s}
.tile.prov{font-size:2.4rem}
.sc{min-width:0}.sc b{display:block;font:700 1.9rem/1 %(mono)s}.sc span,.why{font-size:.82rem;color:var(--mu)}
.axes{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:.3rem;margin:.2rem 0 .9rem}
.ax{background:#22262D;border:1px solid #2A2F36;border-radius:7px;padding:.3rem .2rem;text-align:center;min-width:0}
.ax small{display:block;font:600 .62rem/1.1 %(mono)s;color:#A3A8B0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ax b{display:block;font:700 .95rem/1.25 %(mono)s;color:#FAFAF7}
.ax em{display:block;font:400 .62rem/1.1 %(mono)s;font-style:normal;color:#A3A8B0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fits{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.3rem;margin:-.55rem 0 .9rem}
.fit{display:flex;flex-direction:column;align-items:center;gap:.05rem;background:#22262D;border:1px solid #2A2F36;border-radius:7px;padding:.28rem .2rem;min-width:0;text-align:center}
.fit.hi{border-color:var(--acc);box-shadow:inset 0 0 0 1px var(--acc)}
.fit small{display:block;max-width:100%%;font:600 .62rem/1.1 %(mono)s;color:#A3A8B0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fit.hi small{color:#FAFAF7}
.fit b{font:700 .95rem/1.25 %(mono)s;color:#FAFAF7;white-space:nowrap}
.m{margin:.6rem 0}
.ml{display:flex;justify-content:space-between;gap:.5rem;font-size:.82rem;color:var(--mu)}
.ml b{color:var(--fg);font:600 .82rem %(mono)s;white-space:nowrap}
.tr{height:.5rem;border-radius:99px;background:var(--trk);overflow:hidden;margin-top:.25rem}
.tr i{display:block;height:100%%;background:var(--acc);border-radius:99px}.tr i.bad{background:var(--bad)}
.cost{margin-top:1rem;padding-top:.8rem;border-top:1px solid var(--rule);font-size:.82rem;color:var(--mu)}
.cost b{display:block;color:var(--fg);font:700 1.15rem/1.25 %(mono)s}.cost p{margin:.25rem 0 0}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
.mx{display:grid;grid-template-columns:minmax(7rem,14rem) repeat(var(--n),minmax(8rem,1fr));gap:.7rem 1rem;align-items:center;
min-width:min-content;background:var(--card);border:1px solid var(--rule);border-radius:12px;padding:1rem}
.mh{font-weight:600;font-size:.85rem;align-self:end}.mf{font:.85rem %(mono)s}.mf small{display:block;color:var(--mu);font-size:.72rem}
.mc{display:flex;align-items:center;gap:.5rem}.mc .tr{flex:1;margin:0}
.mc b{font:.78rem %(mono)s;min-width:3.6rem;text-align:right;font-weight:600}
.chips{display:flex;flex-wrap:wrap;gap:.4rem;margin-top:.8rem}
.chip{display:inline-flex;flex-wrap:wrap;align-items:baseline;gap:.15rem .4rem;max-width:100%%;background:var(--hd);
border:1px solid var(--rule);border-radius:8px;padding:.25rem .55rem;font-size:.8rem}
.chip b{font:600 .78rem %(mono)s}.chip .v{font-family:%(mono)s;min-width:0;max-width:22rem;display:-webkit-box;
-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.chip em{color:var(--mu);font-style:normal}.chip .bad{color:var(--bad)}.chip small{color:var(--mu)}
.fk{margin-top:.6rem;padding-top:.6rem;border-top:1px solid var(--rule);font-size:.85rem}.fk:first-of-type{border-top:0;padding-top:0}
details{margin-top:.8rem}summary{cursor:pointer;color:var(--mu);font-size:.85rem}
.runs{background:var(--card);border:1px solid var(--rule);border-radius:12px;padding:.8rem 1rem;margin-top:2.6rem}
.runs summary{font:600 .78rem %(mono)s;letter-spacing:.08em;text-transform:uppercase}
table{border-collapse:collapse;font-size:.8rem;margin-top:.6rem}
th,td{border-bottom:1px solid var(--rule);padding:.3rem .6rem;text-align:left;vertical-align:top;max-width:24rem}
th{background:var(--hd);white-space:nowrap}
footer{margin-top:2.6rem}
.id{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;font:.75rem/1.5 %(mono)s;color:var(--mu);margin:0}
.id dd{margin:0}.id code{font-size:1em}
.note{font-size:.78rem;color:var(--mu);margin:1rem 0 0}
.evbox{background:var(--card);border:1px solid var(--rule);border-radius:12px;padding:1rem}
.evbox input[type=radio]{position:absolute;opacity:0;pointer-events:none}
.evtabs{display:flex;flex-wrap:wrap;gap:.4rem;margin-bottom:.8rem}
.evtabs label{cursor:pointer;padding:.3rem .65rem;border-radius:8px;border:1px solid var(--rule);background:var(--hd);color:var(--fg);font:600 .8rem %(mono)s}
#evf-all:checked ~ .evtabs label[for=evf-all],
#evf-failed:checked ~ .evtabs label[for=evf-failed],
#evf-fake:checked ~ .evtabs label[for=evf-fake],
#evf-disagree:checked ~ .evtabs label[for=evf-disagree]{border-color:var(--acc);color:var(--acc)}
#evf-failed:checked ~ .evlist .ev-item:not(.ev-failed),
#evf-fake:checked ~ .evlist .ev-item:not(.ev-fake),
#evf-disagree:checked ~ .evlist .ev-item:not(.ev-disagree){display:none}
.ev-item{border-top:1px solid var(--rule);padding:.5rem 0;margin:0}
.ev-item:first-child{border-top:0;padding-top:0}
.ev-item summary{display:flex;flex-wrap:wrap;gap:.4rem;align-items:baseline;color:var(--fg);font-size:.84rem}
.ev-body{margin:.5rem 0 0;padding:.6rem;background:var(--hd);border-radius:8px;font-size:.8rem}
.ev-pre{margin:.4rem 0 0;padding:.5rem;background:var(--bg);border:1px solid var(--rule);border-radius:6px;font:.76rem/1.4 %(mono)s;white-space:pre-wrap;max-height:14rem;overflow:auto}
.wd-del{background:var(--wb);color:var(--wf);text-decoration:line-through;padding:0 .15rem;border-radius:3px}
.wd-ins{background:var(--card);color:var(--acc);text-decoration:underline;padding:0 .15rem;border-radius:3px;font-weight:600}
""" % {"sans": SANS, "mono": MONO, "off": TILE_OFF_FG}


def _hex_lum(h: str) -> float:
    """WCAG relative luminance of #rrggbb."""
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _ratio(a: str, b: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours."""
    hi, lo = sorted((_hex_lum(a), _hex_lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def on_dark(color: str) -> str:
    """A grade colour lightened toward white until it reads at 4.5:1 on the dark scoreboard tile."""
    for i in range(21):
        t = i / 20
        c = "#" + "".join(f"{round(int(color[k:k + 2], 16) * (1 - t) + 255 * t):02x}" for k in (1, 3, 5))
        if _ratio(c, TILE_TOP) >= 4.5:
            return c
    return "#ffffff"


def _css() -> str:
    """Light variables first, the dark set in one media query, then the static rules (the contrast test reads this order)."""
    def block(style):
        return ";".join(f"--{k}:{PALETTE[style][v]}" for k, v in _VARS.items())
    return (f":root{{color-scheme:light dark;{block('light')}}}\n"
            f"@media (prefers-color-scheme:dark){{:root{{{block('dark')}}}}}\n" + _STATIC_CSS)


def _table(head: list[str], rows: list[list[str]]) -> str:
    """A horizontally scrolling table; head and cells must already be escaped HTML."""
    h = "".join(f"<th>{c}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="scroll"><table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>'


def _bar(label, value, text, cls: str = "") -> str:
    """One labelled horizontal bar: label and value text above, the filled share below (empty when the value is missing)."""
    w = max(0.0, min(1.0, value)) * 100 if _num(value) else 0.0
    return (f'<div class="m"><div class="ml"><span>{e(label)}</span><b>{e(text)}</b></div>'
            f'<div class="tr"><i class="{cls}" style="width:{w:.1f}%"></i></div></div>')


def _chip(*parts: str, cls: str = "") -> str:
    """A small rounded label made of already-escaped HTML parts."""
    return f'<span class="chip {cls}">' + " ".join(parts) + "</span>"


def _header(rep: dict) -> str:
    b, m, inp = _d(rep.get("bench")), _d(rep.get("money")), _d(rep.get("inputs"))
    out = ['<header>', f'<div class="wm">{LOGO}<span class="wmt">scrape<span>off</span></span></div>',
           f"<h1>{e(b.get('name') or 'scrapeoff report')}</h1>"]
    if rep.get("complete") is False or rep.get("interrupted"):
        why = []
        if rep.get("interrupted"):
            why.append("it was interrupted (Ctrl-C)")
        if rep.get("complete") is False:
            why.append("not every planned run ran")
        out.append(f'<p class="warn" role="alert">Incomplete test: {e("; ".join(why))}. '
                   "The numbers below cover only what ran.</p>")
    gone = _d(inp.get("gone"))
    gone_cnt = gone.get("count")
    gone_share = gone.get("share")
    if _num(gone_share) and float(gone_share) > 0.20:
        out.append(
            f'<p class="warn" role="alert">High gone-input share: {e(gone_cnt)} of {e(inp.get("count"))} '
            f'inputs ({float(gone_share) * 100:.1f}%) were marked gone and excluded from coverage.</p>'
        )
    spent = (f"spent {usd(m.get('spent_usd'))}" + (f" of {usd(m.get('budget_usd'))} budget" if _num(m.get("budget_usd")) else "")
             if m.get("spent_usd") is not None else None)
    def _when(x):   # "2026-12-09T17:09:37.29+00:00" -> "9 Dec 2026 17:09"; anything else shown as given
        mt = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d:\d\d)", str(x))
        if not mt:
            return str(x)
        mon = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[int(mt.group(2)) - 1]
        return f"{int(mt.group(3))} {mon} {mt.group(1)} {mt.group(4)}"
    t0, t1 = rep.get("started_at"), rep.get("finished_at")
    dates = (_when(t0) + (" – " + (_when(t1)[-5:] if str(t0)[:10] == str(t1)[:10] else _when(t1)) if t1 else "") + " UTC") if t0 else ""
    gone_bit = (f"{gone_cnt} gone ({float(gone_share) * 100:.1f}%)" if (_num(gone_cnt) and gone_cnt > 0 and _num(gone_share)) else None)
    bits = [f"{b['mode']} mode" if b.get("mode") else None,
            f"key {b['key']}" if b.get("key") else None,
            f"{inp['count']} inputs" if inp.get("count") is not None else None,
            gone_bit,
            f"{b['repeats']} repeats" if b.get("repeats") is not None else None,
            f"{rep['runs_planned']} runs" if rep.get("runs_planned") is not None else None,
            dates or None, spent]
    out.append(f'<p class="sub">{e(" · ".join(x for x in bits if x))}</p></header>')
    return "\n".join(out)


def _axes_strip(axes: dict, *, ipm=None) -> str:
    axes = _d(axes)
    if not axes:
        return ""
    tiles: list[str] = []
    for key, label in (("cov", "COV"), ("int", "INT"), ("fld", "FLD"), ("stb", "STB")):
        ax = _d(axes.get(key))
        ltr = ax.get("letter")
        sc = ax.get("score")
        col = on_dark(COLORS[ltr]) if ltr in COLORS and ltr is not None else TILE_OFF_FG
        sub = f"{round(float(sc))}" if _num(sc) else "–"
        tiles.append(f'<div class="ax"><small>{e(label)}</small><b style="color:{col}">{e(ltr or "—")}</b><em>{e(sub)}</em></div>')
    spd = _d(axes.get("spd"))
    scls = spd.get("speed_class") or "none"
    slbl = f"SPD[{scls}]" if scls != "none" else "SPD"
    sltr = spd.get("letter")
    ssc = spd.get("score")
    raw_ipm = ipm if _num(ipm) else spd.get("inputs_per_min")
    scol = on_dark(COLORS[sltr]) if sltr in COLORS and sltr is not None else TILE_OFF_FG
    if sltr and _num(ssc):
        ssub = f"{round(float(ssc))}"
    elif _num(raw_ipm):
        ssub = _tile_num(float(raw_ipm))
        ssub = ssub + "/m" if len(ssub) <= 3 else ssub
    else:
        ssub = "–"
    stip = f' title="{e(_fmt_ipm(raw_ipm))} inputs per minute"' if _num(raw_ipm) else ""
    tiles.append(f'<div class="ax"{stip}><small>{e(slbl)}</small><b style="color:{scol}">{e(sltr or "—")}</b><em>{e(ssub)}</em></div>')
    cst = _d(axes.get("cst"))
    cltr = cst.get("letter")
    cdisp = cst.get("display") or cltr or "?"
    ccol = on_dark(COLORS[cltr]) if cltr in COLORS and cltr is not None else TILE_OFF_FG
    cv = cst.get("usd_per_1k_good_rows")
    csub = _tile_num(float(cv), "$") if _num(cv) else "–"
    ctip = f' title="{e(fmt_usd(cv))} per 1k good rows"' if _num(cv) else ""
    tiles.append(f'<div class="ax"{ctip}><small>CST</small><b style="color:{ccol}">{e(cdisp)}</b><em>{e(csub)}</em></div>')
    return '<div class="axes" aria-label="dimension sub-grades">' + "".join(tiles) + "</div>"


def _fit_strip(fit: dict, *, provisional: bool = False, profile: str | None = None) -> str:
    """3-chip row under the 6 sub-grade tiles: strict / realtime / bulk, letter, score on hover."""
    fit = _d(fit)
    if not fit:
        return ""
    chips: list[str] = []
    for key in ("strict", "realtime", "bulk"):
        entry = _d(fit.get(key))
        ltr = entry.get("letter")
        sc = entry.get("score")
        disp = (f"{ltr}?" if provisional else str(ltr)) if ltr else "—"
        col = on_dark(COLORS[ltr]) if ltr in COLORS and ltr is not None else TILE_OFF_FG
        tip_parts = [f"{key}: {sc}" if _num(sc) else f"{key}: ungraded"]
        caps = [str(c) for c in _l(entry.get("caps"))]
        if caps:
            tip_parts.append("; ".join(caps))
        note = entry.get("note")
        if isinstance(note, str) and note:
            tip_parts.append(note)
        cls = "fit hi" if profile == key else "fit"
        chips.append(
            f'<div class="{cls}" title="{e(" — ".join(tip_parts))}">'
            f'<small>{e(key)}</small><b style="color:{col}">{e(disp)}</b></div>'
        )
    return '<div class="fits" aria-label="fit grades">' + "".join(chips) + "</div>"


def _card(rep: dict, n: str) -> str:
    """One scraper card: grade tile, score, 6-axis strip (formula 3), measure bars, cost line and speed."""
    s = _d(_d(rep.get("scrapers")).get(n))
    g = _d(s.get("grade"))
    letter = g.get("letter")
    disp_letter = format_grade_letter(g)
    provisional = bool(g.get("provisional"))
    cells = summary_cells(rep, n)
    if letter in COLORS and letter is not None:
        aria = f"grade {letter} (provisional)" if provisional else f"grade {letter}"
        tcls = "tile prov" if provisional else "tile"
        tile = f'<div class="{tcls}" role="img" aria-label="{e(aria)}"><span style="color:{on_dark(COLORS[letter])}">{e(disp_letter)}</span></div>'
        band = format_grade_band(g)
        gb = _d(g.get("grade_band"))
        meta_bits = ["score"]
        if band:
            n_b = gb.get("n")
            meta_bits.append(f"CI {band}" + (f" (n={n_b})" if _num(n_b) else ""))
        if provisional:
            meta_bits.append("provisional")
        side = (f'<div class="sc"><b>{e(g.get("score"))}</b><span>{e(" · ".join(meta_bits))}</span></div>' if _num(g.get("score"))
                else '<div class="sc"><span>no score</span></div>')
    else:
        tile = f'<div class="tile" role="img" aria-label="ungraded"><span>{e(letter) if letter else "—"}</span></div>'
        reason = g.get("reason") if isinstance(g.get("reason"), str) else "ungraded"
        side = f'<div class="sc why">{e(reason)}</div>'
    axes_html = _axes_strip(g.get("axes"), ipm=_d(s.get("speed")).get("inputs_per_min"))
    fit_html = _fit_strip(g.get("fit"), provisional=provisional, profile=report_profile(rep))
    spd_note = _d(_d(g.get("axes")).get("spd")).get("note")
    fake_n = _d(s.get("rows")).get("fake")
    fk = _d(s.get("fake_rows"))
    bars = "".join([
        _bar("coverage", _d(s.get("coverage")).get("value"), pct(s.get("coverage"))),
        _bar("good rows", _d(s.get("good_rows")).get("value"), pct(s.get("good_rows"))),
        _bar("fields filled", _d(s.get("fields_filled")).get("value"), pct(s.get("fields_filled"))),
        _bar("stability", _d(s.get("stability")).get("value"), pct(_d(s.get("stability")).get("value"))),
        _bar(f"fake rows share ({fake_n if fake_n is not None else '–'})", fk.get("value"), pct(fk), "bad")])
    price, _sep, rest = cells[7].partition(" / ")
    cost = (f"<b>{e(price)}</b><p>{e('per ' + rest)}</p>" if rest else f"<b>{e(price)}</b>")
    label = f"<small>{e(cells[9])}</small>" if cells[9] != "–" else ""
    ipm_txt = f"{cells[8]} inputs/min" + (f" ({spd_note})" if isinstance(spd_note, str) and spd_note else "")
    ipm = f"<p>{e(ipm_txt)}</p>" if cells[8] != "–" else ""
    sg = _d(s.get("inputs_gone"))
    gone_p = (f"<p>gone inputs: {e(sg.get('count'))} matched, {e(sg.get('excluded'))} excluded</p>"
              if (_num(sg.get("excluded")) and sg["excluded"] > 0) else "")
    caps = _l(g.get("caps"))
    caps_p = f'<p class="note">caps: {e("; ".join(str(c) for c in caps))}</p>' if caps else ""
    return (f'<article class="card"><h3>{e(n)}{label}</h3><div class="gr">{tile}{side}</div>{axes_html}{fit_html}{bars}'
            f'<div class="cost">{cost}{ipm}{gone_p}{caps_p}</div></article>')


def _cards(rep: dict, names: list[str]) -> str:
    return '<section class="cards">' + "".join(_card(rep, n) for n in names) + "</section>" if names else ""


def _fields(rep: dict, names: list[str]) -> str:
    scr = _d(rep.get("scrapers"))
    order, required = [], set()
    for n in names:
        for f, fm in _d(_d(scr.get(n)).get("fields")).items():
            if f not in order:
                order.append(f)
            if _d(fm).get("required"):
                required.add(f)
    if not order:
        return ""
    cells = ['<span></span>'] + [f'<span class="mh">{e(n)}</span>' for n in names]
    for f in order:
        cells.append(f'<span class="mf">{e(f)}' + ("<small>required</small>" if f in required else "") + "</span>")
        for n in names:
            fm = _d(_d(_d(scr.get(n)).get("fields")).get(f))
            w = max(0.0, min(1.0, fm["value"])) * 100 if _num(fm.get("value")) else 0.0
            cells.append(f'<span class="mc"><span class="tr"><i style="width:{w:.1f}%"></i></span><b>{e(pct(fm))}</b></span>')
    return (f'<h2>Fields filled</h2><div class="scroll"><div class="mx" style="--n:{len(names)}">'
            + "".join(cells) + "</div></div>")


def _chips_box(chips: list[str], fold_over: int = 6, what: str = "examples") -> str:
    """Chips in a wrapping row; folded into a <details> when there are many."""
    if not chips:
        return ""
    box = '<div class="chips">' + "".join(chips) + "</div>"
    return box if len(chips) <= fold_over else f"<details><summary>{len(chips)} {what}</summary>{box}</details>"


def _disagreement(rep: dict) -> str:
    d = _d(rep.get("disagreement"))
    out = ["<h2>Disagreement</h2>"]
    mode = d.get("mode")
    if mode == "pair":
        sc = [str(x) for x in _l(d.get("scrapers"))][:2]
        a, b = (sc + ["a", "b"])[:2] if len(sc) < 2 else sc
        out.append(f'<p class="mu">{e(d.get("matched_rows"))} rows matched in both; only in {e(a)}: {e(d.get("only_" + a))}; '
                   f'only in {e(b)}: {e(d.get("only_" + b))}.</p><div class="dgrid"><article class="card"><h3>{e(a)} vs {e(b)}</h3>')
        chips = []
        for f, fm in _d(d.get("fields")).items():
            fm = _d(fm)
            extra = [f"{fm['not_comparable']} not comparable" if fm.get("not_comparable") else None,
                     f"{fm['one_missing']} one missing" if fm.get("one_missing") else None,
                     "volatile" if fm.get("volatile") else None]
            out.append(_bar(f, fm.get("share"), f"{pct(fm.get('share'))} · {fm.get('differ', '–')}/{fm.get('compared', '–')}", "bad"))
            if any(extra):
                out.append(f'<p class="note">{e(f)}: {e(", ".join(x for x in extra if x))}</p>')
            for x in (x for x in _l(fm.get("examples")) if isinstance(x, dict)):
                chips.append(_chip(f"<b>{e(f)}</b>", f'<span class="v bad">{e(x.get(a))}</span>', "<em>vs</em>",
                                   f'<span class="v">{e(x.get(b))}</span>', f"<small>{e(x.get('match'))}</small>"))
        out.append(_chips_box(chips) + "</article></div>")
    elif mode == "majority":
        out.append('<p class="mu">Who left the majority (not necessarily wrong: two copies of one source can be a majority).</p>'
                   '<div class="dgrid">')
        for n, fields in _d(d.get("fields")).items():
            out.append(f'<article class="card"><h3>{e(n)}</h3>')
            chips = []
            for f, fm in _d(fields).items():
                fm = _d(fm)
                out.append(_bar(f, fm.get("share"), f"{pct(fm.get('share'))} · {fm.get('deviates', '–')}/{fm.get('compared', '–')}", "bad"))
                for x in (x for x in _l(fm.get("examples")) if isinstance(x, dict)):
                    chips.append(_chip(f"<b>{e(f)}</b>", f'<span class="v bad">{e(x.get("value"))}</span>', "<em>vs</em>",
                                       f'<span class="v">{e(x.get("majority"))}</span>', f"<small>{e(x.get('match'))}</small>"))
            out.append(_chips_box(chips) + "</article>")
        out.append("</div>")
    else:
        out.append(f"<p class=\"mu\">Not compared: {e(d.get('reason') or 'fewer than two scrapers')}.</p>")
    return "\n".join(out)


def _unresolved(rep: dict, names: list[str], inputs_view=None) -> str:
    out = ["<h2>Inputs not resolved</h2>"]
    any_ = False
    for n in names:
        raw_in = _d(_d(rep.get("scrapers")).get(n)).get("inputs")
        if hasattr(raw_in, "unresolved_summary"):
            bad_n, bad_top = raw_in.unresolved_summary(UNRESOLVED_CAP)
        elif raw_in is not None:
            bad = [i for i in _l(raw_in) if isinstance(i, dict) and i.get("state") not in ("resolved", "gone")]
            bad_n, bad_top = len(bad), bad[:UNRESOLVED_CAP]
        elif inputs_view is not None and n in inputs_view.unresolved:
            bad_n, bad_top = inputs_view.unresolved[n]
            bad_top = bad_top[:UNRESOLVED_CAP]
        else:
            bad_n, bad_top = 0, []
        if not bad_n:
            continue
        any_ = True
        chips = []
        for i in bad_top:
            errs = "; ".join(str(x) for x in _l(i.get("errors")))
            chips.append(_chip(f"<b>{e(input_value(rep, i.get('index'), inputs_view))}</b>", f'<span class="bad">{e(i.get("state"))}</span>',
                               f'<span class="v">{e(errs)}</span>' if errs else ""))
        more = f'<p class="note">and {bad_n - UNRESOLVED_CAP} more</p>' if bad_n > UNRESOLVED_CAP else ""
        out.append(f'<article class="card" style="margin-bottom:1rem"><h3>{e(n)} <span class="mu">· {bad_n}</span></h3>'
                   + _chips_box(chips, 12, "inputs").replace('class="chips"', 'class="chips" style="margin-top:.2rem"') + more + "</article>")
    if not any_:
        out.append('<p class="mu">Every scraper resolved every input.</p>')
    return "\n".join(out)


def _fakes(rep: dict, names: list[str], inputs_view=None) -> str:
    out = []
    for n in names:
        ex = [x for x in _l(_d(_d(_d(rep.get("scrapers")).get(n)).get("fake_rows")).get("examples")) if isinstance(x, dict)]
        if not ex:
            continue
        rows = "".join(
            f'<div class="fk"><div class="chips" style="margin:0">{_chip("<b>" + e(input_value(rep, x.get("input_index"), inputs_view)) + "</b>")}'
            + "".join(_chip(f'<span class="bad">{e(r)}</span>') for r in _l(x.get("reasons"))) + "</div>"
            + (f'<p class="note">{"; ".join(f"{e(k)}: {e(v)}" for k, v in _d(x.get("values")).items())}</p>' if _d(x.get("values")) else "")
            + "</div>" for x in ex)
        out.append(f'<article class="card"><h3>{e(n)}</h3>{rows}</article>')
    return ('<h2>Fake row examples</h2><div class="dgrid">' + "\n".join(out) + "</div>") if out else ""


def _runs(rep: dict, inputs_view=None) -> str:
    rows = []
    for r in _l(rep.get("runs")):
        if not isinstance(r, dict):
            continue
        c = _d(r.get("cost"))
        rows.append([e(r.get("scraper")), e(r.get("repeat")),
                     e(input_value(rep, r.get("input_index"), inputs_view) if r.get("input_index") is not None else "all"),
                     e(r.get("status")) + (f"<br>{e(r.get('error'))}" if r.get("error") else ""),
                     e(r.get("row_count")), f"{e(c.get('usd'))} {e(c.get('basis') or '')}".strip(),
                     f"<code>{e(r.get('run_id'))}</code>", f"<code>{e(r.get('dataset_id'))}</code>",
                     e(f"{r['duration_s']:.1f} s" if _num(r.get("duration_s")) else None)])
    return (f'<details class="runs"><summary>Runs ({len(rows)})</summary>'
            + _table(["Scraper", "Repeat", "Input", "Status", "Rows", "Cost USD", "Run id", "Dataset id", "Duration"],
                     rows) + "</details>")


def _footer(rep: dict, names: list[str]) -> str:
    v, fo = _d(rep.get("versions")), _d(rep.get("falseok"))
    ident = {}
    for n in names:
        ident = _d(_d(_d(_d(rep.get("scrapers")).get(n)).get("grade")).get("identity"))
        if ident:
            break
    items = [("Versions", ", ".join(f"{k} {x}" for k, x in v.items()) or None),
             ("Config fingerprint", rep.get("config_fingerprint")),
             ("Inputs fingerprint", _d(rep.get("inputs")).get("fingerprint")),
             ("Rows fingerprint", _d(rep.get("rows_file")).get("fingerprint")),
             ("falseok rules", fo.get("rules_fingerprint")),
             ("Grade identity", ", ".join(f"{k} {x}" for k, x in ident.items()) or None),
             ("Report written", rep.get("created_at"))]
    return ("<footer><h2>Identity</h2><dl class=\"id\">"
            + "".join(f"<dt>{e(k)}</dt><dd><code>{e(x)}</code></dd>" for k, x in items) + "</dl>"
            + '<p class="note">Generated by scrapeoff from report.json; nothing here is not in report.json.</p></footer>')


def _inspector(rep: dict, names: list[str], inputs_view=None) -> str:
    """Zero-JS pure-CSS evidence inspector (filter tabs, word diff, click-to-inspect details)."""
    ev_doc = _d(rep.get("evidence"))
    ev_items = [x for x in _l(ev_doc.get("items")) if isinstance(x, dict)]
    if not ev_items:
        return ""
    from .evidence import word_diff_html
    counts = {"all": len(ev_items), "failed": 0, "fake": 0, "disagree": 0}
    rendered: list[str] = []
    for item in ev_items:
        cat = str(item.get("category") or "failed")
        if cat not in ("failed", "fake", "disagree"):
            cat = "failed"
        counts[cat] += 1
        sc = e(item.get("scraper"))
        inp = e(item.get("input"))
        rule = e(item.get("rule"))
        st = item.get("status")
        st_chip = _chip(f"<b>HTTP {e(st)}</b>") if st is not None else ""
        cat_cls = "bad" if cat in ("failed", "fake") else ""
        cat_span = '<span class="' + cat_cls + '">' + e(cat) + "</span>"  # no backslash inside an f-string: Python 3.11
        summary = (
            f'<summary>{_chip(cat_span)} '
            f'{_chip(f"<b>{sc}</b>")} <code>{inp}</code> {st_chip} '
            f'<span class="mu">{rule}</span></summary>'
        )
        detail_parts = [f"<div><b>Rule:</b> <code>{rule}</code></div>"]
        if item.get("context"):
            detail_parts.append(f"<div><b>Context:</b> {e(item.get('context'))}</div>")
        hdrs = _d(item.get("headers"))
        if hdrs:
            htxt = "; ".join(f"{e(k)}: {e(v)}" for k, v in hdrs.items())
            detail_parts.append(f"<div><b>Headers:</b> <code>{htxt}</code></div>")
        if cat == "disagree" and ("left_value" in item or "right_value" in item):
            lv = str(item.get("left_value") or "")
            rv = str(item.get("right_value") or "")
            ll = e(item.get("left_label") or "A")
            rl = e(item.get("right_label") or "B")
            detail_parts.append(f'<div><b>Word diff ({ll} &rarr; {rl}):</b> {word_diff_html(lv, rv)}</div>')
        if item.get("body_sha256"):
            detail_parts.append(f'<div><b>Body SHA-256:</b> <code>{e(item.get("body_sha256"))}</code></div>')
        if item.get("body_preview"):
            detail_parts.append(f'<pre class="ev-pre">{e(item.get("body_preview"))}</pre>')
        rendered.append(f'<details class="ev-item ev-{cat}">{summary}<div class="ev-body">{"".join(detail_parts)}</div></details>')

    total = ev_doc.get("count") or len(ev_items)
    more = f'<p class="note">Showing {len(ev_items)} of {total} evidence item(s); full bodies (&le;64 KB) in {e(ev_doc.get("file") or "evidence.jsonl.gz")}.</p>' if total > len(ev_items) else ""
    return (
        '<h2>Inspector (failed, fake, disagreeing)</h2>'
        '<div class="evbox">'
        '<input type="radio" name="evf" id="evf-all" checked>'
        '<input type="radio" name="evf" id="evf-failed">'
        '<input type="radio" name="evf" id="evf-fake">'
        '<input type="radio" name="evf" id="evf-disagree">'
        '<div class="evtabs">'
        f'<label for="evf-all">All ({counts["all"]})</label>'
        f'<label for="evf-failed">Failed ({counts["failed"]})</label>'
        f'<label for="evf-fake">Fake ({counts["fake"]})</label>'
        f'<label for="evf-disagree">Disagree ({counts["disagree"]})</label>'
        '</div>'
        f'<div class="evlist">{"".join(rendered)}</div>'
        f'{more}</div>'
    )


def render_html(rep: dict, *, base_dir=None, inputs_view=None) -> str:
    """The whole report page."""
    rep = _d(rep)
    names = [str(n) for n in _d(rep.get("scrapers"))]
    view = inputs_view if inputs_view is not None else _resolve_inputs_view(rep, names, UNRESOLVED_CAP, base_dir)
    title = e(_d(rep.get("bench")).get("name") or "scrapeoff report")
    body = "\n".join(x for x in [_header(rep), _cards(rep, names), _fields(rep, names), _disagreement(rep),
                                 _unresolved(rep, names, view), _fakes(rep, names, view), _inspector(rep, names, view),
                                 _runs(rep, view), _footer(rep, names)] if x)
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title} · scrapeoff</title><style>{_css()}</style></head>\n<body><div class="wrap">\n{body}\n</div></body></html>\n')
