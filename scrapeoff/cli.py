"""Command line: scrapeoff run | measure | report | check | verify | badge | init."""
from __future__ import annotations

import argparse
import gc
import json
import platform
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .bench import link_stats, run_bench
from .config import SPEED_CLASS_WARNING, ConfigError, load
from .runners.apify import ApifyError, ApifyRunner, Client
from .report import (
    REDACTED, ROWS_FILE, SecretInOutput, StreamingRowsWriter, assert_no_secrets, build, build_from_eval,
    read_rows, redact_gz_file, redact_secrets_in_bytes, redact_secrets_in_text, rows_bytes, secrets_from_env, write_all,
)
from .util import sha256_of

DEFAULT_MAX_COST = 5.0


def _falseok_version() -> str | None:
    try:
        import falseok
        return falseok.__version__
    except Exception:
        return None


_held_sigint = None


def _hold_ctrl_c() -> None:
    """After the first Ctrl-C: ignore more of them until the partial report is written (main() restores the handler)."""
    global _held_sigint
    try:
        _held_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:   # not the main thread: signals cannot be changed there
        pass


def _release_ctrl_c() -> None:
    """Put back the Ctrl-C handler _hold_ctrl_c replaced."""
    global _held_sigint
    if _held_sigint is not None:
        signal.signal(signal.SIGINT, _held_sigint)
        _held_sigint = None


def _say(msg: str) -> None:
    """Print to stderr with the value of every secret environment variable masked (messages echo config and scraper text)."""
    for s in secrets_from_env():
        msg = msg.replace(s, REDACTED)
    print(msg, file=sys.stderr, flush=True)


