"""Command line: scrapeoff run | measure | report | check | verify | badge | init."""
from __future__ import annotations

import argparse
import json
import platform
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .bench import link_stats, run_bench
from .config import ConfigError, load
from .runners.apify import ApifyError, ApifyRunner, Client
from .report import REDACTED, SecretInOutput, assert_no_secrets, build, read_rows, rows_bytes, secrets_from_env, write_all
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
    for w in cfg.warnings:
        _say(f"warning: {w}")
    apify = None
    if any(s.kind == "apify" for s in cfg.scrapers):
        try:
            apify = ApifyRunner(Client())
        except ApifyError as e:
            _say(f"scrapeoff: {e}")
            return 2
    from .runners.command import CommandRunner
    out = Path(a.out)
    try:   # before any scraper runs: a bad --out must not cost a whole test
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        _say(f"scrapeoff: cannot create the output folder {out}: {e.strerror or e}")
        return 2
    started = datetime.now(timezone.utc)
    res = run_bench(cfg, a.max_cost, apify=apify, command_runner=CommandRunner(cfg.path.parent.resolve()), log=_say)
    if res.interrupted:
        _hold_ctrl_c()
    runs = []
    rows_out = []
    for i, r in enumerate(res.runs):
        d = r.to_json()
        d["link"] = link_stats(res.linked[i])
        runs.append(d)
        for l in res.linked[i]:
            rows_out.append({"run": i, "scraper": r.scraper, "repeat": r.repeat, "input_index": l.input_index,
                             "link": l.method, "row": l.row})
    blob = rows_bytes(rows_out)
    doc = {
        "versions": {"scrapeoff": __version__, "falseok": _falseok_version(), "python": platform.python_version()},
        "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
        "config_fingerprint": cfg.fingerprint, "inputs_fingerprint": cfg.inputs_fingerprint,
        "input_count": len(cfg.inputs), "budget_usd": res.budget_usd, "spent_usd": round(res.spent_usd, 6),
        "interrupted": res.interrupted, "runs": runs,
    }
    try:
        rep = build(cfg, doc, rows_out, sha256_of(blob))
        write_all(rep, out, blob)
    except SecretInOutput as e:
        print(f"scrapeoff: {e}", file=sys.stderr)
        return 3
    except Exception as e:   # never lose paid-for rows to a report bug: keep the raw runs, rebuild later
        text = json.dumps(doc, indent=2, ensure_ascii=False)
        try:
            assert_no_secrets({"runs.json": text, "rows.jsonl.gz": blob})
        except SecretInOutput as e2:
            print(f"scrapeoff: {e2}", file=sys.stderr)
            return 3
        try:
            (out / "rows.jsonl.gz").write_bytes(blob)
            (out / "runs.json").write_text(text, encoding="utf-8")
        except OSError as e2:
            _say(f"scrapeoff: cannot write to {out}: {e2.strerror or e2} (the report failed first: {type(e).__name__}: {e})")
            return 2
        _say(f"scrapeoff: the report failed ({type(e).__name__}: {e}); runs and rows are saved, "
             f"rebuild with: scrapeoff report {a.config} {out}")
        return 4
    print(_summary(rep), file=sys.stderr)
    print(f"wrote {out}/report.json, report.html, report.md, badges, rows.jsonl.gz; "
          f"spent {res.spent_usd:.4f} $ of {res.budget_usd} $", file=sys.stderr)
    return 130 if res.interrupted else 0


def read_out(out: Path) -> tuple[dict, list, str]:
    """A finished run's folder: report.json (or the raw runs.json of older runs) + rows.jsonl.gz."""
    rows, fp = read_rows(out / "rows.jsonl.gz")
    if (out / "report.json").exists():
        rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
        doc = {"versions": rep.get("versions"), "started_at": rep.get("started_at"), "finished_at": rep.get("finished_at"),
               "config_fingerprint": rep.get("config_fingerprint"),
               "inputs_fingerprint": (rep.get("inputs") or {}).get("fingerprint"),
               "budget_usd": (rep.get("money") or {}).get("budget_usd"),
               "spent_usd": (rep.get("money") or {}).get("spent_usd"),
               "interrupted": rep.get("interrupted", False),
               "runs": [{k: v for k, v in r.items() if k not in ("index", "rows_fingerprint")} for r in rep["runs"]]}
    else:
        doc = json.loads((out / "runs.json").read_text(encoding="utf-8"))
    return doc, rows, fp


