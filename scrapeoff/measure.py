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
from .link import key_suffix, norm_text, norm_url
from .runners.apify import APIFY_COST_BASES
from .stats import latency_percentiles, wilson_ci
from .util import get_path, link_note, run_net_seconds

CONSTANT_SHARE = 0.30        # one value on more than 30% of rows
CONSTANT_MIN_ROWS = 10       # ... only judged from this many rows on
LONG_TEXT = 40               # the constant rule only looks at values at least this long
REPEATED_TITLE_INPUTS = 3    # detail mode: the same title answering >= 3 different inputs
TITLE_FIELDS = ("title", "name")
TITLE_LIKE = frozenset(("title", "name", "headline"))
_TITLE_SUFFIXES = ("_title", "_name", "_headline", "Title", "Name", "Headline")
WEAK_TITLE_SHARE = 0.05      # corroborated weak block-title hits only fire if repeated on >= 5% of run rows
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
            kv = vals[cfg.bench.key]
            if cfg.fields[cfg.bench.key].type == "url":
                key = norm_url(kv) or norm_text(kv)
            else:
                key = norm_text(kv)
            if cfg.bench.key_extra:
                key += key_suffix(get_path(raw, scraper.field_path(f)) for f in cfg.bench.key_extra)
        out.append(RowView(r["run"], r["scraper"], r["repeat"], r["input_index"], raw, vals, valid, key))
    return out


