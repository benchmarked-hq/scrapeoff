"""Targeted failure/fake/disagreement evidence (`evidence.jsonl.gz`, v2 #6).

Captures evidence ONLY for failed, fake-flagged, or disagreeing inputs:
- HTTP status, redacted headers, firing rule + context snippet
- First 64 KB of body (`body_preview`) + `body_sha256` of the full raw body
- Word-level diff tokens for disagreeing fields
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import zlib
from collections import Counter
from html import escape as _escape

MAX_BODY_BYTES = 65_536
EVIDENCE_FILE = "evidence.jsonl.gz"
REPORT_PREVIEW_LIMIT = 30
REPORT_PREVIEW_CHARS = 512

_SECRET_HEADER_RE = re.compile(r"auth|cookie|token|key|secret|passw|session|credential", re.I)


def _truncate_utf8(text: str, max_bytes: int = MAX_BODY_BYTES) -> str:
    b = text.encode("utf-8", errors="replace")
    if len(b) <= max_bytes:
        return text
    return b[:max_bytes].decode("utf-8", errors="ignore")


def _body_and_sha(raw: dict | None, fallback_text: str = "") -> tuple[str, str]:
    """Extract primary body string from a raw row (or canonical JSON fallback) -> (<=64KB preview, sha256 of full)."""
    full = ""
    if isinstance(raw, dict):
        for k in ("html", "body", "content", "markdown", "text", "title", "description"):
            v = raw.get(k)
            if isinstance(v, str) and v:
                full = v
                break
        if not full:
            full = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    else:
        full = str(fallback_text or "")
    sha = "sha256:" + hashlib.sha256(full.encode("utf-8", errors="replace")).hexdigest()
    return _truncate_utf8(full, MAX_BODY_BYTES), sha


def _sanitize_headers(hdrs) -> dict[str, str]:
    if not isinstance(hdrs, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in hdrs.items():
        ks = str(k)
        if _SECRET_HEADER_RE.search(ks):
            out[ks] = "[redacted]"
        else:
            out[ks] = str(v)[:300]
    return out


def _context_around(text: str, needle: str, radius: int = 120) -> str:
    if not text:
        return ""
    if needle:
        idx = text.lower().find(needle.lower())
        if idx >= 0:
            lo = max(0, idx - radius)
            hi = min(len(text), idx + len(needle) + radius)
            prefix = "..." if lo > 0 else ""
            suffix = "..." if hi < len(text) else ""
            return prefix + text[lo:hi].replace("\n", " ").strip() + suffix
    snippet = text[: radius * 2].replace("\n", " ").strip()
    return snippet + ("..." if len(text) > radius * 2 else "")


def word_diff_tokens(a: str, b: str) -> list[dict]:
    """Compute word-level diff tokens [{'op': 'eq'|'del'|'ins', 'text': '...'}]."""
    wa = str(a or "").split()
    wb = str(b or "").split()
    sm = difflib.SequenceMatcher(a=wa, b=wb, autojunk=False)
    out: list[dict] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out.append({"op": "eq", "text": " ".join(wa[i1:i2])})
        elif tag == "delete":
            out.append({"op": "del", "text": " ".join(wa[i1:i2])})
        elif tag == "insert":
            out.append({"op": "ins", "text": " ".join(wb[j1:j2])})
        elif tag == "replace":
            out.append({"op": "del", "text": " ".join(wa[i1:i2])})
            out.append({"op": "ins", "text": " ".join(wb[j1:j2])})
    return out


def word_diff_html(a: str, b: str) -> str:
    """Render HTML-escaped word diff using <del> and <ins> tags (zero JS)."""
    parts: list[str] = []
    for tok in word_diff_tokens(a, b):
        op = tok["op"]
        txt = _escape(tok["text"], quote=True)
        if op == "eq":
            parts.append(txt)
        elif op == "del":
            parts.append(f'<del class="wd-del">{txt}</del>')
        elif op == "ins":
            parts.append(f'<ins class="wd-ins">{txt}</ins>')
    return " ".join(parts)


def build_evidence(cfg, eval_m: dict, rows: list[dict] | None = None, *, max_items: int = 200) -> list[dict]:
    """Build targeted evidence list ONLY for failed, fake-flagged, and disagreeing inputs."""
    items: list[dict] = []
    inputs = cfg.inputs if cfg is not None else []
    n_inputs = len(inputs)
    scrapers_m = eval_m.get("scrapers") or {}

    # Index raw rows by (scraper, input_index) only if rows list was provided
    raw_by_si: dict[tuple[str, int], dict] = {}
    if rows:
        for r in rows:
            if not isinstance(r, dict):
                continue
            ii = r.get("input_index")
            sn = r.get("scraper")
            rw = r.get("row")
            if isinstance(sn, str) and isinstance(ii, int) and isinstance(rw, dict):
                raw_by_si[(sn, ii)] = rw

    def inp_str(idx) -> str:
        if isinstance(idx, int) and 0 <= idx < n_inputs:
            return inputs[idx].value
        return f"#{idx}" if idx is not None else ""

    # 1. Fake-flagged rows
    seen_fake: set[tuple[str, int | None]] = set()
    for sn, sm in scrapers_m.items():
        fake_ex = ((sm.get("fake_rows") or {}).get("examples") or [])
        for ex in fake_ex:
            if len(items) >= max_items:
                break
            ii = ex.get("input_index")
            seen_fake.add((sn, ii))
            reasons = ex.get("reasons") or []
            rule = "; ".join(str(r) for r in reasons) if reasons else "fake"
            needle = reasons[0].split(":", 1)[1].strip() if (reasons and ":" in str(reasons[0])) else ""
            raw = raw_by_si.get((sn, ii)) if isinstance(ii, int) else None
            fallback = json.dumps(ex.get("values") or {}, ensure_ascii=False, sort_keys=True)
            preview, sha = _body_and_sha(raw, fallback)
            status = raw.get("status") if isinstance(raw, dict) else None
            headers = _sanitize_headers(raw.get("headers")) if isinstance(raw, dict) else {}
            items.append({
                "category": "fake",
                "scraper": sn,
                "input_index": ii,
                "input": inp_str(ii),
                "status": status,
                "headers": headers,
                "rule": rule,
                "context": _context_around(preview, needle),
                "body_preview": preview,
                "body_sha256": sha,
            })

    # 2. Failed / unresolved inputs (skip those already captured as fake for the same scraper+input)
    for sn, sm in scrapers_m.items():
        inp_data = sm.get("inputs")
        if hasattr(inp_data, "unresolved_summary"):
            _, bad_list = inp_data.unresolved_summary(min(50, max_items))
        elif isinstance(inp_data, list):
            bad_list = [x for x in inp_data if isinstance(x, dict) and x.get("state") != "resolved"][:50]
        else:
            bad_list = []
        for entry in bad_list:
            if len(items) >= max_items:
                break
            ii = entry.get("index")
            if (sn, ii) in seen_fake:
                continue
            errs = entry.get("errors") or []
            rule = "; ".join(str(x) for x in errs) if errs else f"state:{entry.get('state', 'missed')}"
            raw = raw_by_si.get((sn, ii)) if isinstance(ii, int) else None
            preview, sha = _body_and_sha(raw, rule)
            status = raw.get("status") if isinstance(raw, dict) else None
            headers = _sanitize_headers(raw.get("headers")) if isinstance(raw, dict) else {}
            items.append({
                "category": "failed",
                "scraper": sn,
                "input_index": ii,
                "input": inp_str(ii),
                "status": status,
                "headers": headers,
                "rule": rule,
                "context": _context_around(preview, errs[0][:40] if errs else ""),
                "body_preview": preview,
                "body_sha256": sha,
            })

    # 3. Disagreeing inputs (pair or majority)
    dis = eval_m.get("disagreement") or {}
    mode = dis.get("mode")
    if mode == "pair":
        s_pair = dis.get("scrapers") or []
        if len(s_pair) == 2:
            a, b = s_pair
            for fname, fm in (dis.get("fields") or {}).items():
                for ex in (fm.get("examples") or []):
                    if len(items) >= max_items:
                        break
                    va = str(ex.get(a, ""))
                    vb = str(ex.get(b, ""))
                    match_s = str(ex.get("match", ""))
                    combined = f"{a}: {va}\n{b}: {vb}"
                    preview, sha = _body_and_sha(None, combined)
                    items.append({
                        "category": "disagree",
                        "scraper": f"{a} vs {b}",
                        "input_index": None,
                        "input": match_s,
                        "status": None,
                        "headers": {},
                        "rule": f"disagree:{fname}",
                        "context": f"{fname}: {a} vs {b}",
                        "left_label": a,
                        "right_label": b,
                        "left_value": va,
                        "right_value": vb,
                        "diff": word_diff_tokens(va, vb),
                        "body_preview": preview,
                        "body_sha256": sha,
                    })
    elif mode == "majority":
        for sn, fdict in (dis.get("fields") or {}).items():
            for fname, fm in (fdict or {}).items():
                for ex in (fm.get("examples") or []):
                    if len(items) >= max_items:
                        break
                    val = str(ex.get("value", ""))
                    maj = str(ex.get("majority", ""))
                    match_s = str(ex.get("match", ""))
                    combined = f"majority: {maj}\n{sn}: {val}"
                    preview, sha = _body_and_sha(None, combined)
                    items.append({
                        "category": "disagree",
                        "scraper": sn,
                        "input_index": None,
                        "input": match_s,
                        "status": None,
                        "headers": {},
                        "rule": f"deviates:{fname}",
                        "context": f"{fname}: {sn} vs majority",
                        "left_label": "majority",
                        "right_label": sn,
                        "left_value": maj,
                        "right_value": val,
                        "diff": word_diff_tokens(maj, val),
                        "body_preview": preview,
                        "body_sha256": sha,
                    })

    return items


def build_evidence_blob(items: list[dict]) -> tuple[bytes, str]:
    """Encode evidence items as gzipped JSONL + sha256 fingerprint."""
    comp = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=16 + zlib.MAX_WBITS)
    h = hashlib.sha256()
    chunks: list[bytes] = []
    for item in items:
        line = (json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        c = comp.compress(line)
        if c:
            h.update(c)
            chunks.append(c)
    tail = comp.flush()
    if tail:
        h.update(tail)
        chunks.append(tail)
    return b"".join(chunks), "sha256:" + h.hexdigest()


def summarize_evidence_for_report(items: list[dict], file_fp: str) -> dict:
    """Compact bounded evidence summary for report.json (<= 30 preview items, keeping report.json <= 200 KB)."""
    by_cat = Counter(e.get("category", "other") for e in items)
    previews: list[dict] = []
    for e in items[:REPORT_PREVIEW_LIMIT]:
        p = dict(e)
        bp = p.get("body_preview")
        if isinstance(bp, str) and len(bp) > REPORT_PREVIEW_CHARS:
            p["body_preview"] = bp[:REPORT_PREVIEW_CHARS] + "..."
        previews.append(p)
    return {
        "count": len(items),
        "by_category": dict(sorted(by_cat.items())),
        "file": EVIDENCE_FILE,
        "file_fingerprint": file_fp,
        "items": previews,
    }
