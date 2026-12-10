"""Page mode (`mode = "page"`, field type `document`):
- Snippet recall/precision/F1 (linear-time sliding Counter)
- must_exclude / lie_text noise check
- 5-gram Jaccard similarity (>= 0.85) for document stability & cross-scraper agreement
- falseok.check_page() delegation (verdict + action)
- Reference-free clean_token_ratio, tokens/page p50/p95, cost per 1M clean tokens
- target_drifted vs scraper_miss separation (review #6)
- 429/quota delivery split + latency-SLA coverage (review #7)

Snippet recall/precision/F1 follow the open-source scrape-evals QualityAnalyzer (MIT License, Copyright 2025 Firecrawl).
"""
from __future__ import annotations

import csv
import html
import json
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

from .config import Config
from .link import Linker
from .stats import latency_percentiles, percentile, wilson_ci

DOCUMENT_SIMILARITY = 0.85
DRIFT_TRUTH_RECALL_THRESHOLD = 0.50
DOMAIN_BOILERPLATE_MIN_PAGES = 5

_TOK_RE = re.compile(r"\d+/\d+|[\w'-]+")
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`]+`")
_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_PREFIX_RE = re.compile(r"^[#>\-\*\+\s]+", re.MULTILINE)
_MD_EMPH_RE = re.compile(r"[*_]{1,3}([^*_]+)[*_]{1,3}")
_WS_RE = re.compile(r"\s+")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript|template)\b[^>]*>[\s\S]*?</\1>", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_THROTTLE_ERR_RE = re.compile(r"\b429\b|rate[\s_-]*limit|too many requests|quota[\s_-]*exceeded", re.I)


def smart_tokenize(text: str | None) -> list[str]:
    """Tokenize text identically to the reference QualityAnalyzer.smart_tokenize."""
    return _TOK_RE.findall((text or "").lower())


def strip_markdown(md: str | None) -> str:
    """Strip markdown syntax identically to the reference QualityAnalyzer.strip_markdown."""
    if not md:
        return ""
    t = _CODE_FENCE_RE.sub(" ", md)
    t = _INLINE_CODE_RE.sub(" ", t)
    t = _MD_IMG_RE.sub(r"\1", t)
    t = _MD_LINK_RE.sub(r"\1", t)
    t = _MD_PREFIX_RE.sub("", t)
    t = _MD_EMPH_RE.sub(r"\1", t)
    t = t.replace("|", " ")
    return _WS_RE.sub(" ", t).strip()


def strip_html(raw: str | None) -> str:
    """Extract visible plain text from HTML without external dependencies."""
    if not raw:
        return ""
    t = _SCRIPT_STYLE_RE.sub(" ", raw)
    t = _HTML_TAG_RE.sub(" ", t)
    t = html.unescape(t)
    return _WS_RE.sub(" ", t).strip()


def normalize_doc_text(content: str | None, fmt: str | None = None) -> str:
    """Normalize document content according to format ('markdown', 'html', or plain text)."""
    if not content:
        return ""
    f = (fmt or "").lower()
    if f == "markdown":
        return strip_markdown(content)
    if f == "html":
        return strip_html(content)
    return content