def mark_fakes(cfg: Config, views: list[RowView]) -> None:
    """Fake rows: a block page or placeholder stored as if it were data. Reasons are listed per row."""
    rx = _block_regex()
    check_block = blocks.make_checker(rx)
    detail = cfg.bench.mode == "detail"
    spec_by_name = {s.name: s for s in cfg.scrapers}
    scraper = spec_by_name.get(views[0].scraper) if views else None
    input_field = getattr(scraper, "input_field", None) if scraper else None
    title_raw_keys = set(TITLE_LIKE)
    if scraper:
        for f in TITLE_LIKE:
            if f in cfg.fields:
                p = scraper.field_path(f)
                if p and "." not in p:
                    title_raw_keys.add(p)
    deferred_weak_title: dict[int, list[tuple[RowView, str]]] = defaultdict(list)

    for v in views:
        strong = strong_title = weak_other = weak_title = weak_other_key = None
        rich = False
        # a row the scraper declares an error is an error row (mark_good), never a block page: no block scan
        declared_error = any(not is_filler(v.raw.get(k)) for k in ERROR_KEYS) or _rule_error(cfg, v)
        for k, val in ([] if (declared_error or cfg.bench.rows_describe_pages) else v.raw.items()):
            if isinstance(val, str):
                h = check_block(val)
                is_title_key = k in title_raw_keys or (isinstance(k, str) and k.endswith(_TITLE_SUFFIXES))
                if h is None:
                    rich = rich or (len(val) >= blocks.RICH_TEXT and not is_url(val))
                elif h[0] == "strong" and is_title_key:
                    strong_title = h[1]
                    break
                elif h[0] == "strong":
                    strong = strong or h[1]
                elif is_title_key:
                    weak_title = weak_title or h[1]
                elif weak_other is None:
                    weak_other, weak_other_key = h[1], k
            elif isinstance(val, (dict, list)):
                for s in _strings(val, 1):
                    h = check_block(s)
                    if h is None:
                        rich = rich or (len(s) >= blocks.RICH_TEXT and not is_url(s))
                    elif h[0] == "strong":
                        strong = strong or h[1]
                    else:
                        weak_other = weak_other or h[1]
        if strong_title:
            v.fake.append(f"block_text:{strong_title[:40]}")
        elif strong and not rich:      # a strong phrase next to real long text elsewhere is a mention, not the content
            v.fake.append(f"block_text:{strong[:40]}")
        elif (weak_other or weak_title) and not rich:
            hit_txt = weak_other or weak_title
            skip = scraper.field_path if scraper else (lambda f: f)
            other_valid_non_key = 0
            other_valid_text = 0
            for f, sp in cfg.fields.items():
                if f == cfg.bench.key or f in TITLE_LIKE or (weak_other and skip(f) == weak_other_key):
                    continue
                if v.valid[f][0]:
                    other_valid_non_key += 1
                    if sp.type == "text":
                        other_valid_text += 1
            # a weak hit on a row that holds other data counts only when it repeats across inputs (below)
            if other_valid_text >= 1 or other_valid_non_key >= 2:
                deferred_weak_title[v.run].append((v, hit_txt))
            else:
                v.fake.append(f"block_text:{hit_txt[:40]}")
        for f, spec in cfg.fields.items():
            val = v.values.get(f)
            if spec.type == "text" and isinstance(val, str) and blocks.is_fake_markup(
                val, is_title=(f in TITLE_LIKE), check_block=check_block
            ):
                v.fake.append(f"markup:{f}")
                break
        if detail and v.input_index is not None:
            inp = norm_text(cfg.inputs[v.input_index].value)
            for f, spec in cfg.fields.items():
                if f == cfg.bench.key or spec.type not in ("text",):
                    continue
                if input_field and (f == input_field or (scraper and scraper.field_path(f) == input_field)):
                    continue
                val = v.values.get(f)
                if isinstance(val, str) and norm_text(val) == inp:
                    v.fake.append(f"input_copied:{f}")
                    break
    # One value on > 30% of rows, per run: in detail mode on every text field, in list mode only on long text.
    by_run = defaultdict(list)
    for v in views:
        by_run[v.run].append(v)
    const_cands: dict[tuple[str, str], list[RowView]] = {}
    for run_idx, run_views in by_run.items():
        # Corroborated weak-title hits only fire if the same block title repeats across >=3 inputs and >=5% of run rows.
        if run_idx in deferred_weak_title:
            wt_inputs: dict[str, set[int]] = defaultdict(set)
            wt_rows: dict[str, list[tuple[RowView, str]]] = defaultdict(list)
            for v, hit_txt in deferred_weak_title[run_idx]:
                nk = norm_text(hit_txt)
                if v.input_index is not None:
                    wt_inputs[nk].add(v.input_index)
                wt_rows[nk].append((v, hit_txt))
            min_share = WEAK_TITLE_SHARE * len(run_views)
            for nk, items in wt_rows.items():
                if len(wt_inputs[nk]) >= REPEATED_TITLE_INPUTS and len(items) >= min_share:
                    for v, hit_txt in items:
                        v.fake.append(f"block_text:{hit_txt[:40]}")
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
                    # judged across inputs once all runs are seen: a value constant inside one input is honest
                    const_cands.setdefault((f, val), []).extend(
                        v for v in run_views if isinstance(v.values.get(f), str) and norm_text(v.values[f]) == val)
        if detail:
            title = next((f for f in TITLE_FIELDS if f in cfg.fields), None)
            if title:
                other_fields = [f for f in cfg.fields if f != cfg.bench.key and f != title]
                inputs_by_title = defaultdict(set)
                rows_by_title = defaultdict(list)
                for v in run_views:
                    t = v.values.get(title)
                    if isinstance(t, str) and not is_filler(t) and v.input_index is not None:
                        nt = norm_text(t)
                        inputs_by_title[nt].add(v.input_index)
                        rows_by_title[nt].append(v)
                for t, idx in inputs_by_title.items():
                    if len(idx) >= REPEATED_TITLE_INPUTS:
                        # Real distinct submissions/jobs/variants sharing a title differ in other declared fields.
                        # Only flag when other non-key fields are missing or identical across the group.
                        first_sig = None
                        distinct_other = False
                        for v in rows_by_title[t]:
                            sig = tuple(norm_text(v.values[f]) if v.valid[f][0] else None for f in other_fields)
                            if first_sig is None:
                                first_sig = sig
                            elif sig != first_sig:
                                distinct_other = True
                                break
                        if not distinct_other:
                            for v in rows_by_title[t]:
                                v.fake.append(f"repeated_title:{title}")
    for (f, _val), cand_views in const_cands.items():
        # one input only = constant by nature (a hotel name on all its reviews); unlinked rows keep the old verdict
        if len({v.input_index for v in cand_views if v.input_index is not None}) != 1:
            for v in cand_views:
                v.fake.append(f"constant_value:{f}")


