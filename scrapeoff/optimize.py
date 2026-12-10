"""Blind-trigger cascade simulator (`scrapeoff optimize`, review #8 / v2 #2).

Uses ONLY runtime-observable triggers (`falseok.verdict`, `falseok.action`, HTTP/network errors, missing required
fields) — never peeking at ground-truth F1 — so simulating a fallback chain matches executing `cascade_policy.json`
live within +-2%.
"""
from __future__ import annotations

import csv
import itertools
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from .page import check_page_falseok, is_throttled_429, normalize_doc_text, smart_tokenize, window_scores
from .stats import latency_percentiles

POLICY_VERSION = 1
_BROWSER_HINTS = ("chrome", "chromium", "playwright", "puppeteer", "selenium", "firefox", "webkit", "browser", "headless")
_HTTP_HINTS = ("rest", "get", "http", "curl", "requests", "httpx", "fetch", "aiohttp", "urllib")

DEFAULT_RULES = {
    "keep": "accept",
    "drop": "halt",
    "render_js": "route_browser_or_next",
    "stop": "route_api_or_next",
    "retry": "next_tier",
    "backoff": "next_tier",
    "decompress": "next_tier",
}


def infer_tier_roles(names: list[str], costs: dict[str, float], kinds: dict[str, str] | None = None) -> dict[str, str]:
    """Infer scraper role ('http' | 'browser' | 'api') from name, kind, and cost."""
    roles: dict[str, str] = {}
    kinds = kinds or {}
    for n in names:
        low = n.lower()
        if any(h in low for h in _BROWSER_HINTS):
            roles[n] = "browser"
        elif any(h in low for h in _HTTP_HINTS) and costs.get(n, 0.0) <= 0.01:
            roles[n] = "http"
        elif kinds.get(n) == "apify" or costs.get(n, 0.0) > 0.0:
            roles[n] = "api"
        else:
            roles[n] = "http"
    # If multiple non-browser tiers exist and one is cheapest free while another is paid, label cheapest 'http'
    if len(names) >= 2 and "api" not in roles.values():
        priciest = max(names, key=lambda x: costs.get(x, 0.0))
        if roles[priciest] != "browser":
            roles[priciest] = "api"
    return roles


def _is_usable_item(item: dict | None) -> bool:
    """Runtime-observable check: did this tier deliver clean, usable output?"""
    if not item:
        return False
    verdict = item.get("verdict")
    action = item.get("action")
    if item.get("throttled_429"):
        return False
    if verdict is not None:
        return verdict == "ok" and action == "keep" and (item.get("words", 1) > 0)
    # Non-page mode fallback (from inputs.jsonl.gz)
    return item.get("state") == "resolved"


def _effective_action(verdict: str | None, action: str | None, status=None, throttled: bool = False) -> str:
    """Resolve runtime-observable routing action from falseok verdict/action.

    Handles plain-text/markdown rows where `<script>` tags were stripped before falseok saw them
    (so an empty 200 SPA shell gets `render_js` rather than `drop`), while confirmed `soft_404` /
    404 / 410 always halt (`drop`) so paid APIs are never billed for missing pages.
    """
    if throttled:
        return "retry"
    st = None
    if status is not None:
        try:
            st = int(status)
        except (TypeError, ValueError):
            st = None
    if verdict == "soft_404" or st in (404, 410):
        return "drop"
    if verdict == "empty_shell" and (st is None or st < 400):
        return "render_js"
    return action or "retry"


def _next_tier_index(cur_pos: int, tiers: list[str], action: str | None, roles: dict[str, str]) -> int | None:
    """Choose next tier index based ONLY on falseok's runtime-observable `action`."""
    if action == "keep":
        return None
    if action == "drop":
        return None  # confirmed 404 / soft_404: halt, never pay a downstream API
    nxt_start = cur_pos + 1
    if nxt_start >= len(tiers):
        return None
    if action == "stop":
        # Challenge / captcha / WAF block: skip headless browser if an API/unblocker tier exists ahead
        for j in range(nxt_start, len(tiers)):
            if roles.get(tiers[j]) == "api":
                return j
        return nxt_start
    if action == "render_js":
        # Empty JS shell: prefer a browser tier ahead if present
        for j in range(nxt_start, len(tiers)):
            if roles.get(tiers[j]) == "browser":
                return j
        return nxt_start
    return nxt_start