def window_scores(content_tokens: list[str], imp_tokens: list[str]) -> tuple[float, float, float]:
    """Best-window snippet (recall, precision, f1) using linear-time sliding Counter.

    Matches the reference QualityAnalyzer.window_scores identically.
    """
    if not content_tokens or not imp_tokens:
        return 0.0, 0.0, 0.0
    win = max(len(imp_tokens), 1)
    imp_set = set(imp_tokens)
    cnt: Counter[str] = Counter()
    hit = 0
    best_r = 0.0
    best_p = 0.0
    n = max(len(content_tokens) - win + 1, 1)
    for t in content_tokens[:win]:
        cnt[t] += 1
        if cnt[t] == 1 and t in imp_set:
            hit += 1
    inv_imp = 1.0 / len(imp_set)
    for i in range(n):
        if i:
            o = content_tokens[i - 1]
            a = content_tokens[i + win - 1]
            cnt[o] -= 1
            if cnt[o] == 0:
                del cnt[o]
                if o in imp_set:
                    hit -= 1
            cnt[a] += 1
            if cnt[a] == 1 and a in imp_set:
                hit += 1
        r = hit * inv_imp
        p = hit / (len(cnt) or 1)
        if r > best_r or (abs(r - best_r) < 1e-9 and p > best_p):
            best_r = r
            best_p = p
    f1 = (2.0 * best_r * best_p / (best_r + best_p)) if (best_r + best_p) > 0 else 0.0
    return best_r, best_p, f1


def ngram_set(tokens: list[str], n: int = 5) -> set[tuple[str, ...]]:
    """Return the set of n-grams (or unigrams when len(tokens) < n)."""
    if not tokens:
        return set()
    if len(tokens) < n:
        return {(t,) for t in tokens}
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


def ngram_jaccard(a: str | None, b: str | None, n: int = 5) -> float:
    """5-gram Jaccard similarity between two documents (0.0..1.0)."""
    ta = smart_tokenize(a)
    tb = smart_tokenize(b)
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    sa = ngram_set(ta, n)
    sb = ngram_set(tb, n)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


def _looks_like_html(text: str) -> bool:
    head = text[:512].lstrip().lower()
    return head.startswith("<!doctype") or head.startswith("<html") or "<body" in head


def check_page_falseok(
    content: str | None,
    *,
    status: int | None = None,
    headers=None,
    url: str | None = None,
    final_url: str | None = None,
    fmt: str | None = None,
) -> dict:
    """Delegate page judgment to falseok.check_page(), returning {verdict, action, reason, vendor, confidence}."""
    if not content and status is None:
        return {"verdict": None, "action": "retry", "reason": "no content or status", "vendor": None, "confidence": None}
    try:
        import falseok
    except Exception:
        return {"verdict": "ok" if content else "empty_shell", "action": "keep" if content else "render_js",
                "reason": "falseok unavailable", "vendor": None, "confidence": None}
    raw = content or ""
    if (fmt or "").lower() == "html" or _looks_like_html(raw):
        page = raw
    else:
        plain = strip_markdown(raw) if (fmt or "").lower() == "markdown" else raw
        page = f"<html><body><p>{html.escape(plain)}</p></body></html>"
    res = falseok.check_page(page, status=status, headers=headers, url=url, final_url=final_url)
    return {
        "verdict": res.verdict,
        "action": res.action,
        "reason": res.reason,
        "vendor": res.vendor,
        "confidence": res.confidence,
    }


def is_throttled_429(row: dict, verdict: str | None = None) -> bool:
    """Return True when a row was lost to HTTP 429 / quota / rate-limit throttling."""
    st = row.get("status")
    if st is None:
        st = row.get("status_code")
    try:
        if st is not None and int(st) == 429:
            return True
    except (TypeError, ValueError):
        pass
    if verdict == "rate_limited":
        return True
    for k in ("error", "errorMessage", "error_message"):
        ev = row.get(k)
        if isinstance(ev, str) and ev and _THROTTLE_ERR_RE.search(ev):
            return True
    return False


