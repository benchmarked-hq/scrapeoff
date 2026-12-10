"""report.md, a view of report.json: title, summary table, inputs not resolved, one footer line."""
from __future__ import annotations

from .html import SUMMARY_HEAD, _d, _l, _resolve_inputs_view, input_value, summary_cells

UNRESOLVED_CAP = 20


def cell(v) -> str:
    """Markdown table cell text: one line, `|` escaped, HTML-special characters made inert."""
    s = "–" if v is None else str(v)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return " ".join(s.split()).replace("|", "\\|")


def _row(cells) -> str:
    return "| " + " | ".join(cell(c) for c in cells) + " |"


def render_markdown(rep: dict, *, base_dir=None, inputs_view=None) -> str:
    """The report as GitHub-flavoured Markdown."""
    rep = _d(rep)
    b = _d(rep.get("bench"))
    names = [str(n) for n in _d(rep.get("scrapers"))]
    view = inputs_view if inputs_view is not None else _resolve_inputs_view(rep, names, UNRESOLVED_CAP, base_dir)
    out = [f"# scrapeoff: {cell(b.get('name') or 'report')}", "",
           f"Mode {cell(b.get('mode'))} · {cell(_d(rep.get('inputs')).get('count'))} inputs · "
           f"{cell(b.get('repeats'))} repeats · {cell(rep.get('started_at'))} to {cell(rep.get('finished_at'))}", ""]
    if rep.get("complete") is False or rep.get("interrupted"):
        out += ["> **Incomplete test**: not every planned run ran"
                + (" (interrupted)" if rep.get("interrupted") else "") + ". The numbers cover only what ran.", ""]
    out += [_row(SUMMARY_HEAD), "|" + "---|" * len(SUMMARY_HEAD)]
    out += [_row(summary_cells(rep, n)) for n in names]
    for n in names:
        raw_in = _d(_d(rep.get("scrapers")).get(n)).get("inputs")
        if hasattr(raw_in, "unresolved_summary"):
            bad_n, bad_top = raw_in.unresolved_summary(UNRESOLVED_CAP)
        elif raw_in is not None:
            bad = [i for i in _l(raw_in) if isinstance(i, dict) and i.get("state") != "resolved"]
            bad_n, bad_top = len(bad), bad[:UNRESOLVED_CAP]
        elif view is not None and n in view.unresolved:
            bad_n, bad_top = view.unresolved[n]
            bad_top = bad_top[:UNRESOLVED_CAP]
        else:
            bad_n, bad_top = 0, []
        if not bad_n:
            continue
        out += ["", f"## {cell(n)}: inputs not resolved", ""]
        for i in bad_top:
            errs = "; ".join(str(x) for x in _l(i.get("errors")))
            out.append(f"- {cell(input_value(rep, i.get('index'), view))}: {cell(i.get('state'))}"
                       + (f" ({cell(errs)})" if errs else ""))
        if bad_n > UNRESOLVED_CAP:
            out.append(f"- and {bad_n - UNRESOLVED_CAP} more")
    v = _d(rep.get("versions"))
    out += ["", "---", "", cell(", ".join(f"{k} {x}" for k, x in v.items()) or "versions unknown")
            + f" · rows {cell(_d(rep.get('rows_file')).get('fingerprint'))}", ""]
    return "\n".join(out)
