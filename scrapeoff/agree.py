"""Comparing values (frozen rules, docs/agreement.md): disagreement between scrapers, stability between repeats,
correctness against a truth file."""
from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from .config import Config, FieldSpec
from .fields import currency_of, is_date_only_str, is_filler, parse_date, parse_number
from .link import Linker, norm_url
from .link import norm_text as key_norm

NUM_TOLERANCE = 0.01
DATE_TOLERANCE_S = 900       # 15 min: tolerates relative timestamps ("3 hours ago") across repeat delays
EXAMPLES = 5

EQUAL, DIFFER, NOT_COMPARABLE, ONE_MISSING, BOTH_MISSING = "equal", "differ", "not_comparable", "one_missing", "both_missing"


_DATE_ONLY_RE = re.compile(r"\s*\d{4}-\d{2}-\d{2}\s*")
_TIME_COLON_RE = re.compile(r"\d:\d")


def norm_text(v) -> str:
    s = v if type(v) is str else str(v)
    if s.isascii():
        return " ".join(s.lower().split())
    s = unicodedata.normalize("NFKC", s).casefold()
    return " ".join(s.split())


def _decimals(x: float) -> int:
    r = repr(float(x))
    return 0 if "e" in r or r.endswith(".0") else len(r.split(".")[1])


def _shown_shorter(a: float, b: float) -> bool:
    """One value is the other written with fewer decimals (>= 1), rounded or cut: a store page shows 4.7 for 4.75."""
    da, db = _decimals(a), _decimals(b)
    if da == db:
        return False
    short, full = (a, b) if da < db else (b, a)
    k = min(da, db)
    if k < 1 or (short < 0) != (full < 0):
        return False  # 4 vs 4.9 stays a difference: whole numbers are compared with the 1% rule only
    q = 10 ** k
    return round(full * q) == round(short * q) or int(abs(full) * q + 1e-9) == round(abs(short) * q)


def _num_equal(a: float, b: float) -> bool:
    return a == b or abs(a - b) <= NUM_TOLERANCE * max(abs(a), abs(b)) or _shown_shorter(a, b)


def _date_only(v) -> bool:
    if type(v) is not str and not isinstance(v, str):
        return False
    return parse_date(v) is not None and is_date_only_str(v)


def compare(a, b, spec: FieldSpec) -> str:
    """equal | differ | not_comparable | one_missing | both_missing."""
    t = spec.type
    money = t == "money"
    ma, mb = is_filler(a, money), is_filler(b, money)
    if ma and mb:
        return BOTH_MISSING
    if ma or mb:
        return ONE_MISSING
    if t == "number" or money:
        na, nb = parse_number(a), parse_number(b)
        if na is None or nb is None:
            return NOT_COMPARABLE
        if money:
            ca, cb = currency_of(a), currency_of(b)
            if (ca is None) != (cb is None):
                return NOT_COMPARABLE
            if ca != cb:
                return DIFFER
        return EQUAL if _num_equal(na, nb) else DIFFER
    if t == "url":
        ua, ub = norm_url(a), norm_url(b)
        if ua is None or ub is None:
            return NOT_COMPARABLE
        return EQUAL if ua == ub else DIFFER
    if t == "date":
        if type(a) is int and type(b) is int:
            va = float(a) / 1000.0 if a > 100_000_000_000 else float(a)
            vb = float(b) / 1000.0 if b > 100_000_000_000 else float(b)
            if not (0 < va < 4.2e9 and 0 < vb < 4.2e9):
                return NOT_COMPARABLE
            return EQUAL if abs(va - vb) <= DATE_TOLERANCE_S else DIFFER
        da, db = parse_date(a), parse_date(b)
        if da is None or db is None:
            return NOT_COMPARABLE
        if _date_only(a) or _date_only(b):
            return EQUAL if da.date() == db.date() else DIFFER
        return EQUAL if abs(da - db) <= timedelta(seconds=DATE_TOLERANCE_S) else DIFFER
    if t == "bool":
        ba, bb = _bool(a), _bool(b)
        if ba is None or bb is None:
            return NOT_COMPARABLE
        return EQUAL if ba == bb else DIFFER
    if t == "document":
        from .page import DOCUMENT_SIMILARITY, ngram_jaccard
        sa = a if isinstance(a, str) else str(a)
        sb = b if isinstance(b, str) else str(b)
        if sa == sb:
            return EQUAL
        return EQUAL if ngram_jaccard(sa, sb) >= DOCUMENT_SIMILARITY else DIFFER
    ta, tb = type(a), type(b)
    if ta is str and tb is str and a == b:
        return EQUAL
    if ta is dict or ta is list or tb is dict or tb is list or isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return EQUAL if json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True) else DIFFER
    return EQUAL if norm_text(a) == norm_text(b) else DIFFER