def mark_hollow(cfg: Config, views: list[RowView]) -> None:
    """A hollow row lacks most of the usual fields of populated rows without filling subtype-specific fields.

    Schema 2: computes usual fields over populated rows (>= HOLLOW_MIN_FIELDS valid fields) so hollow detection
    stays active above 50% block rate, and exempts valid minority subtypes on polymorphic schemas.
    """
    n = len(views)
    if n < HOLLOW_MIN_ROWS or cfg.bench.rows_describe_pages:
        return
    fnames = list(cfg.fields)
    counts = [sum(1 for f in fnames if v.valid[f][0]) for v in views]
    populated = [v for v, c in zip(views, counts) if c >= HOLLOW_MIN_FIELDS]
    if len(populated) >= max(3, int(0.10 * n)):
        ref = populated
    else:
        ref = views
    usual = [f for f in fnames if sum(1 for v in ref if v.valid[f][0]) >= USUAL_SHARE * len(ref)]
    if len(usual) < HOLLOW_MIN_FIELDS:
        return
    usual_set = set(usual)
    subtype_min = max(3, int(0.05 * n))
    subtype_fields = [
        f for f in fnames
        if f not in usual_set and sum(1 for v in views if v.valid[f][0]) >= subtype_min
    ]
    for v, total_filled in zip(views, counts):
        u_filled = sum(1 for f in usual if v.valid[f][0])
        if u_filled * 2 < len(usual):
            if total_filled >= HOLLOW_MIN_FIELDS and any(v.valid[f][0] for f in subtype_fields):
                continue
            v.fake.append(f"hollow:{u_filled}/{len(usual)}")


def _rule_error(cfg: Config, v: RowView) -> bool:
    """True when the row matches `[bench] error_rows`: the config declares it an error row (never good, never fake)."""
    return any(v.values.get(f) in vals for f, vals in cfg.bench.error_rows.items())


def mark_good(cfg: Config, views: list[RowView]) -> None:
    required = [f for f, s in cfg.fields.items() if s.required]
    seen: set[tuple] = set()
    for v in views:
        if cfg.bench.key:
            if v.key is not None:
                k = (v.run, v.key)
                v.duplicate = k in seen
                seen.add(k)
        by_rule = _rule_error(cfg, v)
        v.error_row = by_rule or any(not is_filler(v.raw.get(k)) for k in ERROR_KEYS)
        if v.error_row and v.fake and (by_rule or sum(1 for ok, _ in v.valid.values() if ok) < HOLLOW_MIN_FIELDS):
            v.fake = []   # a declared error row is honest, not fake (a row that also carries real data keeps its verdict)
        v.good = (v.input_index is not None and not v.fake and not v.duplicate and not by_rule
                  and (not cfg.bench.key or v.key is not None)
                  and all(v.valid[f][0] for f in required))


