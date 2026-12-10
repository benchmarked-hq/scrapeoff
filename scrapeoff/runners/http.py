"""Generic zero-dependency HTTP scraper runner (`runner = "http"`, review #9 / Cuts #1).

Supports URL/body templates ({input}, {input:url}), ${ENV_VAR} header expansion, JSON path extraction,
concurrency, token-bucket rate limiting, honest cost metering (per_request / per_200 / per_credit / cost_header),
and falseok.check_page() / check_api() metadata capture.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from ..util import get_path
from .apify import RunResult

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SAFE_RESP_HEADERS = frozenset((
    "content-type", "content-length", "content-encoding", "server", "cf-ray", "cf-mitigated",
    "retry-after", "x-ratelimit-remaining", "x-ratelimit-reset", "x-credits-used", "x-cost-usd",
    "location", "cache-control", "x-robots-tag",
))


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expand_env(s: str, env=None) -> str:
    e = os.environ if env is None else env
    return _ENV_RE.sub(lambda m: e.get(m.group(1), ""), s)


def _subst_input(obj: Any, inp_val: str, *, env=None) -> Any:
    if isinstance(obj, str):
        s = _expand_env(obj, env=env)
        if "{input:url}" in s:
            s = s.replace("{input:url}", urllib.parse.quote(inp_val, safe=""))
        if "{input}" in s:
            s = s.replace("{input}", inp_val)
        return s
    if isinstance(obj, dict):
        return {k: _subst_input(v, inp_val, env=env) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_subst_input(v, inp_val, env=env) for v in obj]
    return obj


class _RateLimiter:
    """Thread-safe simple token-bucket pacing for rate_limit_rps."""

    def __init__(self, rps: float | None):
        self.interval = (1.0 / float(rps)) if (rps and rps > 0) else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def acquire(self) -> None:
        if self.interval <= 0.0:
            return
        with self._lock:
            now = time.monotonic()
            wait = self._next - now
            if wait > 0:
                self._next += self.interval
            else:
                self._next = now + self.interval
                wait = 0.0
        if wait > 0:
            time.sleep(wait)


class HttpRunner:
    """Zero-dependency HTTP runner built on Python stdlib urllib.request."""

    def __init__(self, env=None, max_body_bytes: int = 8 * 1024 * 1024):
        self.env = env
        self.max_body_bytes = max_body_bytes
        self._stop = threading.Event()

    def cancel(self) -> None:
        self._stop.set()

    def _cost_for_response(self, scraper, status: int | None, headers: dict[str, str]) -> float:
        cm = getattr(scraper, "http_cost", None) or {}
        if not cm:
            return 0.0
        if cm.get("per_request") is not None:
            return float(cm["per_request"])
        if cm.get("per_200") is not None:
            return float(cm["per_200"]) if (status is not None and 200 <= status < 300) else 0.0
        if cm.get("per_credit") is not None or cm.get("cost_header"):
            hdr_name = (cm.get("cost_header") or "x-credits-used").lower()
            raw_v = headers.get(hdr_name)
            try:
                units = float(raw_v) if raw_v is not None else 1.0
            except (TypeError, ValueError):
                units = 1.0
            if cm.get("per_credit") is not None:
                return units * float(cm["per_credit"])
            return units
        return 0.0

    def _estimate_cost(self, scraper) -> float:
        """Worst-case metered cost of the next request (used to hold the money cap before sending it)."""
        cm = getattr(scraper, "http_cost", None) or {}
        for k in ("per_request", "per_200"):
            if cm.get(k) is not None:
                return float(cm[k])
        if cm.get("per_credit") is not None:
            return float(cm["per_credit"])
        return 0.0

    def _one_request(self, scraper, inp_val: str, per_req_timeout: float, limiter: _RateLimiter) -> tuple[dict, float, int | None, str | None]:
        limiter.acquire()
        t0 = time.monotonic()
        url = _subst_input(scraper.url, inp_val, env=self.env)
        method = (scraper.method or "GET").upper()
        headers = {}
        for hk, hv in (scraper.headers or {}).items():
            headers[str(hk)] = _subst_input(str(hv), inp_val, env=self.env)
        headers.setdefault("User-Agent", "scrapeoff/2.0")
        data = None
        if scraper.json_body is not None:
            payload = _subst_input(scraper.json_body, inp_val, env=self.env)
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
        elif scraper.body is not None:
            data = str(_subst_input(scraper.body, inp_val, env=self.env)).encode("utf-8")

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        status: int | None = None
        final_url: str | None = url
        resp_headers: dict[str, str] = {}
        raw_bytes = b""
        err: str | None = None
        try:
            with urllib.request.urlopen(req, timeout=per_req_timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                final_url = resp.geturl() or url
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                raw_bytes = resp.read(self.max_body_bytes)
        except urllib.error.HTTPError as e:
            status = e.code
            final_url = getattr(e, "url", None) or url
            if e.headers:
                resp_headers = {k.lower(): v for k, v in e.headers.items()}
            try:
                raw_bytes = e.read(min(self.max_body_bytes, 65536))
            except Exception:
                raw_bytes = b""
            err = f"HTTP {e.code}"
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:160]}"

        elapsed = time.monotonic() - t0
        cost = self._cost_for_response(scraper, status, resp_headers)
        text = raw_bytes.decode("utf-8", errors="replace")

        inp_key = scraper.input_field or "url"
        content_field = getattr(scraper, "content_field", None) or "content"
        row: dict[str, Any] = {
            inp_key: inp_val,
            "status": status,
            "final_url": final_url,
            "latency_ms": round(elapsed * 1000.0, 2),
            "seconds": round(elapsed, 4),
        }
        safe_hdrs = {k: v for k, v in resp_headers.items() if k in _SAFE_RESP_HEADERS}
        if safe_hdrs:
            row["headers"] = safe_hdrs
        if err:
            row["error"] = err

        extracted = None
        ct = resp_headers.get("content-type", "").lower()
        if scraper.extract_path:
            try:
                parsed = json.loads(text)
                extracted = get_path(parsed, scraper.extract_path)
            except Exception:
                extracted = None
        elif "json" in ct and text.lstrip().startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        row.setdefault(k, v)
                    extracted = parsed
            except Exception:
                extracted = text
        else:
            extracted = text

        if isinstance(extracted, dict):
            for k, v in extracted.items():
                row.setdefault(k, v)
        elif extracted is not None:
            row[content_field] = extracted
        elif content_field not in row:
            row[content_field] = None

        return row, cost, status, err

    def run(self, scraper, inputs: list, timeout_s: float, repeat: int,
            input_index: int | None = None, *, breaker=None, budget=None) -> RunResult:
        res = RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index)
        t0 = time.monotonic()
        res.started_at = _utc()
        target_inputs = [inputs[input_index]] if input_index is not None else list(inputs)
        concurrency = max(1, min(int(getattr(scraper, "concurrency", 4) or 4), len(target_inputs) or 1))
        limiter = _RateLimiter(getattr(scraper, "rate_limit_rps", None))
        per_req_timeout = min(max(timeout_s, 5.0), 90.0)

        rows_by_pos: dict[int, dict] = {}
        total_cost = 0.0
        cost_lock = threading.Lock()
        stop_early = threading.Event()
        budget_hit = threading.Event()
        est = self._estimate_cost(scraper)

        def worker(pos: int, inp_val: str) -> None:
            nonlocal total_cost
            if self._stop.is_set() or stop_early.is_set() or budget_hit.is_set():
                return
            if budget is not None and not budget.reserve(est):
                budget_hit.set()
                return
            try:
                row, cost, status, err = self._one_request(scraper, inp_val, per_req_timeout, limiter)
            except BaseException:
                if budget is not None:
                    budget.settle(est, 0.0)
                raise
            if budget is not None:
                budget.settle(est, cost)
            with cost_lock:
                total_cost += cost
                rows_by_pos[pos] = row
            if breaker is not None:
                if breaker.record(status=status, error=err, url=inp_val, rows=[row]):
                    stop_early.set()

        if concurrency == 1:
            for pos, inp in enumerate(target_inputs):
                if self._stop.is_set() or stop_early.is_set() or budget_hit.is_set():
                    break
                worker(pos, inp.value)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as ex:
                futs = [ex.submit(worker, pos, inp.value) for pos, inp in enumerate(target_inputs)]
                for f in as_completed(futs):
                    try:
                        f.result()
                    except Exception:
                        pass

        res.rows = [rows_by_pos[i] for i in sorted(rows_by_pos)]
        res.finished_at = _utc()
        res.duration_s = round(time.monotonic() - t0, 3)

        cm = getattr(scraper, "http_cost", None) or {}
        if any(cm.get(k) is not None for k in ("per_request", "per_200", "per_credit", "cost_header")):
            res.cost = {"basis": "http_meter", "usd": round(total_cost, 6)}
        elif scraper.declared_per_1k is not None:
            res.cost = {"basis": "declared", "declared_per_1k": scraper.declared_per_1k}
        else:
            res.cost = {"basis": None}

        if self._stop.is_set():
            res.status, res.error = "aborted", "interrupted"
        elif stop_early.is_set() and breaker is not None and breaker.tripped:
            res.status, res.error = "rate_limited", breaker.summary()["message"]
        elif budget_hit.is_set():
            res.status, res.error = "budget_stopped", "money cap used up before the last request"
        else:
            res.status = "ok"
        return res