def _domain_of(url: str | None) -> str:
    if not url:
        return ""
    try:
        host = (urlparse(url).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except ValueError:
        return ""


def simulate_chain(
    tiers: list[str],
    per_scraper: dict[str, list[dict | None]],
    costs_per_1k: dict[str, float],
    *,
    roles: dict[str, str] | None = None,
    per_domain_start: dict[str, str] | None = None,
    use_f1: bool = True,
) -> dict:
    """Blindly simulate a fallback chain over N inputs using ONLY runtime-observable triggers."""
    if not tiers:
        raise ValueError("tiers must be non-empty")
    roles = roles or infer_tier_roles(tiers, costs_per_1k)
    n_inputs = max((len(per_scraper.get(t) or []) for t in tiers), default=0)
    calls_by_tier: Counter[str] = Counter({t: 0 for t in tiers})
    wins_by_tier: Counter[str] = Counter({t: 0 for t in tiers})
    halted_on_drop = 0
    total_cost_per_1k_sum = 0.0
    covered = 0
    f1_vals: list[float] = []
    has_f1 = False
    latencies: list[float] = []
    tier0 = tiers[0]
    paid_skipped = 0
    tier_index = {t: i for i, t in enumerate(tiers)}

    for idx in range(n_inputs):
        # Optional per-domain starting tier override
        start_pos = 0
        if per_domain_start:
            url = None
            for t in tiers:
                lst = per_scraper.get(t) or []
                if idx < len(lst) and lst[idx] and lst[idx].get("url"):
                    url = lst[idx]["url"]
                    break
            dom = _domain_of(url)
            if dom and dom in per_domain_start and per_domain_start[dom] in tier_index:
                start_pos = tier_index[per_domain_start[dom]]

        pos: int | None = start_pos
        chosen_item: dict | None = None
        chosen_tier: str | None = None
        inp_lat = 0.0
        used_paid = False

        while pos is not None and pos < len(tiers):
            t = tiers[pos]
            calls_by_tier[t] += 1
            t_cost = float(costs_per_1k.get(t, 0.0))
            total_cost_per_1k_sum += t_cost
            if pos > 0 and t_cost > 0.0:
                used_paid = True
            lst = per_scraper.get(t) or []
            item = lst[idx] if idx < len(lst) else None
            if item and isinstance(item.get("seconds"), (int, float)):
                inp_lat += float(item["seconds"])
            elif item and isinstance(item.get("duration_s"), (int, float)):
                inp_lat += float(item["duration_s"])

            if _is_usable_item(item):
                chosen_item = item
                chosen_tier = t
                break

            action = _effective_action(
                item.get("verdict") if item else None,
                item.get("action") if item else None,
                status=item.get("status") if item else None,
                throttled=bool(item.get("throttled_429")) if item else False,
            )
            if action == "drop":
                halted_on_drop += 1
                chosen_item = item
                chosen_tier = t
                break

            nxt = _next_tier_index(pos, tiers, action, roles)
            if nxt is None:
                chosen_item = item
                chosen_tier = t
                break
            pos = nxt

        if not used_paid:
            paid_skipped += 1
        if _is_usable_item(chosen_item):
            covered += 1
            if chosen_tier is not None:
                wins_by_tier[chosen_tier] += 1
        if use_f1 and chosen_item is not None and "f1" in chosen_item and chosen_item.get("f1") is not None:
            has_f1 = True
            f1_vals.append(float(chosen_item["f1"]))
        elif has_f1:
            f1_vals.append(0.0)
        latencies.append(inp_lat)

    cov_rate = round(covered / n_inputs, 6) if n_inputs else 0.0
    cost_1k = round(total_cost_per_1k_sum / n_inputs, 6) if n_inputs else 0.0
    avg_f1 = round(statistics.mean(f1_vals), 6) if f1_vals else None
    lat_stats = latency_percentiles(latencies)
    avg_lat = round(statistics.mean(latencies), 3) if latencies else None
    paid_skip_rate = round(paid_skipped / n_inputs, 6) if n_inputs else 0.0

    policy = {
        "policy_version": POLICY_VERSION,
        "tiers": [
            {"name": t, "role": roles.get(t, "http"), "cost_per_1k_usd": round(float(costs_per_1k.get(t, 0.0)), 6)}
            for t in tiers
        ],
        "rules": dict(DEFAULT_RULES),
        "per_domain": dict(per_domain_start or {}),
        "predicted": {
            "n_inputs": n_inputs,
            "coverage": cov_rate,
            "f1": avg_f1,
            "cost_per_1k_usd": cost_1k,
            "avg_latency_s": avg_lat,
            "p95_latency_s": lat_stats["p95"] if lat_stats else None,
            "paid_tier_skipped_rate": paid_skip_rate,
            "halted_on_drop": halted_on_drop,
        },
    }
    return {
        "tiers": list(tiers),
        "n_inputs": n_inputs,
        "coverage": cov_rate,
        "f1": avg_f1,
        "cost_per_1k_usd": cost_1k,
        "avg_latency_s": avg_lat,
        "p95_latency_s": lat_stats["p95"] if lat_stats else None,
        "paid_tier_skipped_rate": paid_skip_rate,
        "halted_on_drop": halted_on_drop,
        "calls_by_tier": dict(calls_by_tier),
        "wins_by_tier": dict(wins_by_tier),
        "policy": policy,
    }


def _pareto_frontier(candidates: list[dict], *, use_f1: bool) -> list[dict]:
    """Return non-dominated candidates minimizing cost_per_1k_usd and maximizing objective (f1 or coverage)."""
    def obj(c: dict) -> float:
        if use_f1 and c.get("f1") is not None:
            return float(c["f1"])
        return float(c["coverage"])

    ordered = sorted(candidates, key=lambda c: (c["cost_per_1k_usd"], -obj(c), len(c["tiers"])))
    frontier: list[dict] = []
    best_obj = -1.0
    for c in ordered:
        o = obj(c)
        if o > best_obj + 1e-6:
            frontier.append(c)
            best_obj = o
    return frontier


def _per_domain_routing(tiers: list[str], per_scraper: dict[str, list[dict | None]]) -> dict[str, str]:
    """Recommend starting tier for domains with >= 2 inputs where tier 0 fails 100% and a later tier succeeds."""
    if len(tiers) < 2:
        return {}
    by_dom: dict[str, list[int]] = defaultdict(list)
    n_inputs = max((len(per_scraper.get(t) or []) for t in tiers), default=0)
    for idx in range(n_inputs):
        url = None
        for t in tiers:
            lst = per_scraper.get(t) or []
            if idx < len(lst) and lst[idx] and lst[idx].get("url"):
                url = lst[idx]["url"]
                break
        dom = _domain_of(url)
        if dom:
            by_dom[dom].append(idx)
    overrides: dict[str, str] = {}
    t0 = tiers[0]
    for dom, idxs in sorted(by_dom.items()):
        if len(idxs) < 2:
            continue
        t0_ok = sum(1 for i in idxs if i < len(per_scraper.get(t0) or []) and _is_usable_item(per_scraper[t0][i]))
        if t0_ok > 0:
            continue
        for t in tiers[1:]:
            t_ok = sum(1 for i in idxs if i < len(per_scraper.get(t) or []) and _is_usable_item(per_scraper[t][i]))
            if t_ok > 0:
                overrides[dom] = t
                break
    return overrides


def _cost_per_1k_of(scraper_m: dict, spec=None) -> float:
    cost = scraper_m.get("cost") or {}
    if isinstance(cost.get("declared_per_1k"), (int, float)):
        return float(cost["declared_per_1k"])
    if spec is not None and getattr(spec, "declared_per_1k", None) is not None:
        return float(spec.declared_per_1k)
    if isinstance(cost.get("usd"), (int, float)):
        n_att = ((scraper_m.get("coverage") or {}).get("denominator") or 0)
        if n_att:
            return round(float(cost["usd"]) / n_att * 1000.0, 6)
    if isinstance(cost.get("per_1k_inputs_usd"), (int, float)):
        return float(cost["per_1k_inputs_usd"])
    return 0.0


def optimize_from_eval(
    cfg,
    m: dict,
    *,
    cost_overrides: dict[str, float] | None = None,
    roles: dict[str, str] | None = None,
) -> dict:
    """Run blind cascade simulation over an evaluated scrapeoff result (page or detail/list mode)."""
    scrapers_m = m.get("scrapers") or {}
    names = list(scrapers_m)
    spec_map = {s.name: s for s in cfg.scrapers} if cfg is not None else {}
    kinds = {n: (scrapers_m[n].get("kind") or "command") for n in names}

    costs: dict[str, float] = {}
    for n in names:
        if cost_overrides and n in cost_overrides:
            costs[n] = float(cost_overrides[n])
        else:
            costs[n] = _cost_per_1k_of(scrapers_m[n], spec_map.get(n))

    tier_roles = roles or infer_tier_roles(names, costs, kinds)
    per_scraper: dict[str, list[dict | None]] = {}
    has_truth_f1 = False
    for n in names:
        sm = scrapers_m[n]
        pm = sm.get("page")
        if isinstance(pm, dict) and isinstance(pm.get("per_input"), list):
            per_scraper[n] = pm["per_input"]
            if pm.get("f1") and pm["f1"].get("value") is not None:
                has_truth_f1 = True
        else:
            inp = sm.get("inputs")
            if hasattr(inp, "to_list"):
                inp = inp.to_list()
            per_scraper[n] = inp if isinstance(inp, list) else []

    # Build candidate tier chains: all singles + ordered chains sorted cheap-first (and all 2..3 perms if <=4 scrapers)
    chains: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    cheap_sorted = sorted(names, key=lambda n: (costs.get(n, 0.0), 0 if tier_roles.get(n) == "http" else (1 if tier_roles.get(n) == "browser" else 2), n))
    for n in cheap_sorted:
        t = (n,)
        seen.add(t)
        chains.append([n])
    if len(names) <= 4:
        for r in range(2, len(names) + 1):
            for perm in itertools.permutations(cheap_sorted, r):
                # Keep non-decreasing cost chains (cheap -> expensive)
                if all(costs[perm[i]] <= costs[perm[i + 1]] + 1e-9 for i in range(len(perm) - 1)):
                    if perm not in seen:
                        seen.add(perm)
                        chains.append(list(perm))
    else:
        for r in range(2, min(len(cheap_sorted), 4) + 1):
            t = tuple(cheap_sorted[:r])
            if t not in seen:
                seen.add(t)
                chains.append(list(t))

    candidates = [simulate_chain(ch, per_scraper, costs, roles=tier_roles, use_f1=has_truth_f1) for ch in chains]
    frontier = _pareto_frontier(candidates, use_f1=has_truth_f1)
    # Pick highest-objective candidate on the Pareto frontier (preferring multi-tier tie-breaker for cost efficiency)
    best = frontier[-1] if frontier else candidates[0]
    per_dom = _per_domain_routing(best["tiers"], per_scraper)
    if per_dom:
        best_dom = simulate_chain(best["tiers"], per_scraper, costs, roles=tier_roles, per_domain_start=per_dom, use_f1=has_truth_f1)
        best["policy"]["per_domain"] = per_dom
        best["per_domain_predicted"] = best_dom["policy"]["predicted"]

    return {
        "candidates": candidates,
        "pareto_frontier": frontier,
        "recommended_policy": best["policy"],
        "per_domain": per_dom,
    }


def optimize_report(report_path: Path, *, rows_path: Path | None = None,
                    cost_overrides: dict[str, float] | None = None) -> dict:
    """Load report.json (+ rows.jsonl.gz when available) and compute cascade optimization."""
    from .measure import evaluate_stream
    from .report import doc_from_report
    from .verify import config_from_report

    rp = Path(report_path)
    if rp.is_dir():
        rp = rp / "report.json"
    rep = json.loads(rp.read_text(encoding="utf-8"))
    base = rp.parent
    rf = rep.get("rows_file") or {}
    rpath = rows_path or (base / rf.get("name", "rows.jsonl.gz"))
    if rpath.is_file():
        cfg = config_from_report(rep, base)
        m, _ = evaluate_stream(cfg, doc_from_report(rep), rpath, compact_inputs=False)
        return optimize_from_eval(cfg, m, cost_overrides=cost_overrides)
    # Fallback without rows.jsonl.gz: read inputs.jsonl.gz or inline inputs directly
    return optimize_from_eval(None, rep, cost_overrides=cost_overrides)


def execute_cascade_policy(
    policy: dict,
    fetcher: Callable[[str, str], dict],
    urls: list[str],
    *,
    truth_path: Path | None = None,
) -> dict:
    """Execute a saved `cascade_policy.json` against a live/replayed fetcher(tier_name, url) -> row dict.

    Returns measured {n_inputs, coverage, f1, cost_per_1k_usd, avg_latency_s, p95_latency_s, calls_by_tier}.
    """
    tiers_info = policy.get("tiers") or []
    tiers = [t["name"] for t in tiers_info]
    roles = {t["name"]: t.get("role", "http") for t in tiers_info}
    costs = {t["name"]: float(t.get("cost_per_1k_usd", 0.0)) for t in tiers_info}
    per_domain = policy.get("per_domain") or {}
    tier_index = {t: i for i, t in enumerate(tiers)}

    truth_by_url: dict[str, list[str]] = {}
    if truth_path is not None and Path(truth_path).is_file():
        tp = Path(truth_path)
        if tp.suffix.lower() == ".csv":
            csv.field_size_limit(10**9)
            with tp.open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    u = row.get("url") or row.get("input") or ""
                    if u:
                        truth_by_url[u] = smart_tokenize(row.get("truth_text") or row.get("must_include") or "")
        else:
            for line in tp.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                u = obj.get("url") or obj.get("input") or ""
                if u:
                    truth_by_url[u] = smart_tokenize(obj.get("truth_text") or obj.get("must_include") or "")

    calls_by_tier: Counter[str] = Counter({t: 0 for t in tiers})
    total_cost_sum = 0.0
    covered = 0
    f1_vals: list[float] = []
    latencies: list[float] = []

    for url in urls:
        dom = _domain_of(url)
        pos: int | None = tier_index.get(per_domain.get(dom, ""), 0)
        chosen_plain = ""
        chosen_ok = False
        inp_lat = 0.0

        while pos is not None and pos < len(tiers):
            t = tiers[pos]
            calls_by_tier[t] += 1
            total_cost_sum += costs.get(t, 0.0)
            resp = fetcher(t, url) or {}
            content = resp.get("content") or ""
            st = resp.get("status")
            fmt = resp.get("format")
            sec = resp.get("seconds")
            if isinstance(sec, (int, float)):
                inp_lat += float(sec)
            fo = check_page_falseok(content, status=st, headers=resp.get("headers"), url=url,
                                    final_url=resp.get("final_url"), fmt=fmt)
            throttled = is_throttled_429(resp, verdict=fo["verdict"])
            plain = normalize_doc_text(content, fmt)
            words = len(smart_tokenize(plain))
            usable = (fo["verdict"] == "ok" and fo["action"] == "keep" and words > 0 and not throttled)
            if usable:
                chosen_plain = plain
                chosen_ok = True
                break
            action = _effective_action(fo["verdict"], fo["action"], status=st, throttled=throttled)
            if action == "drop":
                chosen_plain = plain
                break
            nxt = _next_tier_index(pos, tiers, action, roles)
            if nxt is None:
                chosen_plain = plain
                break
            pos = nxt

        if chosen_ok:
            covered += 1
        if truth_by_url:
            tw = truth_by_url.get(url) or []
            _, _, f1 = window_scores(smart_tokenize(chosen_plain), tw) if tw else (0.0, 0.0, 0.0)
            f1_vals.append(f1)
        latencies.append(inp_lat)

    n = len(urls)
    lat_stats = latency_percentiles(latencies)
    return {
        "n_inputs": n,
        "coverage": round(covered / n, 6) if n else 0.0,
        "f1": round(statistics.mean(f1_vals), 6) if f1_vals else None,
        "cost_per_1k_usd": round(total_cost_sum / n, 6) if n else 0.0,
        "avg_latency_s": round(statistics.mean(latencies), 3) if latencies else None,
        "p95_latency_s": lat_stats["p95"] if lat_stats else None,
        "calls_by_tier": dict(calls_by_tier),
    }