def cmd_run(a) -> int:
    try:
        cfg = load(a.config)
    except ConfigError as e:
        _say(f"scrapeoff: {e}")
        return 2
    if getattr(a, "formula", None) is not None:
        cfg.grade.formula = a.formula
    for w in cfg.warnings:
        _say(f"warning: {w}")
    apify = None
    if any(s.kind == "apify" for s in cfg.scrapers):
        try:
            apify = ApifyRunner(Client())
        except ApifyError as e:
            _say(f"scrapeoff: {e}")
            return 2
    from .breaker import RunJournal
    from .runners.command import CommandRunner
    input_check = None
    if cfg.bench.check_inputs:
        from .inputcheck import check_inputs, is_url
        n_urls = sum(1 for i in cfg.inputs if is_url(i.value))
        if n_urls:
            _say(f"checking {n_urls} URL inputs (HEAD, 10 s, 4 at a time); turn off with check_inputs = false")
            dead = check_inputs([i.value for i in cfg.inputs])
            input_check = {"checked": n_urls, "dead": {str(k): v for k, v in sorted(dead.items())}}
            for k, v in sorted(dead.items()):
                _say(f"  dead input: {cfg.inputs[k].value[:80]} ({v})")
    out = Path(a.out)
    try:   # before any scraper runs: a bad --out must not cost a whole test
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        _say(f"scrapeoff: cannot create the output folder {out}: {e.strerror or e}")
        return 2
    journal_path = out / "journal.jsonl"
    resumed = {}
    if getattr(a, "resume", False):
        try:
            resumed = RunJournal.load(journal_path, cfg.fingerprint, cfg.inputs_fingerprint)
        except ValueError as e:
            _say(f"scrapeoff: {e}")
            return 2
        if resumed:
            _say(f"resuming: loaded {len(resumed)} completed run(s) from {journal_path.name}")
    else:
        journal_path.unlink(missing_ok=True)
    journal = RunJournal(journal_path, cfg.fingerprint, cfg.inputs_fingerprint)
    started = datetime.now(timezone.utc)
    tmp_rows = out / f".{ROWS_FILE}.tmp"
    writer = StreamingRowsWriter(tmp_rows)
    try:
        res = run_bench(cfg, a.max_cost, apify=apify, command_runner=CommandRunner(cfg.path.parent.resolve()),
                        log=_say, row_writer=writer, journal=journal, resumed=resumed)
    except Exception:
        writer.abort()
        raise
    if res.interrupted:
        _hold_ctrl_c()
    runs = []
    for i, r in enumerate(res.runs):
        d = r.to_json()
        if i in res.link_stats:
            d["link"] = res.link_stats[i]
        else:
            linked_i = res.linked.get(i, [])
            d["link"] = writer.write_run(i, r.scraper, r.repeat, linked_i)
        runs.append(d)
    rows_fp, total_rows, run_fps, secret_in_rows = writer.close()
    res.linked.clear()
    gc.collect()
    doc = {
        "versions": {"scrapeoff": __version__, "falseok": _falseok_version(), "python": platform.python_version()},
        "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
        "config_fingerprint": cfg.fingerprint, "inputs_fingerprint": cfg.inputs_fingerprint,
        "input_count": len(cfg.inputs), "budget_usd": res.budget_usd, "spent_usd": round(res.spent_usd, 6),
        "interrupted": res.interrupted, "runs": runs,
    }
    if res.rate_limited:
        doc["rate_limited"] = res.rate_limited
    if input_check:
        doc["input_check"] = input_check
    rows_path = out / ROWS_FILE
    if secret_in_rows:
        # Never discard a finished (possibly paid) run: stream-redact secrets and save raw runs/rows without report.json.
        journal_path.unlink(missing_ok=True)
        red_doc = dict(doc, secrets_redacted=True)
        red_runs_text = redact_secrets_in_text(json.dumps(red_doc, indent=2, ensure_ascii=False))
        try:
            out.mkdir(parents=True, exist_ok=True)
            redact_gz_file(tmp_rows, rows_path)
            tmp_rows.unlink(missing_ok=True)
            (out / "runs.json").write_text(red_runs_text, encoding="utf-8")
        except OSError:
            pass
        print(
            f"scrapeoff: refusing to write {ROWS_FILE}: it contains the value of a secret environment variable; "
            f"redacted secrets and saved raw runs.json + {ROWS_FILE} in {out} (no report.json written)",
            file=sys.stderr,
        )
        return 3
    tmp_rows.replace(rows_path)
    from .evidence import build_evidence
    from .measure import evaluate_stream
    try:
        m, _meta = evaluate_stream(cfg, doc, rows_path, compact_inputs=True,
                                   known_file_fp=rows_fp, known_run_fps=run_fps)
        ev_items = build_evidence(cfg, m)
        rep = build(cfg, doc, None, rows_fp, measures=m, row_count=total_rows, run_fps=run_fps,
                    evidence_items=ev_items or None)
        write_all(rep, out)
    except SecretInOutput as e:
        journal_path.unlink(missing_ok=True)
        # Never discard a finished (possibly paid) run: redact secret values and save raw rows/runs
        # without writing a publishable report.json, then exit 3.
        red_doc = dict(doc, secrets_redacted=True)
        red_runs_text = redact_secrets_in_text(json.dumps(red_doc, indent=2, ensure_ascii=False))
        try:
            out.mkdir(parents=True, exist_ok=True)
            redact_gz_file(rows_path, rows_path)
            (out / "runs.json").write_text(red_runs_text, encoding="utf-8")
        except OSError:
            pass
        print(
            f"scrapeoff: {e}; redacted secrets and saved raw runs.json + {ROWS_FILE} in {out} "
            f"(no report.json written)",
            file=sys.stderr,
        )
        return 3
    except Exception as e:   # never lose paid-for rows to a report bug: keep the raw runs, rebuild later
        text = json.dumps(doc, indent=2, ensure_ascii=False)
        try:
            assert_no_secrets({"runs.json": text})
        except SecretInOutput as e2:
            print(f"scrapeoff: {e2}", file=sys.stderr)
            return 3
        try:
            (out / "runs.json").write_text(text, encoding="utf-8")
        except OSError as e2:
            _say(f"scrapeoff: cannot write to {out}: {e2.strerror or e2} (the report failed first: {type(e).__name__}: {e})")
            return 2
        _say(f"scrapeoff: the report failed ({type(e).__name__}: {e}); runs and rows are saved, "
             f"rebuild with: scrapeoff report {a.config} {out}")
        return 4
    if not res.interrupted:
        journal_path.unlink(missing_ok=True)
    print(_summary(rep), file=sys.stderr)
    print(f"wrote {out}/report.json, inputs.jsonl.gz, report.html, report.md, badges, rows.jsonl.gz; "
          f"spent {res.spent_usd:.4f} $ of {res.budget_usd} $", file=sys.stderr)
    return 130 if res.interrupted else 0


