"""report.md, a view of report.json: title, summary table, inputs not resolved, one footer line."""
from __future__ import annotations

from .html import (
    SUMMARY_HEAD, _d, _l, _num, _resolve_inputs_view, format_axes_text, format_fit_text,
    input_value, report_profile, summary_cells,
)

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
    inp = _d(rep.get("inputs"))
    gone = _d(inp.get("gone"))
    gone_cnt, gone_share = gone.get("count"), gone.get("share")
    names = [str(n) for n in _d(rep.get("scrapers"))]
    view = inputs_view if inputs_view is not None else _resolve_inputs_view(rep, names, UNRESOLVED_CAP, base_dir)
    gone_txt = f" · {gone_cnt} gone ({float(gone_share) * 100:.1f}%)" if (_num(gone_cnt) and gone_cnt > 0 and _num(gone_share)) else ""
    out = [f"# scrapeoff: {cell(b.get('name') or 'report')}", "",
           f"Mode {cell(b.get('mode'))} · {cell(inp.get('count'))} inputs{gone_txt} · "
           f"{cell(b.get('repeats'))} repeats · {cell(rep.get('started_at'))} to {cell(rep.get('finished_at'))}", ""]
    if rep.get("complete") is False or rep.get("interrupted"):
        out += ["> **Incomplete test**: not every planned run ran"
                + (" (interrupted)" if rep.get("interrupted") else "") + ". The numbers cover only what ran.", ""]
    if _num(gone_share) and float(gone_share) > 0.20:
        out += [f"> **Warning**: {gone_cnt} of {inp.get('count')} inputs ({float(gone_share) * 100:.1f}%) were marked gone and excluded from coverage.", ""]
    has_axes = any(bool(_d(_d(_d(rep.get("scrapers")).get(n)).get("grade")).get("axes")) for n in names)
    has_fit = any(bool(_d(_d(_d(rep.get("scrapers")).get(n)).get("grade")).get("fit")) for n in names)
    profile = report_profile(rep)
    extra_head = (["Axes"] if has_axes else []) + (["Fit"] if has_fit else [])
    head = SUMMARY_HEAD[:2] + extra_head + SUMMARY_HEAD[2:]
    out += [_row(head), "|" + "---|" * len(head)]
    for n in names:
        cells = summary_cells(rep, n)
        if has_axes or has_fit:
            s_obj = _d(_d(rep.get("scrapers")).get(n))
            g_obj = _d(s_obj.get("grade"))
            extra_cells: list[str] = []
            if has_axes:
                ax_txt = format_axes_text(g_obj.get("axes"), ipm=_d(s_obj.get("speed")).get("inputs_per_min"))
                extra_cells.append(ax_txt or "–")
            if has_fit:
                fit_txt = format_fit_text(g_obj.get("fit"), provisional=bool(g_obj.get("provisional")),
                                          profile=profile, markdown=True)
                extra_cells.append(fit_txt or "–")
            cells = cells[:2] + extra_cells + cells[2:]
        out.append(_row(cells))
    for n in names:
        for note in _l(_d(_d(rep.get("scrapers")).get(n)).get("notes")):
            out += ["", f"> **Warning, {cell(n)}**: {cell(note)}"]
        sc_line = _d(_d(_d(rep.get("scrapers")).get(n)).get("scale")).get("line")
        if sc_line:
            out += ["", f"> Note, {cell(n)}: {cell(sc_line)}."]
    for n in names:
        raw_in = _d(_d(rep.get("scrapers")).get(n)).get("inputs")
        if hasattr(raw_in, "unresolved_summary"):
            bad_n, bad_top = raw_in.unresolved_summary(UNRESOLVED_CAP)
        elif raw_in is not None:
            bad = [i for i in _l(raw_in) if isinstance(i, dict) and i.get("state") not in ("resolved", "gone")]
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
