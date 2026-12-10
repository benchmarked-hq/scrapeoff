"""Run an Apify actor, read its dataset, and read what the run was really billed.

Cost rules (see docs/cost.md):
- platform usage (`usageTotalUsd`) is paid by whoever `platformUsageBillingModel` names: USER = the runner pays it.
- pay-per-event actors bill `accountedChargedEventCounts` x event price (0 when the owner runs their own actor).
- pay-per-result actors bill dataset items x price per item.
- the run's first figures are provisional: we re-read the run >= COST_SETTLE_S after it finished.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

API = "https://api.apify.com/v2"
COST_SETTLE_S = 60
TERMINAL = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
PAGE = 1000


class ApifyError(RuntimeError):
    pass


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Client:
    def __init__(self, token: str | None = None, base: str = API, sleep: Callable[[float], None] = time.sleep,
                 required: bool = True):
        self.token = token if token is not None else os.environ.get("APIFY_TOKEN", "")
        if not self.token and required:
            raise ApifyError("APIFY_TOKEN is not set (export it in the shell; scrapeoff never reads keys from files)")
        self.base = base.rstrip("/")
        self.sleep = sleep

    def _scrub(self, text: str) -> str:
        return text.replace(self.token, "***") if self.token else text

    def call(self, method: str, path: str, params: dict | None = None, body: Any = None, timeout: float = 90) -> Any:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = None if body is None else json.dumps(body).encode()
        last = ""
        for attempt in range(5):
            headers = {"Content-Type": "application/json", "User-Agent": "scrapeoff"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                msg = self._scrub(e.read(2000).decode("utf-8", "replace"))
                if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                    last = f"HTTP {e.code}"
                    self.sleep(2 ** attempt)
                    continue
                raise ApifyError(f"Apify {method} {path}: HTTP {e.code}: {msg[:300]}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = self._scrub(str(e))
                if attempt < 4:
                    self.sleep(2 ** attempt)
                    continue
        raise ApifyError(f"Apify {method} {path}: no answer ({last})")


@dataclass
class RunResult:
    scraper: str
    repeat: int
    input_index: int | None          # set for one-run-per-input scrapers
    status: str = "failed"           # ok | failed | timeout | budget_stopped | aborted
    error: str | None = None
    run_id: str | None = None
    dataset_id: str | None = None
    actor_id: str | None = None
    build: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    cap_usd: float | None = None
    rows: list = field(default_factory=list)
    rows_truncated: bool = False
    cost: dict = field(default_factory=dict)

    def to_json(self, with_rows: bool = False) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "rows" and not k.startswith("_")}
        rc = getattr(self, "_row_count", None)
        d["row_count"] = rc if rc is not None else len(self.rows)
        if with_rows:
            d["rows"] = self.rows
        return d


def _event_price(ev: dict) -> tuple[float | None, str]:
    if isinstance(ev.get("eventPriceUsd"), (int, float)):
        return float(ev["eventPriceUsd"]), "flat"
    tiers = ev.get("eventTieredPricingUsd")
    if isinstance(tiers, dict) and tiers:
        # The runner's tier is not visible in the run; FREE is the highest price, so it never under-reports.
        t = tiers.get("FREE") or next(iter(tiers.values()))
        p = t.get("tieredEventPriceUsd") if isinstance(t, dict) else t
        if isinstance(p, (int, float)):
            return float(p), "tiered:FREE"
    return None, "unknown"


APIFY_COST_BASES = frozenset(("billed", "owner_wholesale", "rental_plus_usage"))


def compute_cost(run: dict, item_count: int | None) -> dict:
    """Billed cost of one finished run, with every raw figure kept so the formula can be redone later."""
    usage = run.get("usageTotalUsd")
    payer = run.get("platformUsageBillingModel")        # USER | DEVELOPER | None
    pricing = run.get("pricingInfo") or {}
    model = pricing.get("pricingModel") or "PAY_PER_USAGE"
    charged = run.get("chargedEventCounts") or {}
    accounted = run.get("accountedChargedEventCounts")
    out: dict[str, Any] = {
        "basis": "billed", "pricing_model": model, "platform_usage_billing_model": payer,
        "raw": {"usageTotalUsd": usage, "chargedEventCounts": charged, "accountedChargedEventCounts": accounted,
                "pricingInfo": pricing, "itemCount": item_count},
        "notes": [],
    }
    platform = float(usage or 0) if payer in (None, "USER") else 0.0
    sources = ["usageTotalUsd"] if payer in (None, "USER") else []
    actor = 0.0
    if model == "PAY_PER_EVENT":
        events = (pricing.get("pricingPerEvent") or {}).get("actorChargeEvents") or {}
        counts = accounted if isinstance(accounted, dict) else charged
        if not isinstance(accounted, dict):
            out["notes"].append("accountedChargedEventCounts missing; used chargedEventCounts")
        for name, n in counts.items():
            price, how = _event_price(events.get(name, {}))
            if price is None:
                out["notes"].append(f"event {name}: price unknown")
                continue
            if how != "flat":
                out["notes"].append(f"event {name}: {how}")
            actor += price * float(n or 0)
        sources.append(("accountedChargedEventCounts" if isinstance(accounted, dict) else "chargedEventCounts")
                       + "*pricingPerEvent")
        # Owner-run PPE actor: chargedEventCounts > 0 while accountedChargedEventCounts == 0.
        # Label distinctly as owner_wholesale (not plain buyer "billed") and record buyer estimate.
        if (
            isinstance(accounted, dict)
            and sum(float(v or 0) for v in charged.values()) > 0
            and sum(float(v or 0) for v in accounted.values()) == 0
        ):
            buyer_actor = 0.0
            for name, n in charged.items():
                price, _ = _event_price(events.get(name, {}))
                if price is not None:
                    buyer_actor += price * float(n or 0)
            out["basis"] = "owner_wholesale"
            out["buyer_estimate_usd"] = round(buyer_actor, 6)
            out["notes"].append("owner run (accountedChargedEventCounts=0): wholesale usage only, not buyer price")
    elif model == "PRICE_PER_DATASET_ITEM":
        unit = pricing.get("pricePerUnitUsd")
        if isinstance(unit, (int, float)) and item_count is not None:
            actor = float(unit) * item_count
            sources.append("itemCount*pricePerUnitUsd")
        else:
            out["notes"].append("price per item or item count unknown")
    elif model == "FLAT_PRICE_PER_MONTH":
        out["basis"] = "rental_plus_usage"
        rental = pricing.get("pricePerUnitUsd")
        if isinstance(rental, (int, float)):
            out["monthly_rental_usd"] = round(float(rental), 2)
            out["notes"].append(f"monthly rental (${float(rental):.2f}/mo) not included: only usage of this run")
        else:
            out["notes"].append("monthly rental not included: only usage of this run")
    out["platform_usd"] = round(platform, 6)
    out["actor_usd"] = round(actor, 6)
    out["usd"] = round(platform + actor, 6)
    out["source"] = "+".join(sources) or "none"
    return out


class ApifyRunner:
    def __init__(self, client: Client, clock: Callable[[], datetime] = _now, max_rows: int = 200_000,
                 poll_s: int = 30, settle_s: float = COST_SETTLE_S):
        self.c = client
        self.clock = clock
        self.max_rows = max_rows
        self.poll_s = poll_s
        self.settle_s = settle_s
        self._actors: dict[str, dict] = {}
        self.current_run: str | None = None

    def actor(self, ref: str) -> dict:
        if ref not in self._actors:
            a = self.c.call("GET", "/acts/" + urllib.parse.quote(ref.replace("/", "~"), safe="~"))["data"]
            self._actors[ref] = a
        return self._actors[ref]

    def _price_cap_items(self, a: dict, cap: float) -> int | None:
        infos = a.get("pricingInfos") or []
        cur = infos[-1] if infos else {}
        unit = cur.get("pricePerUnitUsd")
        if cur.get("pricingModel") == "PRICE_PER_DATASET_ITEM" and isinstance(unit, (int, float)) and unit > 0:
            return max(1, int(cap / unit))
        return None

    def abort(self, run_id: str) -> None:
        try:
            self.c.call("POST", f"/actor-runs/{run_id}/abort")
        except ApifyError:
            pass

    def run(self, scraper, actor_input: dict, timeout_s: float, cap_usd: float, repeat: int,
            input_index: int | None = None) -> RunResult:
        res = RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index, cap_usd=round(cap_usd, 6))
        t0 = time.monotonic()
        try:
            a = self.actor(scraper.actor)
            res.actor_id = a["id"]
            params = {"timeout": int(timeout_s), "maxTotalChargeUsd": f"{cap_usd:.4f}",
                      "memory": scraper.memory_mb, "build": scraper.build,
                      "maxItems": self._price_cap_items(a, cap_usd)}
            run = self.c.call("POST", f"/acts/{a['id']}/runs", params=params, body=actor_input)["data"]
            res.run_id = run["id"]
            self.current_run = run["id"]
            deadline = t0 + timeout_s + 180
            aborted_for_budget = False
            while run["status"] not in TERMINAL:
                if time.monotonic() > deadline:
                    self.abort(run["id"])
                    res.error = "no end from Apify after timeout + 180 s; aborted"
                # Usage-priced actors have no platform cap: stop them ourselves when the bill passes the cap.
                if not aborted_for_budget and compute_cost(run, None)["usd"] > cap_usd:
                    self.abort(run["id"])
                    aborted_for_budget = True
                run = self.c.call("GET", f"/actor-runs/{run['id']}", params={"waitForFinish": self.poll_s},
                                  timeout=self.poll_s + 60)["data"]
            self.current_run = None
            res.dataset_id = run.get("defaultDatasetId")
            res.build = run.get("buildNumber")
            res.started_at, res.finished_at = run.get("startedAt"), run.get("finishedAt")
            st = run["status"]
            res.status = {"SUCCEEDED": "ok", "FAILED": "failed", "TIMED-OUT": "timeout", "ABORTED": "aborted"}[st]
            if st != "SUCCEEDED" and not res.error:
                res.error = (run.get("statusMessage") or st)[:500]
            if res.dataset_id:
                res.rows, res.rows_truncated = self._items(res.dataset_id)
            res.cost = compute_cost(run, len(res.rows) if not res.rows_truncated else None)
            res.cost["provisional"] = True
            res.cost["aborted_for_budget"] = aborted_for_budget
            self._mark_budget(res)
        except ApifyError as e:
            res.status, res.error = "failed", str(e)
        finally:
            self.current_run = None
            res.duration_s = round(time.monotonic() - t0, 3)
        return res

    def _items(self, dataset_id: str) -> tuple[list, bool]:
        rows: list = []
        offset = 0
        while len(rows) < self.max_rows:
            page = self.c.call("GET", f"/datasets/{dataset_id}/items",
                               params={"clean": "true", "format": "json", "offset": offset, "limit": PAGE})
            if not page:
                return rows, False
            rows.extend(page)
            offset += len(page)
            if len(page) < PAGE:
                return rows, False
        return rows[: self.max_rows], True

    @staticmethod
    def _mark_budget(res: RunResult) -> None:
        """A pay-per-event actor stops itself (and SUCCEEDS) when the next event would pass the cap: so the run was
        cut by the cap when the room left is smaller than the dearest event it charged (found 9 Dec 2026: 0.0024 $
        spent of a 0.0028 $ cap, next app 0.0007 $; the run looked complete)."""
        c = res.cost
        if c.get("aborted_for_budget"):
            res.status = "budget_stopped"
            return
        if not res.cap_usd or not c.get("actor_usd"):
            return
        raw = c.get("raw") or {}
        events = ((raw.get("pricingInfo") or {}).get("pricingPerEvent") or {}).get("actorChargeEvents") or {}
        charged = raw.get("chargedEventCounts") or {}
        prices = [_event_price(events[k])[0] for k, n in charged.items() if n and k in events]
        step = max([x for x in prices if x] or [0.0])
        if c["usd"] >= res.cap_usd * 0.98 or (step and res.cap_usd - c["usd"] < step):
            res.status = "budget_stopped"

    def settle_costs(self, results: list[RunResult]) -> None:
        """Re-read every run once, at least settle_s after the last one finished: first cost figures are provisional."""
        todo = [r for r in results if r.run_id and r.cost.get("provisional")]
        if not todo:
            return
        last = max((_iso(r.finished_at) or self.clock()) for r in todo)
        wait = self.settle_s - (self.clock() - last).total_seconds()
        if wait > 0:
            self.c.sleep(wait)
        for r in todo:
            try:
                run = self.c.call("GET", f"/actor-runs/{r.run_id}")["data"]
            except ApifyError as e:
                r.cost.setdefault("notes", []).append(f"cost re-read failed: {e}")
                continue
            first, stopped = r.cost.get("usd"), r.cost.get("aborted_for_budget", False)
            item_count = getattr(r, "_raw_item_count", len(r.rows))
            r.cost = compute_cost(run, item_count if not r.rows_truncated else None)
            r.cost["provisional"] = False
            r.cost["first_read_usd"] = first
            r.cost["aborted_for_budget"] = stopped
            r.cost["read_at"] = self.clock().isoformat()
            r.cost["finished_at"] = run.get("finishedAt")
            self._mark_budget(r)