def _load_report_header_only(path: Path) -> dict:
    """Fast low-RAM reader for report.json; skips huge Schema-1 inline per-input arrays when file > 200 KB."""
    if path.stat().st_size <= 200_000:
        return json.loads(path.read_text(encoding="utf-8"))
    kept: list[str] = []
    skip_indent: str | None = None
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if skip_indent is not None:
                if line.startswith(skip_indent + "]"):
                    kept.append(line)
                    skip_indent = None
                continue
            ls = line.lstrip(" ")
            if ls == '"values": [\n' or ls == '"inputs": [\n':
                skip_indent = line[: len(line) - len(ls)]
                kept.append(line)
                continue
            kept.append(line)
    try:
        return json.loads("".join(kept))
    except ValueError:
        return json.loads(path.read_text(encoding="utf-8"))


def read_doc(out: Path) -> dict:
    """Read only run metadata from report.json (or runs.json) and drop the report dict immediately."""
    rp = out / "report.json"
    if rp.exists():
        rep = _load_report_header_only(rp)
        runs_raw = rep["runs"]
        run_fps = {r.get("index", i): r["rows_fingerprint"] for i, r in enumerate(runs_raw) if r.get("rows_fingerprint")}
        doc = {"versions": rep.get("versions"), "started_at": rep.get("started_at"), "finished_at": rep.get("finished_at"),
               "config_fingerprint": rep.get("config_fingerprint"),
               "inputs_fingerprint": (rep.get("inputs") or {}).get("fingerprint"),
               "budget_usd": (rep.get("money") or {}).get("budget_usd"),
               "spent_usd": (rep.get("money") or {}).get("spent_usd"),
               "interrupted": rep.get("interrupted", False),
               "input_check": rep.get("input_check"),
               "runs": [{k: v for k, v in r.items() if k not in ("index", "rows_fingerprint")} for r in runs_raw],
               "_rows_file_fp": (rep.get("rows_file") or {}).get("fingerprint"),
               "_run_fps": run_fps if len(run_fps) == len(runs_raw) else None}
        del rep
        gc.collect()
        return doc
    return json.loads((out / "runs.json").read_text(encoding="utf-8"))


def read_out(out: Path) -> tuple[dict, list, str]:
    """A finished run's folder: report.json (or the raw runs.json of older runs) + rows.jsonl.gz."""
    rows, fp = read_rows(out / "rows.jsonl.gz")
    doc = read_doc(out)
    return doc, rows, fp


def _load_cfg(path):
    try:
        cfg = load(path)
    except ConfigError as e:
        _say(f"scrapeoff: {e}")
        return None
    if SPEED_CLASS_WARNING in cfg.warnings:   # `run` prints every warning itself; report and measure only this one
        _say(f"warning: {SPEED_CLASS_WARNING}")
    return cfg


def _summary(rep: dict) -> str:
    from .html import format_axes_text, format_fit_text, format_grade_band, format_grade_letter, report_profile
    profile = report_profile(rep)
    lines = []
    for n, s in rep["scrapers"].items():
        g = s["grade"]
        c = s["cost"]
        cost = f"{c['usd']} $ ({c['basis']})" if c.get("usd") is not None else "no cost"
        disp = format_grade_letter(g) or "ungraded"
        band = format_grade_band(g)
        score_txt = f"score {g['score']}, CI {band}" if (g.get("letter") and band) else f"score {g['score']}"
        axes_txt = format_axes_text(g.get("axes"), ipm=(s.get("speed") or {}).get("inputs_per_min"))
        ax_part = f" [{axes_txt}]" if axes_txt else ""
        fit_txt = format_fit_text(g.get("fit"), provisional=bool(g.get("provisional")), profile=profile)
        fit_part = f" fit {fit_txt}" if fit_txt else ""
        lines.append(f"{n}: {disp} ({score_txt}){ax_part}{fit_part}, coverage {s['coverage']['value']}, {cost}"
                     + ("" if g["letter"] else f"; {g['reason']}"))
        for note in s.get("notes") or []:
            lines.append(f"  WARNING {n}: {note}")
        if (s.get("scale") or {}).get("line"):
            lines.append(f"  note {n}: {s['scale']['line']}; to try a big run by hand see docs/config.md, \"Scale probe\"")
    return "\n".join(lines)


