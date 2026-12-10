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
from .report import INPUTS_FILE, _iter_gz_jsonl, doc_from_report, read_inputs_for_verify, read_rows, run_fingerprints
from .runners.apify import APIFY_COST_BASES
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
    if hasattr(mine, "to_list"):
        mine = mine.to_list()
    if isinstance(mine, dict) and isinstance(theirs, dict):
        return {k: _project(theirs.get(k), v) for k, v in mine.items()}
    if isinstance(mine, list) and isinstance(theirs, list) and len(mine) == len(theirs):
        return [_project(t, m) for t, m in zip(theirs, mine)]
    return theirs


def _equal_projected(theirs, mine) -> bool:
    """Zero-allocation check equivalent to canonical_json(_project(theirs, mine)) == canonical_json(mine)."""
    if hasattr(mine, "equals_list"):
        return mine.equals_list(theirs)
    if isinstance(mine, dict):
        if not isinstance(theirs, dict):
            return False
        for k, v in mine.items():
            if not _equal_projected(theirs.get(k), v):
                return False
        return True
    if isinstance(mine, list):
        if not isinstance(theirs, list) or len(mine) != len(theirs):
            return False
        for t, m in zip(theirs, mine):
            if not _equal_projected(t, m):
                return False
        return True
    if type(theirs) is type(mine) and theirs == mine:
        return True
    return canonical_json(theirs) == canonical_json(mine)


def _sidecar_page_items(path: Path) -> dict[str, dict[int, dict]]:
    """Per-page data of page mode stored in the inputs sidecar: scraper -> {input index -> page item}."""
    out: dict[str, dict[int, dict]] = {}
    try:
        for obj in _iter_gz_jsonl(path):
            pg = obj.get("page") if isinstance(obj, dict) else None
            if isinstance(pg, dict) and isinstance(obj.get("index"), int):
                for n, item in pg.items():
                    out.setdefault(n, {})[obj["index"]] = item
    except Exception:
        return {}
    return out


def _safe_sidecar_path(base: Path, name: str) -> Path:
    """Resolve a sidecar filename strictly inside `base` (no path traversal)."""
    if not isinstance(name, str) or not name or Path(name).name != name:
        raise ConfigError(f"invalid sidecar filename: {name!r}")
    return base / name


def config_from_report(rep: dict, base: Path, *, inputs: list[Input] | None = None):
    if inputs is None:
        inp_obj = rep.get("inputs") or {}
        if not isinstance(inp_obj, dict):
            raise ConfigError("the report has no inputs")
        vals = inp_obj.get("values")
        if isinstance(vals, list) and vals:
            inputs = []
            for v in vals:
                if not isinstance(v, dict) or "value" not in v:
                    raise ConfigError("malformed input entry in report")
                inputs.append(Input(str(v["value"]), v.get("key")))
        elif isinstance(inp_obj.get("file"), str):
            inp_path = _safe_sidecar_path(base, inp_obj["file"])
            try:
                _, inputs, _, _, ok_struct = read_inputs_for_verify(inp_path, [])
            except OSError as e:
                raise ConfigError(f"cannot read {inp_obj['file']}: {e.strerror or e}") from None
            except Exception as e:
                raise ConfigError(f"cannot parse {inp_obj['file']}: {type(e).__name__}") from None
            if not ok_struct or not inputs:
                raise ConfigError(f"{inp_obj['file']} has no valid inputs")
        else:
            raise ConfigError("the report has no inputs")
    return from_raw(rep.get("config"), base / "scrapeoff.toml", inputs=inputs)


from .grade import FORMULA  # noqa: E402


