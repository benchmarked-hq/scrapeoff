"""report.html, a view of report.json: one self-contained page (inline CSS, no JS, no external references)."""
from __future__ import annotations

from html import escape as _escape

from .badge import COLORS, badge_cost, fmt_usd

UNRESOLVED_CAP = 50
# Text/background pairs used by the page; each must reach WCAG 4.5:1 (asserted in the tests).
PALETTE = {"light": {"fg": "#1f2328", "bg": "#ffffff", "muted": "#57606a", "head": "#f0f2f4",
                     "warn_fg": "#4d2d00", "warn_bg": "#fff1b8"},
           "dark": {"fg": "#e6edf3", "bg": "#0d1117", "muted": "#9aa3ad", "head": "#1c2128",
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


def input_value(rep: dict, index) -> str:
    """The input text for an input index, or the index itself when unknown."""
    vals = _l(_d(rep.get("inputs")).get("values"))
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(vals):
        v = vals[index]
        return str(v.get("value")) if isinstance(v, dict) else str(v)
    return f"#{index}" if index is not None else "–"


def summary_cells(rep: dict, name: str) -> list[str]:
    """Plain-text cells of one summary row (not escaped), shared with report.md."""
    s = _d(_d(rep.get("scrapers")).get(name))
    g = _d(s.get("grade"))
    if g.get("letter"):
        grade = f"{g['letter']} ({g['score']})" if _num(g.get("score")) else str(g["letter"])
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

_CSS = """
:root{color-scheme:light dark;--fg:%(lfg)s;--bg:%(lbg)s;--mu:%(lmu)s;--hd:%(lhd)s;--wf:%(lwf)s;--wb:%(lwb)s}
@media (prefers-color-scheme:dark){:root{--fg:%(dfg)s;--bg:%(dbg)s;--mu:%(dmu)s;--hd:%(dhd)s;--wf:%(dwf)s;--wb:%(dwb)s}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:72rem;padding:1rem;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
color:var(--fg);background:var(--bg);overflow-wrap:break-word}
h1{font-size:1.5rem;margin:.2rem 0 .6rem}h2{font-size:1.2rem;margin-top:2rem}h3{font-size:1rem}
.mu{color:var(--mu)}.warn{color:var(--wf);background:var(--wb);padding:.6rem .8rem;border-radius:6px;font-weight:600}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch;margin:.5rem 0}
table{border-collapse:collapse;font-size:.9rem}
th,td{border:1px solid var(--mu);padding:.3rem .5rem;text-align:left;vertical-align:top;max-width:28rem;
overflow-wrap:break-word}
td{min-width:3rem}th{background:var(--hd);white-space:nowrap}
.g{color:#fff;font-weight:700;padding:0 .35rem;border-radius:3px}
code{font-size:.85em}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.1rem 1rem}dt{color:var(--mu)}dd{margin:0}
"""


def _css() -> str:
    p = PALETTE
    keys = {"fg": "fg", "bg": "bg", "mu": "muted", "hd": "head", "wf": "warn_fg", "wb": "warn_bg"}
    m = {f"l{k}": p["light"][v] for k, v in keys.items()} | {f"d{k}": p["dark"][v] for k, v in keys.items()}
    return _CSS % m


def _table(head: list[str], rows: list[list[str]]) -> str:
    """A horizontally scrolling table; head and cells must already be escaped HTML."""
    h = "".join(f"<th>{c}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="scroll"><table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>'


def _header(rep: dict) -> str:
    b, m, inp = _d(rep.get("bench")), _d(rep.get("money")), _d(rep.get("inputs"))
    out = [f"<h1>{e(b.get('name') or 'scrapeoff report')}</h1>"]
    if rep.get("complete") is False or rep.get("interrupted"):
        why = []
        if rep.get("interrupted"):
            why.append("it was interrupted (Ctrl-C)")
        if rep.get("complete") is False:
            why.append("not every planned run ran")
        out.append(f'<p class="warn" role="alert">Incomplete test: {e("; ".join(why))}. '
                   "The numbers below cover only what ran.</p>")
    spent = usd(m.get("spent_usd")) + (f" of {usd(m.get('budget_usd'))} budget" if _num(m.get("budget_usd")) else "")
    items = [("Mode", b.get("mode")), ("Key", b.get("key")), ("Inputs", inp.get("count")),
             ("Repeats", b.get("repeats")), ("Started", rep.get("started_at")), ("Finished", rep.get("finished_at")),
             ("Money spent", spent), ("Runs planned", rep.get("runs_planned"))]
    out.append("<dl>" + "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in items) + "</dl>")
    return "\n".join(out)


def _summary(rep: dict, names: list[str]) -> str:
    rows = []
    for n in names:
        cells = [e(c) for c in summary_cells(rep, n)]
        letter = _d(_d(_d(rep.get("scrapers")).get(n)).get("grade")).get("letter")
        if letter in COLORS and letter is not None:
            rest = cells[1][len(e(letter)):]
            cells[1] = f'<span class="g" style="background:{COLORS[letter]}">{e(letter)}</span>{rest}'
        rows.append(cells)
    return "<h2>Summary</h2>" + _table([e(h) for h in SUMMARY_HEAD], rows)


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
    rows = [[e(f) + (" <strong>(required)</strong>" if f in required else "")]
            + [e(pct(_d(_d(_d(scr.get(n)).get("fields")).get(f)))) for n in names] for f in order]
    return "<h2>Fields filled</h2>" + _table(["Field"] + [e(n) for n in names], rows)


def _disagreement(rep: dict) -> str:
    d = _d(rep.get("disagreement"))
    out = ["<h2>Disagreement</h2>"]
    mode = d.get("mode")
    if mode == "pair":
        sc = [str(x) for x in _l(d.get("scrapers"))][:2]
        a, b = (sc + ["a", "b"])[:2] if len(sc) < 2 else sc
        out.append(f"<p>{e(d.get('matched_rows'))} rows matched in both; only in {e(a)}: {e(d.get('only_' + a))}; "
                   f"only in {e(b)}: {e(d.get('only_' + b))}.</p>")
        fields = _d(d.get("fields"))
        rows = [[e(f), e(fm.get("compared")), e(fm.get("differ")), e(pct(fm.get("share"))), e(fm.get("not_comparable")),
                 e(fm.get("one_missing")), "yes" if fm.get("volatile") else "no"]
                for f, fm in ((f, _d(v)) for f, v in fields.items())]
        if rows:
            out.append(_table(["Field", "Compared", "Differ", "Share", "Not comparable", "One missing", "Volatile"], rows))
        for f, fm in fields.items():
            ex = [x for x in _l(_d(fm).get("examples")) if isinstance(x, dict)]
            if ex:
                out.append(f"<h3>{e(f)}: examples</h3>")
                out.append(_table(["Match", e(a), e(b)], [[e(x.get("match")), e(x.get(a)), e(x.get(b))] for x in ex]))
    elif mode == "majority":
        out.append('<p class="mu">Who left the majority (not necessarily wrong: two copies of one source can be a majority).</p>')
        for n, fields in _d(d.get("fields")).items():
            out.append(f"<h3>{e(n)}</h3>")
            rows = [[e(f), e(_d(fm).get("compared")), e(_d(fm).get("deviates")), e(pct(_d(fm).get("share")))]
                    for f, fm in _d(fields).items()]
            out.append(_table(["Field", "Compared", "Deviates", "Share"], rows))
            ex = [[e(f), e(x.get("match")), e(x.get("value")), e(x.get("majority"))]
                  for f, fm in _d(fields).items() for x in _l(_d(fm).get("examples")) if isinstance(x, dict)]
            if ex:
                out.append(_table(["Field", "Match", "Value", "Majority"], ex))
    else:
        out.append(f"<p class=\"mu\">Not compared: {e(d.get('reason') or 'fewer than two scrapers')}.</p>")
    return "\n".join(out)


def _unresolved(rep: dict, names: list[str]) -> str:
    out = ["<h2>Inputs not resolved</h2>"]
    any_ = False
    for n in names:
        bad = [i for i in _l(_d(_d(rep.get("scrapers")).get(n)).get("inputs"))
               if isinstance(i, dict) and i.get("state") != "resolved"]
        if not bad:
            continue
        any_ = True
        rows = [[e(input_value(rep, i.get("index"))), e(i.get("state")), e(i.get("resolved")),
                 "<br>".join(e(x) for x in _l(i.get("errors"))) or "–"] for i in bad[:UNRESOLVED_CAP]]
        out.append(f"<h3>{e(n)}</h3>" + _table(["Input", "State", "Resolved (repeats)", "Errors"], rows))
        if len(bad) > UNRESOLVED_CAP:
            out.append(f"<p>and {len(bad) - UNRESOLVED_CAP} more</p>")
    if not any_:
        out.append("<p>Every scraper resolved every input.</p>")
    return "\n".join(out)


def _fakes(rep: dict, names: list[str]) -> str:
    out = []
    for n in names:
        ex = [x for x in _l(_d(_d(_d(rep.get("scrapers")).get(n)).get("fake_rows")).get("examples")) if isinstance(x, dict)]
        if not ex:
            continue
        rows = [[e(input_value(rep, x.get("input_index"))), "<br>".join(e(r) for r in _l(x.get("reasons"))),
                 "<br>".join(f"{e(k)}: {e(v)}" for k, v in _d(x.get("values")).items())] for x in ex]
        out.append(f"<h3>{e(n)}</h3>" + _table(["Input", "Reasons", "Values"], rows))
    return ("<h2>Fake row examples</h2>" + "\n".join(out)) if out else ""


def _runs(rep: dict) -> str:
    rows = []
    for r in _l(rep.get("runs")):
        if not isinstance(r, dict):
            continue
        c = _d(r.get("cost"))
        rows.append([e(r.get("scraper")), e(r.get("repeat")),
                     e(input_value(rep, r.get("input_index")) if r.get("input_index") is not None else "all"),
                     e(r.get("status")) + (f"<br>{e(r.get('error'))}" if r.get("error") else ""),
                     e(r.get("row_count")), f"{e(c.get('usd'))} {e(c.get('basis') or '')}".strip(),
                     f"<code>{e(r.get('run_id'))}</code>", f"<code>{e(r.get('dataset_id'))}</code>",
                     e(f"{r['duration_s']:.1f} s" if _num(r.get("duration_s")) else None)])
    return (f"<details><summary>Runs ({len(rows)})</summary>"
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
    return ("<footer><h2>Identity</h2><dl>"
            + "".join(f"<dt>{e(k)}</dt><dd><code>{e(x)}</code></dd>" for k, x in items) + "</dl>"
            + '<p class="mu">Generated by scrapeoff from report.json; nothing here is not in report.json.</p></footer>')


def render_html(rep: dict) -> str:
    """The whole report page."""
    rep = _d(rep)
    names = [str(n) for n in _d(rep.get("scrapers"))]
    title = e(_d(rep.get("bench")).get("name") or "scrapeoff report")
    body = "\n".join(x for x in [_header(rep), _summary(rep, names), _fields(rep, names), _disagreement(rep),
                                 _unresolved(rep, names), _fakes(rep, names), _runs(rep), _footer(rep, names)] if x)
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title} · scrapeoff</title><style>{_css()}</style></head>\n<body>\n{body}\n</body></html>\n")