def _bool(v):
    if isinstance(v, bool):
        return v
    s = str(v).strip().casefold()
    return True if s in ("true", "yes", "1") else False if s in ("false", "no", "0") else None


def _short(v) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= 160 else s[:157] + "..."


def _match_id(cfg: Config, v) -> tuple | None:
    """What makes two rows 'the same thing': the key when there is one, else the input (detail/page mode only)."""
    if cfg.bench.key:
        return (v.repeat, v.key) if v.key is not None else None
    if cfg.bench.mode in ("detail", "page") and v.input_index is not None:
        return (v.repeat, "input", v.input_index)
    return None


def _index(cfg: Config, views) -> dict:
    out = {}
    for v in views:
        if not v.good:
            continue
        mid = _match_id(cfg, v)
        if mid is not None:
            out.setdefault(mid, v)
    return out


def disagreement(cfg: Config, views_by_scraper: dict) -> dict:
    names = [s.name for s in cfg.scrapers]
    if len(names) < 2:
        return {"mode": None, "reason": "one scraper"}
    if not cfg.bench.key and cfg.bench.mode != "detail":
        return {"mode": None, "reason": "list mode needs bench.key to know which rows are the same"}
    idx = {n: _index(cfg, views_by_scraper.get(n, [])) for n in names}
    fields = [f for f in cfg.fields if f != cfg.bench.key]
    if len(names) == 2:
        a, b = names
        common = sorted(set(idx[a]) & set(idx[b]), key=str)
        per_field = {}
        for f in fields:
            spec = cfg.fields[f]
            c = defaultdict(int)
            ex = []
            for mid in common:
                va, vb = idx[a][mid].values[f], idx[b][mid].values[f]
                r = compare(va, vb, spec)
                c[r] += 1
                if r == DIFFER and len(ex) < EXAMPLES:
                    ex.append({"match": _mid_label(cfg, mid), a: _short(va), b: _short(vb)})
            compared = c[EQUAL] + c[DIFFER]
            per_field[f] = {"compared": compared, "differ": c[DIFFER], "share": round(c[DIFFER] / compared, 6) if compared else None,
                            "not_comparable": c[NOT_COMPARABLE], "one_missing": c[ONE_MISSING],
                            "volatile": spec.volatile, "examples": ex}
        return {"mode": "pair", "scrapers": [a, b], "matched_rows": len(common),
                "only_" + a: len(set(idx[a]) - set(idx[b])), "only_" + b: len(set(idx[b]) - set(idx[a])),
                "fields": per_field}
    # three or more: who deviates from the majority (never "wrong": two copies of one source can be a majority)
    all_ids = set().union(*[set(d) for d in idx.values()])
    dev = {n: {f: {"compared": 0, "deviates": 0, "examples": []} for f in fields} for n in names}
    for mid in sorted(all_ids, key=str):
        present = [n for n in names if mid in idx[n]]
        if len(present) < 3:
            continue
        for f in fields:
            spec = cfg.fields[f]
            vals = {n: idx[n][mid].values[f] for n in present}
            vals = {n: v for n, v in vals.items() if not is_filler(v, spec.type == "money")}
            if len(vals) < 3:
                continue
            # Order-invariant majority: symmetric compatibility neighborhoods around each value.
            # Every scraper in a maximum-size neighborhood (> half) is in the majority; immune to scraper order
            # even when number equality (1% tolerance / shorter decimals) is non-transitive.
            items = list(vals.items())
            nbrs = [
                {n2 for n2, v2 in items if n2 == n1 or compare(v1, v2, spec) == EQUAL}
                for n1, v1 in items
            ]
            max_sz = max(len(nb) for nb in nbrs)
            if max_sz * 2 <= len(vals):
                continue  # no majority: nobody deviates
            maj_set: set[str] = set()
            maj_centers: list[str] = []
            for (n1, _), nb in zip(items, nbrs):
                if len(nb) == max_sz:
                    maj_set |= nb
                    maj_centers.append(n1)
            maj_centers.sort()
            maj_rep = maj_centers[0]
            for n in vals:
                d = dev[n][f]
                d["compared"] += 1
                if n not in maj_set:
                    d["deviates"] += 1
                    if len(d["examples"]) < EXAMPLES:
                        d["examples"].append({"match": _mid_label(cfg, mid), "value": _short(vals[n]),
                                              "majority": _short(vals[maj_rep])})
    for n in names:
        for f in fields:
            d = dev[n][f]
            d["share"] = round(d["deviates"] / d["compared"], 6) if d["compared"] else None
    return {"mode": "majority", "scrapers": names, "fields": dev}