def verify_offline(
    rep: dict,
    base: Path,
    rows_path: Path | None = None,
    *,
    formula: int | None = None,
) -> tuple[Check, object, list]:
    from .engine import scan_rows_meta
    from .measure import evaluate_stream, falseok_identity
    ch = Check()
    if not isinstance(rep.get("schema"), int) or rep["schema"] < 1:
        ch.add("schema", "fail", "not a scrapeoff report (no `schema`)")
        return ch, None, []
    rf = rep.get("rows_file") or {}
    rows_path = rows_path or base / rf.get("name", "rows.jsonl.gz")
    inp_obj = rep.get("inputs") if isinstance(rep.get("inputs"), dict) else {}
    has_inline_inputs = isinstance(inp_obj.get("values"), list)
    uses_inputs_sidecar = not has_inline_inputs and isinstance(inp_obj.get("file"), str)
    sidecar_hashes: dict[str, str] | None = None
    sidecar_struct_ok = True
    preloaded_inputs: list[Input] | None = None
    if uses_inputs_sidecar:
        scraper_names = list(rep.get("scrapers") or {}) if isinstance(rep.get("scrapers"), dict) else []
        try:
            inp_path = _safe_sidecar_path(base, inp_obj["file"])
            inp_fp, preloaded_inputs, sidecar_hashes, inp_cnt, sidecar_struct_ok = read_inputs_for_verify(
                inp_path, scraper_names
            )
            ok_inp_file = (
                sidecar_struct_ok
                and inp_fp == inp_obj.get("file_fingerprint")
                and inp_cnt == inp_obj.get("count")
            )
            ch.add(
                "inputs file",
                "ok" if ok_inp_file else "fail",
                f"{inp_cnt} inputs" if ok_inp_file
                else f"fingerprint, count, or structure differs ({inp_cnt} inputs, {inp_fp[:20]}...)",
            )
        except FileNotFoundError:
            ch.add("inputs file", "fail", f"not found: {inp_obj['file']}")
            preloaded_inputs = None
        except Exception as e:
            ch.add("inputs file", "fail", f"unreadable: {type(e).__name__}")
            preloaded_inputs = None
    cfg = None
    cfg_err = None
    try:
        if uses_inputs_sidecar:
            if preloaded_inputs:
                cfg = config_from_report(rep, base, inputs=preloaded_inputs)
            else:
                cfg_err = "inputs sidecar missing or empty"
        else:
            cfg = config_from_report(rep, base)
    except ConfigError as e:
        cfg_err = str(e)
    their_formulas = {((s or {}).get("grade") or {}).get("identity", {}).get("formula")
                      for s in (rep.get("scrapers") or {}).values() if isinstance(s, dict)} - {None}
    norm_formulas: set[int] = set()
    for tf in their_formulas:
        if isinstance(tf, int) and not isinstance(tf, bool):
            norm_formulas.add(tf)
        elif isinstance(tf, str) and tf.isdigit():
            norm_formulas.add(int(tf))

    if cfg is not None:
        if formula is not None:
            cfg.grade.formula = formula
        elif len(norm_formulas) == 1 and next(iter(norm_formulas)) in (2, 3):
            cfg.grade.formula = next(iter(norm_formulas))

    try:
        if cfg is not None:
            m, meta = evaluate_stream(cfg, doc_from_report(rep), rows_path, compact_inputs=True)
        else:
            m = None
            meta = scan_rows_meta(rows_path)
    except FileNotFoundError:
        ch.add("rows file", "fail", f"not found: {rows_path.name}")
        return ch, None, []
    except Exception as e:
        ch.add("rows file", "fail", f"unreadable: {type(e).__name__}")
        return ch, None, []
    fp = meta.file_fp
    total_rows = meta.total_rows
    ok = fp == rf.get("fingerprint") and total_rows == rf.get("rows")
    ch.add("rows file", "ok" if ok else "fail",
           f"{total_rows} rows" if ok else f"fingerprint or count differs ({total_rows} rows, {fp[:20]}...)")
    fps = meta.run_fps
    counts = meta.run_counts
    empty_fp = sha256_of([])
    bad = [r.get("index", i) for i, r in enumerate(rep.get("runs", []))
           if r.get("rows_fingerprint") != fps.get(i, empty_fp) or (r.get("row_count") or 0) != counts.get(i, 0)]
    ch.add("runs vs rows", "fail" if bad else "ok", f"runs {bad[:10]} do not match their rows" if bad
           else f"{len(rep.get('runs', []))} runs")
    if cfg is None:
        ch.add("config", "fail", cfg_err or "invalid config")
        return ch, None, []
    ch.add("inputs", "ok" if cfg.inputs_fingerprint == inp_obj.get("fingerprint") else "fail",
           f"{len(cfg.inputs)} inputs")
    if rep.get("config_redacted"):
        ch.add("config fingerprint", "unchecked", f"{rep['config_redacted']} secret value(s) were redacted")
    else:
        ch.add("config fingerprint", "ok" if cfg.fingerprint == rep.get("config_fingerprint") else "fail")
    spent = round(sum(float(r.get("cost", {}).get("usd") or 0) for r in rep.get("runs", [])
                      if r.get("cost", {}).get("basis") in (APIFY_COST_BASES | {"http_meter"})), 6)
    reported = (rep.get("money") or {}).get("spent_usd")
    ch.add("money total", "ok" if reported is not None and abs(spent - float(reported)) < 1e-6 else "fail",
           f"{spent} $ billed over the runs vs {reported} $ reported")
    mine = falseok_identity()
    theirs = rep.get("falseok") or {}
    same_falseok = mine.get("version") == theirs.get("version") and mine.get("rules_fingerprint") == theirs.get("rules_fingerprint")
    has_truth = cfg.bench.truth and not m.get("truth_error")
    problems = []
    page_cache: dict = {}
    for name, sm in m["scrapers"].items():
        theirs_s = dict((rep.get("scrapers") or {}).get(name) or {})
        if not theirs_s:
            problems.append(f"{name}: missing from the report")
            continue
        mine_s = {k: v for k, v in sm.items() if k not in IGNORED_SCRAPER_KEYS}
        if not has_truth:
            mine_s.pop("correctness", None)
        # Reports written by scrapeoff 3.0.x did not have grade.fit yet; verify canonical grade identically.
        rep_ver = str((rep.get("versions") or {}).get("scrapeoff") or "")
        if (
            rep_ver.startswith("3.0.")
            and isinstance(theirs_s.get("grade"), dict)
            and "fit" not in theirs_s["grade"]
            and isinstance(mine_s.get("grade"), dict)
            and "fit" in mine_s["grade"]
        ):
            mg = dict(mine_s["grade"])
            mg.pop("fit", None)
            mine_s["grade"] = mg
        if uses_inputs_sidecar and "inputs" not in theirs_s:
            mine_inputs = mine_s.pop("inputs", None)
            if sidecar_hashes is not None and mine_inputs is not None:
                expected_h = mine_inputs.verify_hash() if hasattr(mine_inputs, "verify_hash") else None
                if expected_h != sidecar_hashes.get(name):
                    problems.append(f"{name}.inputs: per-input data in {inp_obj.get('file', INPUTS_FILE)} differs from recomputed rows")
        if isinstance(mine_s.get("page"), dict) and isinstance(theirs_s.get("page"), dict):
            if "per_input" not in theirs_s["page"]:
                mp = dict(mine_s["page"])
                mine_pi = mp.pop("per_input", None)
                mine_s["page"] = mp
                if uses_inputs_sidecar and isinstance(mine_pi, list):
                    if page_cache.get("items") is None:
                        page_cache["items"] = _sidecar_page_items(_safe_sidecar_path(base, inp_obj["file"]))
                    theirs_pi = [(page_cache["items"].get(name) or {}).get(i) for i in range(len(mine_pi))]
                    if canonical_json(theirs_pi) != canonical_json(mine_pi):
                        problems.append(f"{name}.page.per_input: per-page data in {inp_obj.get('file', INPUTS_FILE)} differs from recomputed rows")
        if not _equal_projected(theirs_s, mine_s):
            mine_mat = {k: (v.to_list() if hasattr(v, "to_list") else v) for k, v in mine_s.items()}
            theirs_k = _project(theirs_s, mine_mat)
            problems.extend(f"{name}.{d}" for d in _diff_keys(mine_mat, theirs_k))
    for key in ("disagreement", "complete", "runs_planned"):
        if not _equal_projected(rep.get(key), m[key]):
            theirs_k = _project(rep.get(key), m[key])
            problems.extend(_diff_keys({key: m[key]}, {key: theirs_k}))
    if m.get("inputs_gone") is not None and isinstance(inp_obj.get("gone"), dict):
        if not _equal_projected(inp_obj.get("gone"), m["inputs_gone"]):
            theirs_k = _project(inp_obj.get("gone"), m["inputs_gone"])
            problems.extend(_diff_keys({"inputs.gone": m["inputs_gone"]}, {"inputs.gone": theirs_k}))
    if rep.get("schema") == 1 or (1 in norm_formulas):
        made = ", ".join(str(f) for f in sorted(their_formulas, key=str)) or "1"
        ch.add("measures and grade", "fail",
               f"made by scrapeoff 0.1.x (schema {rep.get('schema')}, grade formula {made}); this scrapeoff grades with formula "
               f"{FORMULA} (and supports formula 2), which changed some measures on purpose, so it cannot recompute that report. "
               "Verify it with the version that made it: pip install 'scrapeoff<2'")
        return ch, cfg, []
    if len(norm_formulas) > 1:
        ch.add("measures and grade", "fail",
               f"report mixes multiple grading formulas ({', '.join(str(x) for x in sorted(norm_formulas))})")
        return ch, cfg, []
    if norm_formulas and next(iter(norm_formulas)) not in (2, 3):
        made = ", ".join(str(f) for f in sorted(norm_formulas))
        ch.add("measures and grade", "fail",
               f"unsupported grade formula {made}; this scrapeoff supports formulas 2 and 3")
        return ch, cfg, []
    if problems:
        hint = "" if same_falseok else (f" (falseok here is {mine.get('version')}, the report used {theirs.get('version')}:"
                                        " install that version to recompute exactly)")
        ch.add("measures and grade", "fail", "; ".join(problems[:8]) + hint)
    else:
        ch.add("measures and grade", "ok", "recomputed from the rows: identical")
    return ch, cfg, []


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
    if run.get("run_id") and run.get("cost", {}).get("basis") in APIFY_COST_BASES:
        try:
            live = client.call("GET", f"/actor-runs/{run['run_id']}", timeout=CALL_TIMEOUT_S)
            live = live.get("data", live) if isinstance(live, dict) else live
            item_count = (run.get("cost") or {}).get("raw", {}).get("itemCount", run.get("row_count"))
            usd = compute_cost(live, item_count)["usd"]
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
    billed = [t for t in todo if t[0].get("run_id") and t[0].get("cost", {}).get("basis") in APIFY_COST_BASES]
    if billed:
        c_ok, c_bad = cost.count(True), cost.count(False)
        c_unc = len(billed) - c_ok - c_bad
        cdet = [r["cost_detail"] for r in results if r["cost"] is False][:5]
        ch.add("Apify costs", "fail" if c_bad else ("unchecked" if c_unc and not c_ok else "ok"),
               f"{c_ok} match, {c_bad} differ, {c_unc} need the run owner's token" + (": " + "; ".join(cdet) if cdet else ""))


def verify(
    report_path: Path,
    rows_path: Path | None = None,
    online: bool = True,
    client=None,
    *,
    formula: int | None = None,
) -> Check:
    rep = json.loads(Path(report_path).read_text(encoding="utf-8"))
    if not isinstance(rep, dict):
        ch = Check()
        ch.add("schema", "fail", "not a JSON object")
        return ch
    ch, cfg, rows = verify_offline(rep, Path(report_path).parent, rows_path, formula=formula)
    if online and cfg is not None and any(s.kind == "apify" for s in cfg.scrapers):
        if client is None:
            from .runners.apify import Client
            client = Client(required=False)
        verify_online(rep, cfg, rows, ch, client)
    return ch