def _domain_of(url: str | None) -> str:
    if not url:
        return ""
    try:
        host = (urlparse(url).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except ValueError:
        return ""


def clean_token_ratio(texts: list[str], urls: list[str] | None = None) -> list[float]:
    """Reference-free clean_token_ratio per page (review cut #4 + v2 #1).

    Combines single-page intrinsic noise (markdown link URLs, repeated short nav lines) with
    same-domain repeated-line/5-gram boilerplate detection when a domain has >= 5 pages.
    """
    n = len(texts)
    if n == 0:
        return []
    # Group pages by domain for cross-page boilerplate when a domain has >= DOMAIN_BOILERPLATE_MIN_PAGES
    by_domain: dict[str, list[int]] = defaultdict(list)
    if urls and len(urls) == n:
        for i, u in enumerate(urls):
            dom = _domain_of(u)
            if dom:
                by_domain[dom].append(i)

    domain_boiler_ngrams: dict[str, set[tuple[str, ...]]] = {}
    for dom, idxs in by_domain.items():
        if len(idxs) < DOMAIN_BOILERPLATE_MIN_PAGES:
            continue
        ng_doc_freq: Counter[tuple[str, ...]] = Counter()
        for i in idxs:
            toks = smart_tokenize(strip_markdown(texts[i]))
            for ng in ngram_set(toks, 5):
                ng_doc_freq[ng] += 1
        thresh = max(3, int(0.50 * len(idxs)))
        domain_boiler_ngrams[dom] = {ng for ng, c in ng_doc_freq.items() if c >= thresh}

    ratios: list[float] = []
    for i, raw in enumerate(texts):
        if not raw:
            ratios.append(0.0)
            continue
        # 1. Intrinsic noise: markdown link targets + repeated short lines within the page
        raw_toks = smart_tokenize(raw)
        if not raw_toks:
            ratios.append(0.0)
            continue
        stripped = strip_markdown(raw)
        lines = [l.strip() for l in stripped.splitlines() if l.strip()]
        line_counts = Counter(lines)
        kept_lines = []
        for l in lines:
            # Drop repeated boilerplate lines (same line appearing >=2 times on one page)
            if line_counts[l] >= 2 and len(l) < 200:
                continue
            kept_lines.append(l)
        clean_toks = smart_tokenize("\n".join(kept_lines)) if kept_lines else smart_tokenize(stripped)
        # 2. Same-domain boilerplate n-gram filtering when domain has >= 5 pages
        dom = _domain_of(urls[i]) if urls and i < len(urls) else ""
        boiler = domain_boiler_ngrams.get(dom)
        if boiler and len(clean_toks) >= 5:
            boiler_pos = bytearray(len(clean_toks))
            for pos in range(len(clean_toks) - 4):
                if tuple(clean_toks[pos:pos + 5]) in boiler:
                    for k in range(pos, pos + 5):
                        boiler_pos[k] = 1
            clean_count = sum(1 for b in boiler_pos if not b)
        else:
            clean_count = len(clean_toks)
        ratios.append(round(min(1.0, clean_count / max(len(raw_toks), 1)), 6))
    return ratios


def read_page_truth(path: Path, cfg: Config) -> dict[int, dict]:
    """Read page truth from a scrape-evals style CSV (`url,truth_text,lie_text`) or JSONL
    (`input`/`url`, `must_include`/`truth_text`, `must_exclude`/`lie_text`)."""
    linker = Linker(cfg.inputs)
    out: dict[int, dict] = {}
    if path.suffix.lower() == ".csv":
        csv.field_size_limit(10**9)
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                u = row.get("url") or row.get("input") or ""
                if not u:
                    continue
                idx, _ = linker.find(u)
                if idx is None:
                    continue
                truth_text = row.get("truth_text") or row.get("must_include") or ""
                lie_text = row.get("lie_text") or row.get("must_exclude") or ""
                out[idx] = {
                    "url": u,
                    "truth_text": truth_text,
                    "lie_text": lie_text,
                    "truth_tokens": smart_tokenize(truth_text),
                    "lie_tokens": smart_tokenize(lie_text),
                }
    else:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"truth line {n}: not a JSON object")
            u = obj.get("input") or obj.get("url") or ""
            idx, _ = linker.find(u)
            if idx is None:
                continue
            inc = obj.get("must_include") if "must_include" in obj else obj.get("truth_text", "")
            exc = obj.get("must_exclude") if "must_exclude" in obj else obj.get("lie_text", "")
            if isinstance(inc, list):
                inc = " ".join(str(x) for x in inc)
            if isinstance(exc, list):
                exc = " ".join(str(x) for x in exc)
            out[idx] = {
                "url": u,
                "truth_text": str(inc or ""),
                "lie_text": str(exc or ""),
                "truth_tokens": smart_tokenize(str(inc or "")),
                "lie_tokens": smart_tokenize(str(exc or "")),
            }
    return out


