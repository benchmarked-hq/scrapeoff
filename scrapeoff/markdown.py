"""report.md, a view of report.json: title, summary table, inputs not resolved, one footer line."""
from __future__ import annotations

from .html import SUMMARY_HEAD, _d, _l, input_value, summary_cells

UNRESOLVED_CAP = 20


def cell(v) -> str:
    """Markdown table cell text: one line, `|` escaped, HTML-special characters made inert."""
    s = "–" if v is None else str(v)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return " ".join(s.split()).replace("|", "\\|")


def _row(cells) -> str:
    return "| " + " | ".join(cell(c) for c in cells) + " |"


def render_markdown(rep: dict) -> str:
    """The report as GitHub-flavoured Markdown."""
    rep = _d(rep)
    b = _d(rep.get("bench"))
    names = [str(n) for n in _d(rep.get("scrapers"))]
    out = [f"# scrapeoff: {cell(b.get('name') or 'report')}", "",
           f"Mode {cell(b.get('mode'))} · {cell(_d(rep.get('inputs')).get('count'))} inputs · "
           f"{cell(b.get('repeats'))} repeats · {cell(rep.get('started_at'))} to {cell(rep.get('finished_at'))}", ""]
    if rep.get("complete") is False or rep.get("interrupted"):
        out += ["> **Incomplete test**: not every planned run ran"
                + (" (interrupted)" if rep.get("interrupted") else "") + ". The numbers cover only what ran.", ""]
    out += [_row(SUMMARY_HEAD), "|" + "---|" * len(SUMMARY_HEAD)]
    out += [_row(summary_cells(rep, n)) for n in names]
    for n in names:
        bad = [i for i in _l(_d(_d(rep.get("scrapers")).get(n)).get("inputs"))
               if isinstance(i, dict) and i.get("state") != "resolved"]
        if not bad:
            continue
        out += ["", f"## {cell(n)}: inputs not resolved", ""]
        for i in bad[:UNRESOLVED_CAP]:
            errs = "; ".join(str(x) for x in _l(i.get("errors")))
            out.append(f"- {cell(input_value(rep, i.get('index')))}: {cell(i.get('state'))}"
                       + (f" ({cell(errs)})" if errs else ""))
        if len(bad) > UNRESOLVED_CAP:
            out.append(f"- and {len(bad) - UNRESOLVED_CAP} more")
    v = _d(rep.get("versions"))
    out += ["", "---", "", cell(", ".join(f"{k} {x}" for k, x in v.items()) or "versions unknown")
            + f" · rows {cell(_d(rep.get('rows_file')).get('fingerprint'))}", ""]
    return "\n".join(out)
