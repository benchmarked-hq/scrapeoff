"""scrapeoff verify: is this report what its rows and its Apify runs say?

Offline checks: the rows file matches its fingerprint, every run matches its rows, and every measure, the grade and the
disagreement come out the same when computed again from the embedded config + inputs + rows.
Online checks (Apify runs): the dataset downloaded again by id gives the same rows; the run's cost read again (needs the
run owner's token; without it the cost is "unchecked", not failed).
"""
from __future__ import annotations

import json
from pathlib import Path

from .config import ConfigError, Input, from_raw
from .link import flatten_items
from .report import doc_from_report, read_rows, run_fingerprints
from .util import canonical_json, sha256_of

# verify reads the cost long after the run, when Apify's figure is final: 1%, with no 0.001 $ floor (a floor let a
# forged report halve a 0.0004 $ run unseen; found by the 100-forgery proof, 9 Dec 2026)
COST_TOLERANCE_USD = 0.000001
COST_TOLERANCE_SHARE = 0.01
CALL_TIMEOUT_S = 20      # Apify sometimes stalls a request ~30 s; the client retries
WORKERS = 8
IGNORED_SCRAPER_KEYS = {"label"}


class Check:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.items.append({"check": name, "status": status, "detail": detail})

    @property
    def failed(self) -> list[dict]:
        return [c for c in self.items if c["status"] == "fail"]