def cmd_measure(a) -> int:
    from .measure import evaluate_stream
    cfg = _load_cfg(a.config)
    if cfg is None:
        return 2
    if getattr(a, "formula", None) is not None:
        cfg.grade.formula = a.formula
    out = Path(a.out)
    doc = read_doc(out)
    m, _ = evaluate_stream(cfg, doc, out / ROWS_FILE)
    print(json.dumps(m, indent=2, ensure_ascii=False))
    return 0


def cmd_report(a) -> int:
    """Rebuild report.json + views from a finished run's folder, with today's rules and the given config."""
    from .evidence import build_evidence
    from .measure import evaluate_stream
    cfg = _load_cfg(a.config)
    if cfg is None:
        return 2
    if getattr(a, "formula", None) is not None:
        cfg.grade.formula = a.formula
    out = Path(a.out)
    doc = read_doc(out)
    m, meta = evaluate_stream(
        cfg, doc, out / ROWS_FILE, compact_inputs=True,
        known_file_fp=doc.get("_rows_file_fp"), known_run_fps=doc.get("_run_fps"),
    )
    ev_items = build_evidence(cfg, m)
    rep = build_from_eval(cfg, doc, meta.file_fp, meta.total_rows, meta.run_fps, m,
                          evidence_items=ev_items or None)
    try:
        write_all(rep, out)
    except SecretInOutput as e:
        print(f"scrapeoff: {e}", file=sys.stderr)
        return 3
    print(_summary(rep), file=sys.stderr)
    print(f"wrote {out}/report.json, inputs.jsonl.gz, report.html, report.md, badges", file=sys.stderr)
    return 0


def _read_report(path: str) -> dict | None:
    try:
        rep = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as e:
        print(f"scrapeoff: cannot read {path}: {e}", file=sys.stderr)
        return None
    if not isinstance(rep, dict) or not isinstance(rep.get("schema"), int):
        print(f"scrapeoff: {path} is not a scrapeoff report", file=sys.stderr)
        return None
    return rep


def cmd_check(a) -> int:
    from .check import FormulaMismatchError, ProfileRequiredError, check
    rep_path = Path(a.report)
    rep = _read_report(a.report)
    if rep is None:
        return 2
    base = None
    base_dir = None
    if a.baseline:
        bp = Path(a.baseline)
        if bp.exists():
            base = _read_report(a.baseline)
            if base is None:
                return 2
            base_dir = bp.parent
        else:
            print(f"note: baseline {a.baseline} not found: first run, nothing to compare", file=sys.stderr)
    try:
        problems = check(
            rep, a.min_grade, base, a.scraper or None, a.max_drop, a.allow_ungraded,
            min_fit=getattr(a, "min_fit", None),
            profile=getattr(a, "profile", None),
            significant=bool(getattr(a, "significant", False)),
            max_p95_s=getattr(a, "max_p95_s", None),
            max_cost_per_1k=getattr(a, "max_cost_per_1k", None),
            report_dir=rep_path.parent,
            baseline_dir=base_dir,
        )
    except (FormulaMismatchError, ProfileRequiredError) as e:
        _say(f"scrapeoff check: {e}")
        return 2
    for p in problems:
        print(f"FAIL {p}")
    if not problems:
        print("ok: " + "; ".join(f"{n} {s.get('grade', {}).get('letter') or 'ungraded'}"
                                 for n, s in (rep.get("scrapers") or {}).items()))
    return 1 if problems else 0


def cmd_diff(a) -> int:
    from .stats import diff_reports
    pa, pb = Path(a.report_a), Path(a.report_b)
    ra = _read_report(a.report_a)
    rb = _read_report(a.report_b)
    if ra is None or rb is None:
        return 2
    d = diff_reports(ra, rb, dir_a=pa.parent, dir_b=pb.parent)
    if getattr(a, "json", False):
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return 0
    for name, info in d["scrapers"].items():
        if info["status"] != "compared":
            print(f"{name}: {info['status']}")
            continue
        g = info["grade"]
        sd = info["score_delta"]
        cd = info["coverage_delta"]
        pd = info["p95_s_delta"]
        pinfo = info.get("paired")
        parts = [f"grade {g['old'] or '-'} -> {g['new'] or '-'}"]
        if sd is not None:
            parts.append(f"score {sd:+.2f}")
        if cd is not None:
            parts.append(f"coverage {cd * 100:+.1f} pp")
        if pd is not None:
            parts.append(f"p95 {pd:+.2f}s")
        if pinfo:
            parts.append(pinfo["verdict"])
        print(f"{name}: " + "; ".join(parts))
    return 0


