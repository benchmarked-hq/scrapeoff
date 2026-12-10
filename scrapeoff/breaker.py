"""Per-scraper rate-limit breaker (using falseok.run.RunStats + consecutive 429 guard) and append-only resume journal."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from pathlib import Path

from .runners.apify import RunResult

_THROTTLE_RE = re.compile(r"\b429\b|rate[\s_-]*limit|too many requests|quota[\s_-]*exceeded", re.I)
_OVERLOAD_RE = re.compile(r"\b503\b|service unavailable", re.I)
_BLOCK_VERDICTS = frozenset(("challenge", "captcha", "rate_limited", "soft_block", "login_wall", "consent_wall"))


class _VerdictStub:
    """Minimal object accepted by falseok.run.RunStats.add()."""

    __slots__ = ("verdict", "ok")

    def __init__(self, is_ok: bool):
        self.verdict = "ok" if is_ok else "rate_limited"
        self.ok = is_ok


class ScraperBreaker:
    """Rolling per-scraper rate-limit / block circuit breaker.

    Trips when either:
    - `>= max_consecutive_429` consecutive HTTP 429 / rate-limit responses occur, OR
    - `> max_fail_rate` (default 40%) of the last `window` (default 50) inputs are 429/503/blocks
      once at least `min_pages` (default 20) inputs have been seen (tracked globally + per-host via falseok RunStats).
    """

    def __init__(
        self,
        scraper_name: str,
        *,
        window: int = 50,
        min_pages: int = 20,
        max_fail_rate: float = 0.40,
        max_consecutive_429: int = 10,
    ):
        self.scraper = scraper_name
        self.window = max(1, int(window))
        self.min_pages = max(1, int(min_pages))
        self.max_fail_rate = float(max_fail_rate)
        self.max_consecutive_429 = max(1, int(max_consecutive_429))
        self._started = time.monotonic()
        self._lock = threading.Lock()
        self._recent: deque[int] = deque(maxlen=self.window)
        self._recent_bad = 0
        self._consec_429 = 0
        self.count = 0
        self.tripped = False
        self.tripped_at_input: int | None = None
        self.tripped_after_s: float | None = None
        self.sustained_rps: float | None = None
        self.reason: str | None = None
        try:
            from falseok.run import RunStats
            self._run_stats = RunStats(window=self.window, min_pages=self.min_pages)
        except Exception:
            self._run_stats = None

    @staticmethod
    def _classify(status=None, error=None, verdict=None, rows=None) -> tuple[bool, bool]:
        """Return (is_429, is_bad_for_breaker)."""
        is_429 = False
        is_503 = False
        is_block = False
        if status is not None:
            try:
                st = int(status)
                if st == 429:
                    is_429 = True
                elif st == 503:
                    is_503 = True
            except (TypeError, ValueError):
                pass
        if isinstance(error, str) and error:
            if _THROTTLE_RE.search(error):
                is_429 = True
            elif _OVERLOAD_RE.search(error):
                is_503 = True
        if verdict in _BLOCK_VERDICTS:
            is_block = True
            if verdict == "rate_limited":
                is_429 = True
        if rows and isinstance(rows, list):
            for r in rows:
                if not isinstance(r, dict):
                    continue
                rst = r.get("status") if "status" in r else r.get("status_code")
                if rst is not None:
                    try:
                        sti = int(rst)
                        if sti == 429:
                            is_429 = True
                        elif sti == 503:
                            is_503 = True
                    except (TypeError, ValueError):
                        pass
                rerr = r.get("error") or r.get("errorMessage") or r.get("error_message")
                if isinstance(rerr, str) and rerr:
                    if _THROTTLE_RE.search(rerr):
                        is_429 = True
                    elif _OVERLOAD_RE.search(rerr):
                        is_503 = True
                rv = r.get("verdict") or (r.get("_falseok") or {}).get("verdict") if isinstance(r.get("_falseok"), dict) else r.get("verdict")
                if rv in _BLOCK_VERDICTS:
                    is_block = True
                    if rv == "rate_limited":
                        is_429 = True
        return is_429, (is_429 or is_503 or is_block)

    def record(self, *, status=None, error=None, verdict=None, url: str | None = None, rows=None) -> bool:
        """Record one input outcome. Returns True if the breaker is now tripped."""
        is_429, is_bad = self._classify(status=status, error=error, verdict=verdict, rows=rows)
        with self._lock:
            if self.tripped:
                return True
            self.count += 1
            if is_429:
                self._consec_429 += 1
            else:
                self._consec_429 = 0
            bad_int = 1 if is_bad else 0
            if len(self._recent) == self.window:
                self._recent_bad -= self._recent[0]
            self._recent.append(bad_int)
            self._recent_bad += bad_int
            if self._run_stats is not None:
                try:
                    self._run_stats.add(_VerdictStub(not is_bad), url=url)
                except Exception:
                    pass
            trip_reason = None
            if self._consec_429 >= self.max_consecutive_429:
                trip_reason = f"{self._consec_429} consecutive 429s"
            elif len(self._recent) >= self.min_pages:
                rate = self._recent_bad / len(self._recent)
                if rate > self.max_fail_rate:
                    trip_reason = f"{rate * 100:.1f}% 429/503/blocks over last {len(self._recent)} inputs (>{self.max_fail_rate * 100:.0f}%)"
            if trip_reason is None and self._run_stats is not None:
                tripped_hosts = self._run_stats.tripped(self.max_fail_rate)
                if tripped_hosts:
                    host, hrate, hcnt = tripped_hosts[0]
                    trip_reason = f"host {host}: {hrate * 100:.1f}% failures over {hcnt} pages"
            if trip_reason is not None:
                elapsed = max(0.001, time.monotonic() - self._started)
                self.tripped = True
                self.tripped_at_input = self.count
                self.tripped_after_s = round(elapsed, 3)
                self.sustained_rps = round(self.count / elapsed, 3)
                self.reason = trip_reason
                return True
            return False

    def summary(self) -> dict:
        with self._lock:
            n = self.tripped_at_input or self.count
            s = self.tripped_after_s if self.tripped_after_s is not None else round(max(0.001, time.monotonic() - self._started), 3)
            rps = self.sustained_rps if self.sustained_rps is not None else round(n / max(s, 0.001), 3)
            msg = f"rate-limited at input {n} after {s:.1f} s, {rps:.2f} req/s sustained ({self.reason or 'breaker tripped'})"
            return {
                "at_input": n,
                "after_s": s,
                "sustained_rps": rps,
                "reason": self.reason,
                "message": msg,
            }


class RunJournal:
    """Append-only crash-safe journal for `scrapeoff run --resume`."""

    def __init__(self, path: Path, config_fingerprint: str, inputs_fingerprint: str):
        self.path = Path(path)
        self.config_fingerprint = config_fingerprint
        self.inputs_fingerprint = inputs_fingerprint
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists() or self.path.stat().st_size == 0:
            header = {
                "type": "header",
                "config_fingerprint": config_fingerprint,
                "inputs_fingerprint": inputs_fingerprint,
            }
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(header, ensure_ascii=False) + "\n")
                fh.flush()

    def append(self, r: RunResult, raw_rows: list[dict]) -> None:
        entry = {
            "type": "run",
            "plan_key": [r.repeat, r.scraper, r.input_index],
            "run": r.to_json(),
            "rows": raw_rows,
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    @classmethod
    def load(
        cls,
        path: Path,
        config_fingerprint: str,
        inputs_fingerprint: str,
    ) -> dict[tuple[int, str, int | None], tuple[RunResult, list[dict]]]:
        """Load completed runs from an existing journal. Ignores any truncated trailing line."""
        p = Path(path)
        if not p.exists():
            return {}
        completed: dict[tuple[int, str, int | None], tuple[RunResult, list[dict]]] = {}
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue  # truncated line from mid-write kill
                if not isinstance(obj, dict):
                    continue
                t = obj.get("type")
                if t == "header":
                    if (
                        obj.get("config_fingerprint") != config_fingerprint
                        or obj.get("inputs_fingerprint") != inputs_fingerprint
                    ):
                        raise ValueError("journal does not match current config or inputs; cannot --resume")
                elif t == "run":
                    pk = obj.get("plan_key")
                    rd = obj.get("run")
                    rows = obj.get("rows")
                    if not (isinstance(pk, list) and len(pk) == 3 and isinstance(rd, dict) and isinstance(rows, list)):
                        continue
                    key = (int(pk[0]), str(pk[1]), None if pk[2] is None else int(pk[2]))
                    rr = RunResult(
                        scraper=str(rd.get("scraper", key[1])),
                        repeat=int(rd.get("repeat", key[0])),
                        input_index=rd.get("input_index"),
                        run_id=rd.get("run_id"),
                        dataset_id=rd.get("dataset_id"),
                        status=str(rd.get("status", "ok")),
                        error=rd.get("error"),
                        started_at=rd.get("started_at"),
                        finished_at=rd.get("finished_at"),
                        duration_s=rd.get("duration_s"),
                        cost=dict(rd.get("cost") or {}),
                        cap_usd=rd.get("cap_usd"),
                        rows=rows,
                        rows_truncated=bool(rd.get("rows_truncated", False)),
                    )
                    if rd.get("row_count") is not None:
                        rr._row_count = rd["row_count"]
                    completed[key] = (rr, rows)
        return completed