def measure_scraper(
    cfg: Config,
    scraper: ScraperSpec,
    runs: list[dict],
    views: list[RowView],
    *,
    oracle_by_slot: dict | None = None,
    best_good_per_ri: dict | None = None,
) -> dict:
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
    # Schema 2: optional fields in fields_filled are scored against what any source (or truth) found,
    # so legitimately sparse optional fields do not cap a perfect scraper below A.
    ff_num = 0
    ff_den = 0
    for f, spec in cfg.fields.items():
        ff_num += fields_out[f]["numerator"]
        if spec.required:
            ff_den += fields_out[f]["denominator"]
        elif oracle_by_slot is not None:
            if detail:
                ff_den += sum(1 for slot in chosen if f in oracle_by_slot.get(slot, ()))
            elif cfg.bench.key:
                ff_den += sum(1 for v in good if f in oracle_by_slot.get((v.repeat, v.key), ()))
            else:
                ff_den += sum(1 for v in good if f in oracle_by_slot.get((v.repeat, v.input_index), ()))
        else:
            ff_den += fields_out[f]["numerator"]
    fake_reasons = Counter(r.split(":")[0] for v in views for r in v.fake)
    fake_rows = sum(1 for v in views if v.fake)
    fake_examples = [{"input_index": v.input_index, "reasons": v.fake[:3],
                      "values": {f: str(v.values[f])[:120] for f in cfg.fields if v.values[f] is not None}}
                     for v in views if v.fake][:5]
    statuses = Counter(r["status"] for r in my_runs)
    metered_bases = APIFY_COST_BASES | {"http_meter"}
    apify_runs = [r for r in my_runs if r.get("cost", {}).get("basis") in metered_bases]
    cost_usd = round(sum(float(r["cost"].get("usd") or 0) for r in apify_runs), 6) if apify_runs else None
    if apify_runs:
        bases = {r["cost"]["basis"] for r in apify_runs}
        basis = "billed" if bases == {"billed"} else next(iter(sorted(bases)))
    elif scraper.declared_per_1k is not None:
        basis = "declared"
    else:
        basis = None
    if basis == "declared":
        attempted = sum(1 if r.get("input_index") is not None else n_inputs for r in my_runs) if my_runs else (n_inputs * repeats)
        cost_usd = round(scraper.declared_per_1k * attempted / 1000, 6)
    duration_wall = sum(float(r.get("duration_s") or 0) for r in my_runs)
    duration = sum(run_net_seconds(r) for r in my_runs)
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
    run_durs: list[float] = []  # latența e pe rulare, nu suma pe intrare
    for r in my_runs:
        i = r.get("input_index")
        if i is None or not 0 <= i < n_inputs:
            continue
        if r.get("duration_s") is not None:
            run_durs.append(float(r["duration_s"]))
            per_in[i]["duration_s"] = round((per_in[i]["duration_s"] or 0) + float(r["duration_s"]), 3)
        if r["status"] != "ok" and len(per_in[i]["errors"]) < 3:
            per_in[i]["errors"].append(f"run {r['status']}" + (f": {str(r['error'])[:200]}" if r.get("error") else ""))
    for d in per_in:
        d["state"] = "resolved" if d["resolved"] == repeats else ("partial" if d["resolved"] else "missed")
    lat_samples: list[float] = list(run_durs)
    if not lat_samples:
        for v in views:
            lv = v.raw.get("seconds")
            if lv is None:
                lv = v.raw.get("latency_s")
            if lv is None and v.raw.get("latency_ms") is not None:
                try:
                    lv = float(v.raw["latency_ms"]) / 1000.0
                except (TypeError, ValueError):
                    lv = None
            if isinstance(lv, (int, float)) and not isinstance(lv, bool):
                lat_samples.append(float(lv))
    lat_stats = latency_percentiles(lat_samples)
    speed_out: dict = {
        "duration_s": round(duration, 3),
        "inputs_per_min": round(covered_n / (duration / 60), 3) if duration else None,
    }
    if lat_stats is not None:
        speed_out["latency_s"] = lat_stats
    if duration_wall - duration > 0.0005:
        speed_out["platform_overhead_s"] = round(duration_wall - duration, 3)
    cov_m = ratio(covered_n, n_inputs * repeats)
    cov_m["wilson_95"] = wilson_ci(covered_n, n_inputs * repeats)
    gr_m = ratio(unique_good, rows_total - error_rows)
    gr_m["wilson_95"] = wilson_ci(unique_good, rows_total - error_rows)
    out = {
        "scraper": scraper.name,
        "kind": scraper.kind,
        "verifiable": scraper.kind == "apify",
        "runs": {"planned": sum(1 for _ in my_runs), "by_status": dict(sorted(statuses.items()))},
        "rows": {"returned": rows_total, "linked": sum(1 for v in views if v.input_index is not None),
                 "good": unique_good, "duplicates": sum(1 for v in views if v.duplicate), "fake": fake_rows,
                 "error_rows": error_rows},
        "coverage": cov_m,
        "good_rows": gr_m,
        "fake_rows": {**ratio(fake_rows, rows_total), "by_reason": dict(sorted(fake_reasons.items())),
                      "examples": fake_examples},
        "fields": fields_out,
        "fields_filled": ratio(ff_num, ff_den),
        "required_min": min(req) if req else None,
        "inputs": per_in,
        "speed": speed_out,
        "cost": {"basis": basis, "usd": cost_usd,
                 "per_1k_inputs_usd": round(cost_usd / covered_n * 1000, 6) if cost_usd is not None and covered_n else None,
                 "per_1k_good_rows_usd": round(cost_usd / unique_good * 1000, 6) if cost_usd is not None and unique_good else None,
                 "resolved_inputs": covered_n, "small_sample": covered_n < 20},
    }
    if not detail:
        good_per_ri = Counter((v.repeat, v.input_index) for v in good)
        if best_good_per_ri is not None:
            y_num = sum(good_per_ri.values())
            y_den = sum(best_good_per_ri.get(ri, cnt) for ri, cnt in good_per_ri.items())
        else:
            y_num = y_den = sum(good_per_ri.values())
        out["yield"] = ratio(y_num, y_den)
    return out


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
                val = get_path(r["row"], s.input_field)
                r = {**r, "input_index": (linker.find_rule(val, s.link) if s.link else linker.find(val))[0]}
            elif 0 <= r["run"] < len(runs) and runs[r["run"]].get("input_index") is not None:
                r = {**r, "input_index": linker.for_run(r["row"], s.input_field, runs[r["run"]]["input_index"], s.link)[0]}
        by_scraper[r["scraper"]].append(r)
    detail = cfg.bench.mode == "detail"
    views_all = {}
    oracle_by_slot: dict = defaultdict(set)
    best_good_per_ri: dict[tuple, int] = {}
    for s in cfg.scrapers:
        views = view_rows(cfg, s, by_scraper.get(s.name, []))
        mark_fakes(cfg, views)
        mark_hollow(cfg, views)
        mark_good(cfg, views)
        views_all[s.name] = views
        good = [v for v in views if v.good]
        if detail:
            seen_ri = set()
            for v in good:
                slot = (v.repeat, v.input_index)
                if slot in seen_ri:
                    continue
                seen_ri.add(slot)
                for f in cfg.fields:
                    if v.valid[f][0]:
                        oracle_by_slot[slot].add(f)
        else:
            ri_counts = Counter((v.repeat, v.input_index) for v in good)
            for ri, cnt in ri_counts.items():
                if cnt > best_good_per_ri.get(ri, 0):
                    best_good_per_ri[ri] = cnt
            for v in good:
                slot = (v.repeat, v.key) if cfg.bench.key else (v.repeat, v.input_index)
                for f in cfg.fields:
                    if v.valid[f][0]:
                        oracle_by_slot[slot].add(f)
    out = {}
    for s in cfg.scrapers:
        views = views_all[s.name]
        out[s.name] = measure_scraper(
            cfg, s, runs, views, oracle_by_slot=oracle_by_slot, best_good_per_ri=best_good_per_ri
        )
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
    from .engine import evaluate_rows
    return evaluate_rows(cfg, doc, rows, falseok_id=falseok_identity(), block_rx=_block_regex())


def evaluate_stream(cfg: Config, doc: dict, rows_path, *, compact_inputs: bool = False,
                    known_file_fp: str | None = None, known_run_fps: dict[int, str] | None = None):
    """Streaming single-pass version of evaluate() reading rows.jsonl.gz directly from disk."""
    from pathlib import Path
    from .engine import evaluate_stream as _eval_stream
    return _eval_stream(
        cfg, doc, Path(rows_path), falseok_id=falseok_identity(), block_rx=_block_regex(),
        compact_inputs=compact_inputs, known_file_fp=known_file_fp, known_run_fps=known_run_fps,
    )
