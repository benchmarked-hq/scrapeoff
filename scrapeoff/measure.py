"""Per-scraper measures, recomputable from runs.json + rows.jsonl.gz. Every measure: {value, numerator, denominator, n}.

Frozen definitions: docs/measures.md.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .config import Config, ScraperSpec
from . import blocks
from .fields import check, is_filler, is_url
from .link import norm_text
from .util import get_path

CONSTANT_SHARE = 0.30        # one value on more than 30% of rows
CONSTANT_MIN_ROWS = 10       # ... only judged from this many rows on
LONG_TEXT = 40               # the constant rule only looks at values at least this long
REPEATED_TITLE_INPUTS = 3    # detail mode: the same title answering >= 3 different inputs
TITLE_FIELDS = ("title", "name")
ERROR_KEYS = ("error", "errorMessage", "error_message", "#error", "errors")
MAX_SCAN_DEPTH = 4
USUAL_SHARE = 0.50           # a field this scraper fills on >= half of its rows is "usual" for it (blocks on up to half of
                             # the rows do not hide it)
HOLLOW_MIN_ROWS = 20         # hollow rows are judged from this many rows of one scraper on
HOLLOW_MIN_FIELDS = 3        # ... and when it has at least this many usual fields


def ratio(num: float, den: float) -> dict:
    return {"value": round(num / den, 6) if den else None, "numerator": num, "denominator": den, "n": den}


def falseok_identity() -> dict:
    """Version + fingerprint of the in-data rules: part of the grade's identity."""
    try:
        import falseok
        from falseok.page import load_signatures
        rules = [{k: v for k, v in s.items() if not k.startswith("_")} for s in load_signatures() if s.get("in_data")]
        fp = "sha256:" + hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()
        return {"version": falseok.__version__, "in_data_rules": len(rules), "rules_fingerprint": fp}
    except Exception as e:  # falseok missing or changed: measures still run, the report says so
        return {"version": None, "error": str(e)[:200]}


def _block_regex():
    try:
        from falseok.data import _block_phrases
        return _block_phrases()
    except Exception:
        return None


def _strings(obj, depth=0):
    if isinstance(obj, str):
        yield obj
    elif depth < MAX_SCAN_DEPTH and isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v, depth + 1)
    elif depth < MAX_SCAN_DEPTH and isinstance(obj, list):
        for v in obj:
            yield from _strings(v, depth + 1)


@dataclass
class RowView:
    run: int
    scraper: str
    repeat: int
    input_index: int | None
    raw: dict
    values: dict                      # our field name -> raw value from the scraper's path
    valid: dict                       # our field name -> (passes, reason)
    key: str | None = None
    fake: list = field(default_factory=list)
    duplicate: bool = False
    good: bool = False
    error_row: bool = False           # the scraper said plainly "this input failed": honest, not counted as a bad row


def view_rows(cfg: Config, scraper: ScraperSpec, rows: list[dict]) -> list[RowView]:
    out = []
    for r in rows:
        raw = r["row"] if isinstance(r["row"], dict) else {"_value": r["row"]}
        vals = {f: get_path(raw, scraper.field_path(f)) for f in cfg.fields}
        valid = {f: check(vals[f], spec) for f, spec in cfg.fields.items()}
        key = None
        if cfg.bench.key and valid[cfg.bench.key][0]:
            key = norm_text(vals[cfg.bench.key])
        out.append(RowView(r["run"], r["scraper"], r["repeat"], r["input_index"], raw, vals, valid, key))
    return out