def _doc_field_name(cfg: Config) -> str:
    for name, sp in cfg.fields.items():
        if sp.type == "document":
            return name
    for cand in ("content", "markdown", "text", "body", "html"):
        if cand in cfg.fields:
            return cand
    for name, sp in cfg.fields.items():
        if name != cfg.bench.key and sp.type == "text":
            return name
    return next(iter(cfg.fields))


def _row_latency_s(raw: dict) -> float | None:
    for k in ("seconds", "latency_s"):
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    lms = raw.get("latency_ms")
    if isinstance(lms, (int, float)) and not isinstance(lms, bool):
        return float(lms) / 1000.0
    return None


def evaluate_page_mode(
    cfg: Config,
    doc: dict,
    raw_rows_by_scraper: dict[str, dict[int, dict]],
    scrapers_out: dict[str, dict],
    *,
    page_truth: dict[int, dict] | None = None,
) -> dict:
    """Compute page-mode metrics, falseok verdicts/actions, 429/quota delivery split, SLA coverage,
    and target_drifted vs scraper_miss separation across all scrapers.

    raw_rows_by_scraper[scraper_name][input_index] = latest raw row dict for that input.
    Mutates scrapers_out[s.name] in place with `page`, `delivery`, and optional `coverage_within_sla`.
    Returns top-level `drift` dict (if page_truth present) or {}.
    """
    n_inputs = len(cfg.inputs)
    urls = [inp.value for inp in cfg.inputs]
    doc_field = _doc_field_name(cfg)
    sla_s = cfg.bench.sla_s

    per_scraper_pages: dict[str, list[dict | None]] = {}
    per_scraper_texts: dict[str, dict[int, str]] = {}

    for s in cfg.scrapers:
        s_rows = raw_rows_by_scraper.get(s.name) or {}
        content_path = s.field_path(doc_field)
        pages: list[dict | None] = [None] * n_inputs
        raw_texts: list[str] = [""] * n_inputs
        clean_texts: dict[int, str] = {}
        verdict_counts: Counter[str] = Counter()
        delivered_n = 0
        throttled_n = 0
        sla_good_n = 0
        token_counts: list[int] = []
        lat_samples: list[float] = []

        for idx in range(n_inputs):
            raw = s_rows.get(idx)
            if raw is None:
                continue
            content = raw.get(content_path) if "." not in content_path else None
            if content is None and "." in content_path:
                from .util import get_path
                content = get_path(raw, content_path)
            content_s = content if isinstance(content, str) else ""
            raw_texts[idx] = content_s
            fmt = raw.get("format") or s.format
            plain = normalize_doc_text(content_s, fmt)
            toks = smart_tokenize(plain)
            n_toks = len(toks)
            if n_toks > 0:
                token_counts.append(n_toks)

            st = raw.get("status") if "status" in raw else raw.get("status_code")
            hdrs = raw.get("headers")
            final_url = raw.get("final_url")
            fo = check_page_falseok(content_s, status=st, headers=hdrs, url=urls[idx], final_url=final_url, fmt=fmt)
            verdict = fo["verdict"]
            action = fo["action"]
            if verdict is not None:
                verdict_counts[verdict] += 1

            throttled = is_throttled_429(raw, verdict=verdict)
            if throttled:
                throttled_n += 1
            else:
                delivered_n += 1

            lat = _row_latency_s(raw)
            if lat is not None:
                lat_samples.append(lat)

            rec = prec = f1 = 0.0
            exc_hit = 0.0
            has_truth = False
            if page_truth is not None and idx in page_truth:
                pt = page_truth[idx]
                tw = pt["truth_tokens"]
                lw = pt["lie_tokens"]
                has_truth = bool(tw)
                if tw:
                    rec, prec, f1 = window_scores(toks, tw)
                if lw and toks:
                    exc_r, _, _ = window_scores(toks, lw)
                    exc_hit = exc_r

            if verdict == "ok" and plain:
                clean_texts[idx] = plain

            # Within SLA: page is clean/good (verdict == "ok" and non-empty) and latency <= sla_s
            is_clean_ok = (verdict == "ok" and bool(plain) and not throttled)
            if sla_s is not None and is_clean_ok and lat is not None and lat <= sla_s:
                sla_good_n += 1

            pages[idx] = {
                "input_index": idx,
                "url": urls[idx],
                "status": st,
                "error": raw.get("error"),
                "seconds": lat,
                "words": n_toks,
                "verdict": verdict,
                "action": action,
                "confidence": fo["confidence"],
                "reason": fo["reason"],
                "throttled_429": throttled,
                "has_truth": has_truth,
                "recall": round(rec, 6),
                "precision": round(prec, 6),
                "f1": round(f1, 6),
                "excluded_hit": round(exc_hit, 6),
            }

        per_scraper_pages[s.name] = pages
        per_scraper_texts[s.name] = clean_texts

        # Clean token ratio & cost per 1M clean tokens
        ct_ratios = clean_token_ratio(raw_texts, urls)
        non_empty_ratios = [r for r, txt in zip(ct_ratios, raw_texts) if txt]
        avg_clean_ratio = round(statistics.mean(non_empty_ratios), 6) if non_empty_ratios else None
        total_clean_tokens = sum(
            int(round((p["words"] if p else 0) * r))
            for p, r in zip(pages, ct_ratios)
        )
        cost_usd = (scrapers_out[s.name].get("cost") or {}).get("usd")
        cost_per_1m = (
            round(float(cost_usd) / total_clean_tokens * 1_000_000, 6)
            if isinstance(cost_usd, (int, float)) and total_clean_tokens > 0
            else None
        )

        got_pages = [p for p in pages if p is not None]
        deliv_pages = [p for p in got_pages if not p["throttled_429"]]
        f1_all = round(statistics.mean(p["f1"] for p in got_pages), 6) if (page_truth is not None and got_pages) else None
        rec_all = round(statistics.mean(p["recall"] for p in got_pages), 6) if (page_truth is not None and got_pages) else None
        prec_all = round(statistics.mean(p["precision"] for p in got_pages), 6) if (page_truth is not None and got_pages) else None
        f1_deliv = round(statistics.mean(p["f1"] for p in deliv_pages), 6) if (page_truth is not None and deliv_pages) else None
        exc_vals = [p["excluded_hit"] for p in got_pages if p["has_truth"]]
        exc_avg = round(statistics.mean(exc_vals), 6) if exc_vals else None

        sorted_toks = sorted(token_counts)
        tok_stats = {
            "p50": int(percentile(sorted_toks, 0.50)) if sorted_toks else None,
            "p95": int(percentile(sorted_toks, 0.95)) if sorted_toks else None,
            "total_clean": total_clean_tokens,
            "n": len(sorted_toks),
        }

        attempted_n = len(got_pages)
        good_deliv = sum(1 for p in deliv_pages if p["verdict"] == "ok" and p["words"] > 0)
        scrapers_out[s.name]["delivery"] = {
            "attempted": attempted_n,
            "delivered": delivered_n,
            "throttled_429": throttled_n,
            "delivered_rate": round(delivered_n / attempted_n, 6) if attempted_n else None,
            "good_on_delivered": round(good_deliv / delivered_n, 6) if delivered_n else None,
            "f1_delivered": f1_deliv,
        }
        if sla_s is not None:
            scrapers_out[s.name]["coverage_within_sla"] = {
                "sla_s": sla_s,
                "value": round(sla_good_n / n_inputs, 6) if n_inputs else None,
                "numerator": sla_good_n,
                "denominator": n_inputs,
                "n": n_inputs,
                "wilson_95": wilson_ci(sla_good_n, n_inputs),
            }
        if lat_samples and "latency_s" not in scrapers_out[s.name]["speed"]:
            scrapers_out[s.name]["speed"]["latency_s"] = latency_percentiles(lat_samples)

        scrapers_out[s.name]["page"] = {
            "f1": {"value": f1_all, "n": len(got_pages)} if page_truth is not None else None,
            "f1_delivered": {"value": f1_deliv, "n": len(deliv_pages)} if page_truth is not None else None,
            "recall": {"value": rec_all, "n": len(got_pages)} if page_truth is not None else None,
            "precision": {"value": prec_all, "n": len(got_pages)} if page_truth is not None else None,
            "excluded_hit_rate": exc_avg,
            "tokens_per_page": tok_stats,
            "clean_token_ratio": avg_clean_ratio,
            "cost_per_1m_clean_tokens_usd": cost_per_1m,
            "verdicts": dict(sorted(verdict_counts.items())),
            "per_input": pages,
        }

    # --- review #6: Live target_drifted vs scraper_miss separation ---
    drift_out: dict = {}
    if page_truth is not None:
        scraper_names = [s.name for s in cfg.scrapers]
        drifted_indices: list[int] = []
        scraper_miss_indices: list[int] = []
        matched_indices: list[int] = []

        for idx in range(n_inputs):
            pt = page_truth.get(idx)
            if not pt or not pt["truth_tokens"]:
                continue
            # Check if ANY scraper matched truth
            any_matched = False
            for sn in scraper_names:
                p = per_scraper_pages[sn][idx]
                if p is not None and p["recall"] >= DRIFT_TRUTH_RECALL_THRESHOLD:
                    any_matched = True
                    break
            if any_matched:
                matched_indices.append(idx)
                continue
            # 0 scrapers matched truth -> check if >= 2 clean scrapers agree on new content
            clean_outputs = [
                (sn, per_scraper_texts[sn][idx])
                for sn in scraper_names
                if idx in per_scraper_texts[sn]
            ]
            if len(clean_outputs) >= 2:
                # All clean scrapers must agree with each other (5-gram Jaccard >= 0.85)
                all_agree = True
                for i in range(len(clean_outputs)):
                    for j in range(i + 1, len(clean_outputs)):
                        if ngram_jaccard(clean_outputs[i][1], clean_outputs[j][1]) < DOCUMENT_SIMILARITY:
                            all_agree = False
                            break
                    if not all_agree:
                        break
                if all_agree:
                    drifted_indices.append(idx)
                    continue
            scraper_miss_indices.append(idx)

        drifted_set = set(drifted_indices)
        drift_out = {
            "total_with_truth": len(matched_indices) + len(drifted_indices) + len(scraper_miss_indices),
            "matched": len(matched_indices),
            "target_drifted": len(drifted_indices),
            "scraper_miss": len(scraper_miss_indices),
            "drifted_indices": drifted_indices,
        }
        # Compute live_adjusted_f1 (excluding target_drifted inputs) per scraper
        for sn in scraper_names:
            non_drifted = [
                p for idx, p in enumerate(per_scraper_pages[sn])
                if p is not None and idx not in drifted_set
            ]
            adj_f1 = round(statistics.mean(p["f1"] for p in non_drifted), 6) if non_drifted else None
            scrapers_out[sn]["page"]["live_adjusted_f1"] = {"value": adj_f1, "n": len(non_drifted)}

    return drift_out