def _mid_label(cfg: Config, mid: tuple) -> str:
    if len(mid) == 3:
        return f"repeat {mid[0] + 1}, input {cfg.inputs[mid[2]].value[:60]}"
    return f"repeat {mid[0] + 1}, {cfg.bench.key} {mid[1][:60]}"


def stability(cfg: Config, scraper_name: str, runs: list[dict], views) -> dict:
    """Two parts: runs that ended ok, and non-volatile values that stayed the same for the same thing between repeats."""
    mine = [r for r in runs if r["scraper"] == scraper_name]
    ok = sum(1 for r in mine if r["status"] == "ok")
    idx = _index(cfg, views)
    by_thing = defaultdict(dict)
    for mid, v in idx.items():
        by_thing[mid[1:]][mid[0]] = v
    changed = compared = 0
    ex = []
    fields = [f for f, s in cfg.fields.items() if not s.volatile and f != cfg.bench.key]
    for thing, reps in by_thing.items():
        order = sorted(reps)
        for r1, r2 in zip(order, order[1:]):
            for f in fields:
                res = compare(reps[r1].values[f], reps[r2].values[f], cfg.fields[f])
                if res in (EQUAL, DIFFER, ONE_MISSING):
                    compared += 1
                    if res != EQUAL:
                        changed += 1
                        if len(ex) < EXAMPLES:
                            ex.append({"field": f, "thing": str(thing[-1])[:60], "before": _short(reps[r1].values[f]),
                                       "after": _short(reps[r2].values[f])})
    seen = [set(k[1:] for k in idx if k[0] == r) for r in range(cfg.bench.repeats)]
    seen = [s for s in seen if s]
    overlap = None
    if len(seen) >= 2:
        inter, union = set.intersection(*seen), set.union(*seen)
        overlap = round(len(inter) / len(union), 6) if union else None
    runs_part = ok / len(mine) if mine else 0.0
    values_part = 1 - changed / compared if compared else None
    # Schema 2: stability measures value consistency across repeats without double-penalizing failed runs
    # (coverage already multiplies quality and accounts for missed/failed runs symmetrically across {input} and {inputs:file}).
    score = values_part if values_part is not None else 1.0
    return {"runs_ok": {"value": round(runs_part, 6), "numerator": ok, "denominator": len(mine), "n": len(mine)},
            "values_same": {"value": round(values_part, 6) if values_part is not None else None,
                            "numerator": compared - changed, "denominator": compared, "n": compared},
            "value": round(score, 6), "same_rows_between_repeats": overlap, "examples": ex}


def read_truth(path: Path, cfg: Config) -> dict:
    """truth.jsonl: one object per line with "input" (or the bench key) and the true field values."""
    linker = Linker(cfg.inputs)
    out = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        if not line.strip():
            continue
        obj = json.loads(line)
        if not isinstance(obj, dict):
            raise ValueError(f"truth line {n}: not a JSON object")
        if "input" in obj:
            i, _ = linker.find(obj["input"])
            if i is not None:
                out[("input", i)] = obj
        if cfg.bench.key and obj.get(cfg.bench.key) is not None:
            kv = obj[cfg.bench.key]
            key_spec = cfg.fields.get(cfg.bench.key)
            if key_spec and key_spec.type == "url":
                kn = norm_url(kv) or key_norm(kv)
            else:
                kn = key_norm(kv)
            out[("key", kn)] = obj
    return out


def correctness(cfg: Config, views, truth: dict) -> dict:
    fields = {f: {"compared": 0, "match": 0, "examples": []} for f in cfg.fields if f != cfg.bench.key}
    for v in views:
        if not v.good:
            continue
        t = truth.get(("key", v.key)) if v.key is not None else None
        if t is None and v.input_index is not None and cfg.bench.mode == "detail":
            t = truth.get(("input", v.input_index))
        if t is None:
            continue
        for f, spec in cfg.fields.items():
            if f not in t or f == cfg.bench.key:   # the key matched already; comparing it proves nothing
                continue
            res = compare(v.values[f], t[f], spec)
            if res == BOTH_MISSING:
                continue
            d = fields[f]
            d["compared"] += 1
            if res == EQUAL:
                d["match"] += 1
            elif len(d["examples"]) < EXAMPLES:
                d["examples"].append({"got": _short(v.values[f]), "true": _short(t[f])})
    num = sum(d["match"] for d in fields.values())
    den = sum(d["compared"] for d in fields.values())
    for d in fields.values():
        d["share"] = round(d["match"] / d["compared"], 6) if d["compared"] else None
    return {"value": round(num / den, 6) if den else None, "numerator": num, "denominator": den, "n": den,
            "fields": fields}