def mark_fakes(cfg: Config, views: list[RowView]) -> None:
    """Fake rows: a block page or placeholder stored as if it were data. Reasons are listed per row."""
    rx = _block_regex()
    detail = cfg.bench.mode == "detail"
    for v in views:
        strong = weak = None
        rich = False
        for s in _strings(v.raw):
            h = blocks.hit(s, rx)
            if h is None:
                rich = rich or (len(s) >= blocks.RICH_TEXT and not is_url(s))
            elif h[0] == "strong":
                strong = strong or h[1]
            else:
                weak = weak or h[1]
        if strong or (weak and not rich):
            v.fake.append(f"block_text:{(strong or weak)[:40]}")
        for f, spec in cfg.fields.items():
            val = v.values.get(f)
            if spec.type == "text" and isinstance(val, str) and blocks.is_markup(val):
                v.fake.append(f"markup:{f}")
                break
        if detail and v.input_index is not None:
            inp = norm_text(cfg.inputs[v.input_index].value)
            for f, spec in cfg.fields.items():
                if f == cfg.bench.key or spec.type not in ("text",):
                    continue
                val = v.values.get(f)
                if isinstance(val, str) and norm_text(val) == inp:
                    v.fake.append(f"input_copied:{f}")
                    break
    # One value on > 30% of rows, per run: in detail mode on every text field, in list mode only on long text.
    by_run = defaultdict(list)
    for v in views:
        by_run[v.run].append(v)
    for run_views in by_run.values():
        if len(run_views) < CONSTANT_MIN_ROWS:
            continue
        for f, spec in cfg.fields.items():
            if spec.type != "text" or f == cfg.bench.key:
                continue
            vals = [norm_text(v.values[f]) for v in run_views if isinstance(v.values.get(f), str) and not is_filler(v.values[f])]
            # short values repeat for real in both modes ("1,000,000,000+" installs, "Everyone", "New York"):
            # only long ones are judged (found 9 Dec 2026 on Google Play: 20 real rows marked fake)
            vals = [x for x in vals if len(x) >= LONG_TEXT]
            for val, n in Counter(vals).most_common(1):
                if n > CONSTANT_SHARE * len(run_views) and n > 1:
                    for v in run_views:
                        if isinstance(v.values.get(f), str) and norm_text(v.values[f]) == val:
                            v.fake.append(f"constant_value:{f}")
        if detail:
            title = next((f for f in TITLE_FIELDS if f in cfg.fields), None)
            if title:
                inputs_by_title = defaultdict(set)
                for v in run_views:
                    t = v.values.get(title)
                    if isinstance(t, str) and not is_filler(t) and v.input_index is not None:
                        inputs_by_title[norm_text(t)].add(v.input_index)
                for t, idx in inputs_by_title.items():
                    if len(idx) >= REPEATED_TITLE_INPUTS:
                        for v in run_views:
                            if isinstance(v.values.get(title), str) and norm_text(v.values[title]) == t:
                                v.fake.append(f"repeated_title:{title}")


def mark_hollow(cfg: Config, views: list[RowView]) -> None:
    """A hollow row lacks most of the fields this scraper fills on >= USUAL_SHARE of its rows: what a block, login or
    error page looks like once parsed, in any language. Judged per scraper, from HOLLOW_MIN_ROWS rows on."""
    if len(views) < HOLLOW_MIN_ROWS:
        return
    usual = [f for f in cfg.fields if sum(1 for v in views if v.valid[f][0]) >= USUAL_SHARE * len(views)]
    if len(usual) < HOLLOW_MIN_FIELDS:
        return
    for v in views:
        missing = sum(1 for f in usual if not v.valid[f][0])
        if missing * 2 > len(usual):
            v.fake.append(f"hollow:{len(usual) - missing}/{len(usual)}")


def mark_good(cfg: Config, views: list[RowView]) -> None:
    required = [f for f, s in cfg.fields.items() if s.required]
    seen: set[tuple] = set()
    for v in views:
        if cfg.bench.key:
            if v.key is not None:
                k = (v.run, v.key)
                v.duplicate = k in seen
                seen.add(k)
        v.error_row = any(not is_filler(v.raw.get(k)) for k in ERROR_KEYS)
        v.good = (v.input_index is not None and not v.fake and not v.duplicate
                  and (not cfg.bench.key or v.key is not None)
                  and all(v.valid[f][0] for f in required))