def _diff_keys(a, b, prefix="", out=None, limit=8):
    """Paths where two JSON values differ (first few)."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b), key=str):
            if canonical_json(a.get(k)) != canonical_json(b.get(k)):
                _diff_keys(a.get(k), b.get(k), f"{prefix}.{k}" if prefix else str(k), out, limit)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            if canonical_json(x) != canonical_json(y):
                _diff_keys(x, y, f"{prefix}[{i}]", out, limit)
    else:
        out.append(f"{prefix}: report {canonical_json(b)[:80]} vs recomputed {canonical_json(a)[:80]}")
    return out


def _project(theirs, mine):
    """`theirs` cut down to the keys `mine` has, at every depth: a newer scrapeoff may have added keys (schema rule)."""
    if isinstance(mine, dict) and isinstance(theirs, dict):
        return {k: _project(theirs.get(k), v) for k, v in mine.items()}
    if isinstance(mine, list) and isinstance(theirs, list) and len(mine) == len(theirs):
        return [_project(t, m) for t, m in zip(theirs, mine)]
    return theirs


def config_from_report(rep: dict, base: Path):
    vals = rep.get("inputs", {}).get("values")
    if not isinstance(vals, list) or not vals:
        raise ConfigError("the report has no inputs")
    inputs = [Input(str(v["value"]), v.get("key")) for v in vals]
    return from_raw(rep.get("config"), base / "scrapeoff.toml", inputs=inputs)


def verify_offline(rep: dict, base: Path, rows_path: Path | None = None) -> tuple[Check, object, list]:
    from .measure import evaluate, falseok_identity
    ch = Check()
    if not isinstance(rep.get("schema"), int) or rep["schema"] < 1:
        ch.add("schema", "fail", "not a scrapeoff report (no `schema`)")
        return ch, None, []
    rf = rep.get("rows_file") or {}
    rows_path = rows_path or base / rf.get("name", "rows.jsonl.gz")
    try:
        rows, fp = read_rows(rows_path)
    except FileNotFoundError:
        ch.add("rows file", "fail", f"not found: {rows_path.name}")
        return ch, None, []
    except Exception as e:
        ch.add("rows file", "fail", f"unreadable: {type(e).__name__}")
        return ch, None, []
    ok = fp == rf.get("fingerprint") and len(rows) == rf.get("rows")
    ch.add("rows file", "ok" if ok else "fail",
           f"{len(rows)} rows" if ok else f"fingerprint or count differs ({len(rows)} rows, {fp[:20]}...)")
    fps = run_fingerprints(rows)
    counts: dict[int, int] = {}
    for r in rows:
        counts[r["run"]] = counts.get(r["run"], 0) + 1
    bad = [r.get("index", i) for i, r in enumerate(rep.get("runs", []))
           if r.get("rows_fingerprint") != fps.get(i, sha256_of([])) or (r.get("row_count") or 0) != counts.get(i, 0)]
    ch.add("runs vs rows", "fail" if bad else "ok", f"runs {bad[:10]} do not match their rows" if bad
           else f"{len(rep.get('runs', []))} runs")
    try:
        cfg = config_from_report(rep, base)
    except ConfigError as e:
        ch.add("config", "fail", str(e))
        return ch, None, rows
    ch.add("inputs", "ok" if cfg.inputs_fingerprint == rep["inputs"].get("fingerprint") else "fail",
           f"{len(cfg.inputs)} inputs")
    if rep.get("config_redacted"):
        ch.add("config fingerprint", "unchecked", f"{rep['config_redacted']} secret value(s) were redacted")
    else:
        ch.add("config fingerprint", "ok" if cfg.fingerprint == rep.get("config_fingerprint") else "fail")
    spent = round(sum(float(r.get("cost", {}).get("usd") or 0) for r in rep.get("runs", [])
                      if r.get("cost", {}).get("basis") == "billed"), 6)
    reported = (rep.get("money") or {}).get("spent_usd")
    ch.add("money total", "ok" if reported is not None and abs(spent - float(reported)) < 1e-6 else "fail",
           f"{spent} $ billed over the runs vs {reported} $ reported")
    mine = falseok_identity()
    theirs = rep.get("falseok") or {}
    same_falseok = mine.get("version") == theirs.get("version") and mine.get("rules_fingerprint") == theirs.get("rules_fingerprint")
    m = evaluate(cfg, doc_from_report(rep), rows)
    has_truth = cfg.bench.truth and not m.get("truth_error")
    problems = []
    for name, sm in m["scrapers"].items():
        theirs_s = dict((rep.get("scrapers") or {}).get(name) or {})
        if not theirs_s:
            problems.append(f"{name}: missing from the report")
            continue
        mine_s = {k: v for k, v in sm.items() if k not in IGNORED_SCRAPER_KEYS}
        if not has_truth:
            mine_s.pop("correctness", None)
        theirs_k = _project(theirs_s, mine_s)
        if canonical_json(mine_s) != canonical_json(theirs_k):
            problems.extend(f"{name}.{d}" for d in _diff_keys(mine_s, theirs_k))
    for key in ("disagreement", "complete", "runs_planned"):
        theirs_k = _project(rep.get(key), m[key])
        if canonical_json(m[key]) != canonical_json(theirs_k):
            problems.extend(_diff_keys({key: m[key]}, {key: theirs_k}))
    if problems:
        hint = "" if same_falseok else (f" (falseok here is {mine.get('version')}, the report used {theirs.get('version')}:"
                                        " install that version to recompute exactly)")
        ch.add("measures and grade", "fail", "; ".join(problems[:8]) + hint)
    else:
        ch.add("measures and grade", "ok", "recomputed from the rows: identical")
    return ch, cfg, rows


def _dataset_rows(client, run: dict, rows_path: str | None) -> list:
    """The run's dataset downloaded again, flattened and normalised exactly like `run` stored it."""
    items, offset = [], 0
    while True:
        page = client.call("GET", f"/datasets/{run['dataset_id']}/items",
                           params={"clean": "true", "format": "json", "offset": offset, "limit": 1000}, timeout=CALL_TIMEOUT_S)
        if not page:
            break
        items.extend(page)
        offset += len(page)
        if len(page) < 1000:
            break
    got = [x if isinstance(x, dict) else {"_value": x} for x in flatten_items(items, rows_path)]
    want = run.get("row_count")
    return got[:want] if run.get("rows_truncated") and want is not None else got


def _refused(e) -> bool:
    return "HTTP 401" in str(e) or "HTTP 403" in str(e)