def _load_cfg(path):
    try:
        cfg = load(path)
    except ConfigError as e:
        _say(f"scrapeoff: {e}")
        return None
    return cfg


def _summary(rep: dict) -> str:
    lines = []
    for n, s in rep["scrapers"].items():
        g = s["grade"]
        c = s["cost"]
        cost = f"{c['usd']} $ ({c['basis']})" if c.get("usd") is not None else "no cost"
        lines.append(f"{n}: {g['letter'] or 'ungraded'} (score {g['score']}), coverage {s['coverage']['value']}, {cost}"
                     + ("" if g["letter"] else f"; {g['reason']}"))
    return "\n".join(lines)


def cmd_measure(a) -> int:
    from .measure import evaluate
    cfg = _load_cfg(a.config)
    if cfg is None:
        return 2
    doc, rows, _ = read_out(Path(a.out))
    m = evaluate(cfg, doc, rows)
    print(json.dumps(m, indent=2, ensure_ascii=False))
    return 0


def cmd_report(a) -> int:
    """Rebuild report.json + views from a finished run's folder, with today's rules and the given config."""
    cfg = _load_cfg(a.config)
    if cfg is None:
        return 2
    out = Path(a.out)
    doc, rows, fp = read_out(out)
    rep = build(cfg, doc, rows, fp)
    try:
        write_all(rep, out)
    except SecretInOutput as e:
        print(f"scrapeoff: {e}", file=sys.stderr)
        return 3
    print(_summary(rep), file=sys.stderr)
    print(f"wrote {out}/report.json, report.html, report.md, badges", file=sys.stderr)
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
    from .check import check
    rep = _read_report(a.report)
    if rep is None:
        return 2
    base = None
    if a.baseline:
        if Path(a.baseline).exists():
            base = _read_report(a.baseline)
            if base is None:
                return 2
        else:
            print(f"note: baseline {a.baseline} not found: first run, nothing to compare", file=sys.stderr)
    problems = check(rep, a.min_grade, base, a.scraper or None, a.max_drop, a.allow_ungraded)
    for p in problems:
        print(f"FAIL {p}")
    if not problems:
        print("ok: " + "; ".join(f"{n} {s.get('grade', {}).get('letter') or 'ungraded'}"
                                 for n, s in (rep.get("scrapers") or {}).items()))
    return 1 if problems else 0


def cmd_verify(a) -> int:
    from .verify import verify
    try:
        ch = verify(Path(a.report), Path(a.rows) if a.rows else None, online=not a.offline)
    except (OSError, ValueError) as e:
        print(f"scrapeoff: cannot read {a.report}: {e}", file=sys.stderr)
        return 2
    for c in ch.items:
        print(f"{c['status'].upper():9} {c['check']}" + (f": {c['detail']}" if c["detail"] else ""))
    return 1 if ch.failed else 0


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
    m = sub.add_parser("measure", help="measure a finished run again from its files (no scraping)")
    m.add_argument("config")
    m.add_argument("out")
    rp = sub.add_parser("report", help="rebuild report.json, HTML, Markdown and badges from a finished run's folder")
    rp.add_argument("config")
    rp.add_argument("out")
    c = sub.add_parser("check", help="CI gate: exit 1 when a grade is too low or fell since the baseline")
    c.add_argument("report")
    c.add_argument("--min-grade", choices=list("ABCDF"))
    c.add_argument("--baseline", help="an earlier report.json (missing file = first run, passes)")
    c.add_argument("--scraper", action="append", help="only this scraper (repeatable)")
    c.add_argument("--max-drop", type=float, default=5.0, help="score or coverage points allowed to fall (default 5)")
    c.add_argument("--allow-ungraded", action="store_true")
    v = sub.add_parser("verify", help="recompute the report from its rows; re-download Apify datasets and costs")
    v.add_argument("report")
    v.add_argument("--rows", help="rows.jsonl.gz (default: next to the report)")
    v.add_argument("--offline", action="store_true", help="no Apify calls")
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
    cmds = {"measure": cmd_measure, "report": cmd_report, "check": cmd_check, "verify": cmd_verify,
            "badge": cmd_badge, "init": cmd_init}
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