def measure_scraper(cfg: Config, scraper: ScraperSpec, runs: list[dict], views: list[RowView]) -> dict:
    n_inputs = len(cfg.inputs)
    repeats = cfg.bench.repeats
    detail = cfg.bench.mode == "detail"
    my_runs = [r for r in runs if r["scraper"] == scraper.name]
    rows_total = len(views)
    good = [v for v in views if v.good]
    error_rows = sum(1 for v in views if v.error_row and not v.good)
    # coverage: per repeat, inputs with >= 1 good row
    covered = defaultdict(set)
    for v in good:
        covered[v.repeat].add(v.input_index)
    covered_n = sum(len(s) for s in covered.values())
    # the row that answers each (repeat, input) in detail mode: the first good one
    chosen: dict[tuple, RowView] = {}
    for v in good:
        chosen.setdefault((v.repeat, v.input_index), v)
    fields_out = {}
    for f, spec in cfg.fields.items():
        if detail:
            num = sum(1 for v in chosen.values() if v.valid[f][0])
            den = len(chosen)          # resolved (repeat, input) pairs: coverage alone punishes the missed ones
        else:
            num = sum(1 for v in good if v.valid[f][0])
            den = len(good)
        reasons = Counter(v.valid[f][1] for v in views if not v.valid[f][0])
        fields_out[f] = {**ratio(num, den), "required": spec.required, "failures": dict(sorted(reasons.items()))}
    fake_reasons = Counter(r.split(":")[0] for v in views for r in v.fake)
    fake_rows = sum(1 for v in views if v.fake)
    fake_examples = [{"input_index": v.input_index, "reasons": v.fake[:3],
                      "values": {f: str(v.values[f])[:120] for f in cfg.fields if v.values[f] is not None}}
                     for v in views if v.fake][:5]
    statuses = Counter(r["status"] for r in my_runs)
    billed = [r for r in my_runs if r.get("cost", {}).get("basis") == "billed"]
    cost_usd = round(sum(float(r["cost"].get("usd") or 0) for r in billed), 6) if billed else None
    basis = "billed" if billed else ("declared" if scraper.declared_per_1k is not None else None)
    if basis == "declared":
        cost_usd = round(scraper.declared_per_1k * covered_n / 1000, 6)
    duration = sum(float(r.get("duration_s") or 0) for r in my_runs)
    unique_good = len(good)
    req = [fields_out[f]["value"] for f, s in cfg.fields.items() if s.required and fields_out[f]["value"] is not None]
    # per input: in how many repeats it was resolved, its good rows, honest errors, run time (one-run-per-input scrapers)
    per_in = [{"index": i, "resolved": 0, "good_rows": 0, "rows": 0, "errors": [], "duration_s": None}
              for i in range(n_inputs)]
    for rep_set in covered.values():
        for i in rep_set:
            if i is not None and 0 <= i < n_inputs:
                per_in[i]["resolved"] += 1
    for v in views:
        if v.input_index is not None and 0 <= v.input_index < n_inputs:
            per_in[v.input_index]["rows"] += 1
            per_in[v.input_index]["good_rows"] += v.good
            if v.error_row and len(per_in[v.input_index]["errors"]) < 3:
                e = next((str(v.raw[k])[:200] for k in ERROR_KEYS if v.raw.get(k)), "error row")
                if e not in per_in[v.input_index]["errors"]:
                    per_in[v.input_index]["errors"].append(e)
    for r in my_runs:
        i = r.get("input_index")
        if i is None or not 0 <= i < n_inputs:
            continue
        if r.get("duration_s") is not None:
            per_in[i]["duration_s"] = round((per_in[i]["duration_s"] or 0) + float(r["duration_s"]), 3)
        if r["status"] != "ok" and len(per_in[i]["errors"]) < 3:
            per_in[i]["errors"].append(f"run {r['status']}" + (f": {str(r['error'])[:200]}" if r.get("error") else ""))
    for d in per_in:
        d["state"] = "resolved" if d["resolved"] == repeats else ("partial" if d["resolved"] else "missed")
    return {
        "scraper": scraper.name,
        "kind": scraper.kind,
        "verifiable": scraper.kind == "apify",
        "runs": {"planned": sum(1 for _ in my_runs), "by_status": dict(sorted(statuses.items()))},
        "rows": {"returned": rows_total, "linked": sum(1 for v in views if v.input_index is not None),
                 "good": unique_good, "duplicates": sum(1 for v in views if v.duplicate), "fake": fake_rows,
                 "error_rows": error_rows},
        "coverage": ratio(covered_n, n_inputs * repeats),
        "good_rows": ratio(unique_good, rows_total - error_rows),
        "fake_rows": {**ratio(fake_rows, rows_total), "by_reason": dict(sorted(fake_reasons.items())),
                      "examples": fake_examples},
        "fields": fields_out,
        "fields_filled": ratio(sum(fields_out[f]["numerator"] for f in cfg.fields),
                               sum(fields_out[f]["denominator"] for f in cfg.fields)),
        "required_min": min(req) if req else None,
        "inputs": per_in,
        "speed": {"duration_s": round(duration, 3),
                  "inputs_per_min": round(covered_n / (duration / 60), 3) if duration else None},
        "cost": {"basis": basis, "usd": cost_usd,
                 "per_1k_inputs_usd": round(cost_usd / covered_n * 1000, 6) if cost_usd is not None and covered_n else None,
                 "per_1k_good_rows_usd": round(cost_usd / unique_good * 1000, 6) if cost_usd is not None and unique_good else None,
                 "resolved_inputs": covered_n, "small_sample": covered_n < 20},
    }