def _check_run(client, run: dict, rows_path: str | None) -> dict:
    """One Apify run: its dataset again (rows fingerprint) and its cost again. Never raises."""
    from .runners.apify import ApifyError, compute_cost
    out = {"data": None, "data_detail": "", "cost": None, "cost_detail": "", "refused_data": False, "refused_cost": False}
    try:
        got = _dataset_rows(client, run, rows_path)
        out["data"] = sha256_of(got) == run.get("rows_fingerprint")
        if not out["data"]:
            out["data_detail"] = f"run {run.get('index')} ({len(got)} rows on Apify, {run.get('row_count')} in the report)"
    except ApifyError as e:
        out["refused_data"] = _refused(e)
        out["data_detail"] = f"run {run.get('index')}: dataset not readable ({str(e)[:80]})"
    if run.get("run_id") and run.get("cost", {}).get("basis") == "billed":
        try:
            live = client.call("GET", f"/actor-runs/{run['run_id']}", timeout=CALL_TIMEOUT_S)
            live = live.get("data", live) if isinstance(live, dict) else live
            usd = compute_cost(live, run.get("row_count"))["usd"]
            rep_usd = float(run["cost"].get("usd") or 0)
            out["cost"] = abs(usd - rep_usd) <= max(COST_TOLERANCE_USD, COST_TOLERANCE_SHARE * rep_usd)
            if not out["cost"]:
                out["cost_detail"] = f"run {run.get('index')}: Apify says {usd:.6f} $, the report {rep_usd:.6f} $"
        except ApifyError as e:
            out["refused_cost"] = _refused(e)
    return out


def verify_online(rep: dict, cfg, rows: list, ch: Check, client, workers: int = WORKERS) -> None:
    from concurrent.futures import ThreadPoolExecutor
    specs = {s.name: s for s in cfg.scrapers}
    todo = []
    for i, run in enumerate(rep.get("runs", [])):
        s = specs.get(run.get("scraper"))
        if s and s.kind == "apify" and run.get("dataset_id"):
            todo.append(({**run, "index": run.get("index", i)}, s.rows))
    if not todo:
        return
    first = _check_run(client, *todo[0])   # alone first: when it is refused, the rest would be too
    results = [first]
    if first["refused_data"] and (first["refused_cost"] or first["cost"] is None):
        skipped = len(todo) - 1
    else:
        skipped = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results += list(ex.map(lambda t: _check_run(client, *t), todo[1:]))
    data = [r["data"] for r in results]
    cost = [r["cost"] for r in results]
    refused = any(r["refused_data"] for r in results)
    n_ok, n_bad = data.count(True), data.count(False)
    n_unc = data.count(None) + skipped
    det = [r["data_detail"] for r in results if r["data"] is False][:5]
    if refused:
        det.append("datasets are private: run verify with the owner's APIFY_TOKEN, or the owner makes them readable by id")
    elif n_unc:
        det += [r["data_detail"] for r in results if r["data"] is None][:3]
    ch.add("Apify datasets", "fail" if n_bad else ("unchecked" if n_unc and not n_ok else "ok"),
           f"{n_ok} match, {n_bad} differ, {n_unc} unreadable" + (": " + "; ".join(det) if det else ""))
    billed = [t for t in todo if t[0].get("run_id") and t[0].get("cost", {}).get("basis") == "billed"]
    if billed:
        c_ok, c_bad = cost.count(True), cost.count(False)
        c_unc = len(billed) - c_ok - c_bad
        cdet = [r["cost_detail"] for r in results if r["cost"] is False][:5]
        ch.add("Apify costs", "fail" if c_bad else ("unchecked" if c_unc and not c_ok else "ok"),
               f"{c_ok} match, {c_bad} differ, {c_unc} need the run owner's token" + (": " + "; ".join(cdet) if cdet else ""))


def verify(report_path: Path, rows_path: Path | None = None, online: bool = True, client=None) -> Check:
    rep = json.loads(Path(report_path).read_text(encoding="utf-8"))
    if not isinstance(rep, dict):
        ch = Check()
        ch.add("schema", "fail", "not a JSON object")
        return ch
    ch, cfg, rows = verify_offline(rep, Path(report_path).parent, rows_path)
    if online and cfg is not None and any(s.kind == "apify" for s in cfg.scrapers):
        if client is None:
            from .runners.apify import Client
            client = Client(required=False)
        verify_online(rep, cfg, rows, ch, client)
    return ch