def cmd_verify(a) -> int:
    from .verify import verify
    try:
        ch = verify(
            Path(a.report),
            Path(a.rows) if a.rows else None,
            online=not a.offline,
            formula=getattr(a, "formula", None),
        )
    except (OSError, ValueError) as e:
        print(f"scrapeoff: cannot read {a.report}: {e}", file=sys.stderr)
        return 2
    for c in ch.items:
        print(f"{c['status'].upper():9} {c['check']}" + (f": {c['detail']}" if c["detail"] else ""))
    return 1 if ch.failed else 0


def cmd_optimize(a) -> int:
    from .optimize import optimize_report
    cost_overrides: dict[str, float] = {}
    for item in (a.cost or []):
        if "=" not in item:
            print(f"scrapeoff optimize: --cost expects NAME=USD_PER_1K, got {item!r}", file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        try:
            cost_overrides[k.strip()] = float(v)
        except ValueError:
            print(f"scrapeoff optimize: invalid cost value in {item!r}", file=sys.stderr)
            return 2
    res = optimize_report(
        Path(a.report),
        rows_path=Path(a.rows) if a.rows else None,
        cost_overrides=cost_overrides or None,
    )
    policy = res["recommended_policy"]
    if a.out:
        out_p = Path(a.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(policy, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if a.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("Pareto frontier (cost/1k vs coverage/F1):")
        for c in res["pareto_frontier"]:
            chain_s = " -> ".join(c["tiers"])
            f1_s = f", F1 {c['f1']:.3f}" if c.get("f1") is not None else ", F1 n/a"
            print(f"  {chain_s:35}  ${c['cost_per_1k_usd']:.3f}/1k  cov {c['coverage']*100:5.1f}%{f1_s}  "
                  f"p95 {c['p95_latency_s'] if c['p95_latency_s'] is not None else '-'}s")
        if a.out:
            print(f"wrote {a.out}", file=sys.stderr)
    return 0


def cmd_badge(a) -> int:
    from .badge import badge_json, badge_stems, badge_svg
    from .report import SecretInOutput, assert_no_secrets
    rep = _read_report(a.report)
    if rep is None:
        return 2
    names = a.scraper or list(rep.get("scrapers") or {})
    out = Path(a.out) if a.out else Path(a.report).parent
    stems = badge_stems(rep.get("scrapers") or {})
    for n in names:
        if n not in (rep.get("scrapers") or {}):
            print(f"scrapeoff: no scraper named {n!r} in the report", file=sys.stderr)
            return 2
        stem = stems[n]
        path, text = (out / f"{stem}.json", json.dumps(badge_json(rep, n), ensure_ascii=False) + "\n") if a.endpoint \
            else (out / f"{stem}.svg", badge_svg(rep, n))
        try:   # same guard as `run`: a badge never carries a secret's value
            assert_no_secrets({path.name: text})
        except SecretInOutput as e:
            print(f"scrapeoff: {e}", file=sys.stderr)
            return 3
        path.write_text(text, encoding="utf-8")
        print(path)
    return 0


def cmd_init(a) -> int:
    from .init import init_config
    try:
        init_config(Path(a.sample), Path(a.out), force=a.force)
    except FileExistsError:
        print(f"scrapeoff: {a.out} exists (use --force to overwrite)", file=sys.stderr)
        return 2
    except (OSError, ValueError) as e:
        print(f"scrapeoff: {e}", file=sys.stderr)
        return 2
    print(f"wrote {a.out}: check the fields, write your inputs in inputs.txt, then: scrapeoff run {a.out}", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="scrapeoff", description="Put your scrapers in a scrapeoff.")
    p.add_argument("--version", action="version", version=f"scrapeoff {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the scrapers and write the results")
    r.add_argument("config")
    r.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST, help="money cap for the whole test, USD (default 5)")
    r.add_argument("--out", default="scrapeoff-report")
    r.add_argument("--resume", action="store_true", help="resume from journal.jsonl in --out")
    r.add_argument("--formula", type=int, choices=[2, 3], default=None, help="grading formula: 3 (default) or 2 (legacy)")
    m = sub.add_parser("measure", help="measure a finished run again from its files (no scraping)")
    m.add_argument("config")
    m.add_argument("out")
    m.add_argument("--formula", type=int, choices=[2, 3], default=None, help="grading formula: 3 (default) or 2 (legacy)")
    rp = sub.add_parser("report", help="rebuild report.json, HTML, Markdown and badges from a finished run's folder")
    rp.add_argument("config")
    rp.add_argument("out")
    rp.add_argument("--formula", type=int, choices=[2, 3], default=None, help="grading formula: 3 (default) or 2 (legacy)")
    c = sub.add_parser("check", help="CI gate: exit 1 when a grade is too low or fell since the baseline")
    c.add_argument("report")
    c.add_argument("--min-grade", choices=list("ABCDF"))
    c.add_argument("--min-fit", choices=list("ABCDF"), default=None, help="fail when the selected fit grade is below this letter")
    c.add_argument("--profile", choices=["strict", "realtime", "bulk"], default=None,
                   help="fit profile for --min-fit (default: [grade] profile in the report)")
    c.add_argument("--baseline", help="an earlier report.json (missing file = first run, passes)")
    c.add_argument("--scraper", action="append", help="only this scraper (repeatable)")
    c.add_argument("--max-drop", type=float, default=5.0, help="score or coverage points allowed to fall (default 5)")
    c.add_argument("--allow-ungraded", action="store_true")
    c.add_argument("--significant", action="store_true", help="only fail baseline drops that are statistically significant (p < 0.05)")
    c.add_argument("--max-p95-s", type=float, default=None, help="fail when p95 latency exceeds this many seconds")
    c.add_argument("--max-cost-per-1k", type=float, default=None, help="fail when cost per 1k inputs/rows exceeds this USD")
    df = sub.add_parser("diff", help="compare two reports: deltas, input flips, and paired significance test")
    df.add_argument("report_a")
    df.add_argument("report_b")
    df.add_argument("--json", action="store_true", help="print JSON diff")
    v = sub.add_parser("verify", help="recompute the report from its rows; re-download Apify datasets and costs")
    v.add_argument("report")
    v.add_argument("--rows", help="rows.jsonl.gz (default: next to the report)")
    v.add_argument("--offline", action="store_true", help="no Apify calls")
    v.add_argument("--formula", type=int, choices=[2, 3], default=None, help="override grading formula (default: use the formula stored in the report)")
    opt = sub.add_parser("optimize", help="simulate blind fallback cascades (using falseok actions) and export cascade_policy.json")
    opt.add_argument("report", help="path to report.json or output directory")
    opt.add_argument("--rows", help="rows.jsonl.gz (default: next to the report)")
    opt.add_argument("--out", help="write recommended cascade_policy.json to this path")
    opt.add_argument("--cost", action="append", help="override cost per 1k requests as NAME=USD (repeatable)")
    opt.add_argument("--json", action="store_true", help="print full optimization JSON")
    b = sub.add_parser("badge", help="write the README badge(s): SVG, or shields.io endpoint JSON")
    b.add_argument("report")
    b.add_argument("--scraper", action="append")
    b.add_argument("--endpoint", action="store_true", help="shields.io endpoint JSON instead of SVG")
    b.add_argument("--out", help="folder (default: next to the report)")
    i = sub.add_parser("init", help="write a starting scrapeoff.toml from one scraper's output (JSON or JSONL)")
    i.add_argument("--from", dest="sample", required=True)
    i.add_argument("--out", default="scrapeoff.toml")
    i.add_argument("--force", action="store_true")
    a = p.parse_args(argv)
    cmds = {"measure": cmd_measure, "report": cmd_report, "check": cmd_check, "diff": cmd_diff, "verify": cmd_verify,
            "optimize": cmd_optimize, "badge": cmd_badge, "init": cmd_init}
    if a.cmd in cmds:
        try:
            return cmds[a.cmd](a)
        except (OSError, KeyError, TypeError, AttributeError, IndexError, ValueError, RecursionError, OverflowError) as e:
            # a damaged or hand-edited report.json / rows.jsonl.gz: say so instead of a traceback
            _say(f"scrapeoff {a.cmd}: the report, its rows or the output folder is not usable "
                 f"({type(e).__name__}: {str(e)[:200]})")
            return 2
    if a.cmd == "run":
        if not 0 < a.max_cost <= 1000:
            p.error("--max-cost must be between 0 and 1000")
        try:
            return cmd_run(a)
        finally:
            _release_ctrl_c()
    return 2


if __name__ == "__main__":
    sys.exit(main())