def measure_all(cfg: Config, runs: list[dict], rows: list[dict]) -> dict:
    from .link import Linker
    linker = Linker(cfg.inputs)
    specs = {s.name: s for s in cfg.scrapers}
    by_scraper = defaultdict(list)
    for r in rows:
        s = specs.get(r["scraper"])
        if s and s.input_field and isinstance(r["row"], dict):
            # link again with today's rules, so old runs gain from linker fixes
            if not s.per_input:
                r = {**r, "input_index": linker.find(get_path(r["row"], s.input_field))[0]}
            elif 0 <= r["run"] < len(runs) and runs[r["run"]].get("input_index") is not None:
                r = {**r, "input_index": linker.for_run(r["row"], s.input_field, runs[r["run"]]["input_index"])[0]}
        by_scraper[r["scraper"]].append(r)
    out = {}
    views_all = {}
    for s in cfg.scrapers:
        views = view_rows(cfg, s, by_scraper.get(s.name, []))
        mark_fakes(cfg, views)
        mark_hollow(cfg, views)
        mark_good(cfg, views)
        views_all[s.name] = views
        out[s.name] = measure_scraper(cfg, s, runs, views)
        out[s.name]["falseok_data"] = _falseok_data(cfg, views)
    return {"scrapers": out, "falseok": falseok_identity(), "_views": views_all}


def _falseok_data(cfg: Config, views: list[RowView]) -> list:
    """falseok's whole-dataset check (duplicates, emptied or constant fields) per run, on our mapped fields."""
    try:
        from falseok.data import check_rows
    except Exception:
        return []
    by_run = defaultdict(list)
    for v in views:
        by_run[v.run].append({f: v.values[f] for f in cfg.fields})
    out = []
    for run, rows in sorted(by_run.items()):
        rep = check_rows(rows).to_dict()
        if rep["issues"]:
            out.append({"run": run, "issues": rep["issues"][:10]})
    return out


def evaluate(cfg: Config, doc: dict, rows: list[dict]) -> dict:
    """Everything the report needs, from a finished run's files: measures, stability, disagreement, correctness, grade."""
    from .agree import correctness, disagreement, read_truth, stability
    from .bench import plan_runs
    from .grade import grade

    runs = doc["runs"]
    m = measure_all(cfg, runs, rows)
    views = m.pop("_views")
    planned = len(plan_runs(cfg))
    complete = (not doc.get("interrupted") and len(runs) == planned
                and not any(r["status"] == "budget_stopped" for r in runs))
    truth = None
    truth_unreadable = None
    if cfg.bench.truth:
        tp = (cfg.path.parent / cfg.bench.truth).resolve()
        try:
            truth = read_truth(tp, cfg) if tp.is_file() else None
        except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as e:
            truth = None
            truth_unreadable = f"truth file unreadable: {type(e).__name__}"
    for s in cfg.scrapers:
        sm = m["scrapers"][s.name]
        sm["stability"] = stability(cfg, s.name, runs, views[s.name])
        if truth is not None:
            sm["correctness"] = correctness(cfg, views[s.name], truth)
        sm["grade"] = grade(sm, sm["stability"], inputs=len(cfg.inputs), repeats=cfg.bench.repeats,
                            complete=complete, falseok=m["falseok"])
    m["disagreement"] = disagreement(cfg, views)
    m["complete"] = complete
    m["runs_planned"] = planned
    if cfg.bench.truth and truth is None:
        m["truth_error"] = truth_unreadable or f"truth file not found: {cfg.bench.truth}"
    return m
