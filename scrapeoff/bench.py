"""Run every scraper on the same inputs, repeats interleaved, under one money cap; link rows to inputs."""
from __future__ import annotations

import random
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from .breaker import ScraperBreaker
from .config import Config, substitute
from .link import Linker, flatten_items
from .runners.apify import APIFY_COST_BASES, ApifyRunner, RunResult


@dataclass
class BenchResult:
    runs: list[RunResult] = field(default_factory=list)
    linked: dict[int, list] = field(default_factory=dict)     # index in runs -> list[Linked]
    link_stats: dict[int, dict] = field(default_factory=dict)  # index in runs -> link_stats (populated when streaming)
    rate_limited: dict[str, dict] = field(default_factory=dict)  # scraper -> breaker summary when tripped
    interrupted: bool = False
    budget_usd: float = 0.0
    spent_usd: float = 0.0


class _HttpBudget:
    """Thread-safe money cap shared by all HTTP runs: a request is sent only if spent + in flight + its cost fits."""

    def __init__(self, cap: float, spent_now: Callable[[], float]):
        self.cap = cap
        self.spent_now = spent_now  # money already counted by finished runs
        self.pending = 0.0          # reserved for in-flight requests
        self.settled = 0.0          # actual cost of finished HTTP requests not yet counted in spent_now
        self._lock = threading.Lock()

    def reserve(self, est: float) -> bool:
        with self._lock:
            if self.spent_now() + self.settled + self.pending + est > self.cap + 1e-9:
                return False
            self.pending += est
            return True

    def settle(self, est: float, actual: float) -> None:
        with self._lock:
            self.pending = max(0.0, self.pending - est)
            self.settled += actual


def plan_runs(cfg: Config) -> list[tuple[int, object, int | None]]:
    """(repeat, scraper, input_index) in run order: scrapers interleaved inside each repeat."""
    out = []
    n_inputs = len(cfg.inputs)
    for rep in range(cfg.bench.repeats):
        if cfg.bench.shuffle and n_inputs > 1:
            base_seed = cfg.bench.seed if cfg.bench.seed is not None else 0
            rng = random.Random(base_seed + rep * 1000003)
            order = list(range(n_inputs))
            rng.shuffle(order)
        else:
            order = list(range(n_inputs))
        for s in cfg.scrapers:
            if s.per_input:
                out.extend((rep, s, i) for i in order)
            else:
                out.append((rep, s, None))
    return out


def run_bench(cfg: Config, max_cost_usd: float, apify: ApifyRunner | None = None, command_runner=None,
              http_runner=None, log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep,
              row_writer=None, journal=None, resumed: dict | None = None) -> BenchResult:
    res = BenchResult(budget_usd=max_cost_usd)
    linker = Linker(cfg.inputs)
    plan = plan_runs(cfg)
    resumed_map = resumed or {}
    # all money of finished runs (Apify and HTTP) is in res.spent_usd; finished requests of a running HTTP run sit in
    # `settled` until that run is kept (found 10 Dec 2026: subtracting HTTP money here gave every repeat a fresh cap)
    http_budget = _HttpBudget(max_cost_usd, lambda: res.spent_usd)
    breakers = {
        s.name: ScraperBreaker(
            s.name,
            window=cfg.bench.breaker_window,
            min_pages=cfg.bench.breaker_min_pages,
            max_fail_rate=cfg.bench.breaker_fail_rate,
            max_consecutive_429=cfg.bench.breaker_consecutive_429,
        )
        for s in cfg.scrapers
    }

    def one(n: int) -> tuple[RunResult, bool]:
        rep, s, idx = plan[n]
        pk = (rep, s.name, idx)
        if pk in resumed_map:
            rr, rrows = resumed_map[pk]
            rr.rows = list(rrows)
            return rr, True
        br = breakers[s.name]
        if br.tripped:
            info = br.summary()
            return RunResult(
                scraper=s.name, repeat=rep, input_index=idx, status="rate_limited",
                error=info["message"], cost={"basis": None},
            ), False
        left = max(0.0, max_cost_usd - res.spent_usd)
        # share the money by how many inputs each remaining run covers, not per run: a run for 25 inputs needs
        # 25 times the room of a run for one (found 9 Dec 2026: a 25-app run got a 1-app cap and stopped at 2)
        weight = lambda p: 1 if p[2] is not None else len(cfg.inputs)
        runs_left = sum(weight(p) for p in plan[n:] if p[1].kind == "apify") or 1
        inp = cfg.inputs[idx] if idx is not None else None
        label = f"{s.name} repeat {rep + 1}" + (f" input {idx + 1}" if idx is not None else "")
        if s.kind == "apify":
            if apify is None:
                raise RuntimeError("an Apify scraper needs APIFY_TOKEN")
            cap = left * weight(plan[n]) / runs_left
            if cap < 0.001:
                r = RunResult(scraper=s.name, repeat=rep, input_index=idx, status="budget_stopped",
                              error="money cap used up before this run", cap_usd=cap)
            else:
                log(f"run {label} (cap {cap:.3f} $)")
                r = apify.run(s, substitute(s.input, cfg.inputs, inp), cfg.bench.timeout_s, cap, rep, idx)
        elif s.kind == "http":
            if http_runner is None:
                from .runners.http import HttpRunner
                http_runner_local = HttpRunner()
            else:
                http_runner_local = http_runner
            log(f"run {label}")
            r = http_runner_local.run(s, cfg.inputs, cfg.bench.timeout_s, rep, idx, breaker=br, budget=http_budget)
        else:
            if command_runner is None:
                r = RunResult(scraper=s.name, repeat=rep, input_index=idx, error="command scrapers: not built yet")
            else:
                log(f"run {label}")
                if getattr(s, "protocol", None) == "jsonl-stream" and hasattr(command_runner, "run_stream"):
                    r = command_runner.run_stream(s, cfg.inputs, cfg.bench.timeout_s, rep, breaker=br)
                else:
                    r = command_runner.run(s, substitute(s.command, cfg.inputs, inp), cfg.bench.timeout_s, rep, idx,
                                           inputs=cfg.inputs)
        return r, False

    def keep(n: int, r: RunResult, from_resume: bool = False) -> None:
        rep, s, idx = plan[n]
        br = breakers[s.name]
        if r.status != "rate_limited" and s.per_input:
            inp_val = cfg.inputs[idx].value if idx is not None else None
            was_tripped = br.tripped
            tripped_now = br.record(error=r.error, url=inp_val, rows=r.rows)
            if tripped_now and not was_tripped:
                info = br.summary()
                res.rate_limited[s.name] = info
                log(f"  ! breaker tripped for {s.name}: {info['message']}")
        elif br.tripped and s.name not in res.rate_limited:
            res.rate_limited[s.name] = br.summary()
        add = float(r.cost.get("usd") or 0) if r.cost.get("basis") in (APIFY_COST_BASES | {"http_meter"}) else 0.0
        res.spent_usd += add
        if s.kind == "http" and not from_resume:
            with http_budget._lock:
                http_budget.settled = max(0.0, http_budget.settled - add)
        raw_rows = r.rows
        rows = raw_rows if s.kind != "apify" else flatten_items(raw_rows, s.rows)
        if s.kind == "apify":
            r._raw_item_count = len(raw_rows)
            if s.rows:
                r.rows = rows
        r._row_count = len(rows)
        if journal is not None and not from_resume:
            journal.append(r, rows)
        res.runs.append(r)
        run_idx = len(res.runs) - 1
        row_cnt = len(rows)
        if row_writer is not None:
            res.link_stats[run_idx] = row_writer.write_run(
                run_idx, r.scraper, r.repeat, linker.iter_link(rows, s.input_field, idx, s.link)
            )
            r.rows = []
            del rows, raw_rows
        else:
            res.linked[run_idx] = linker.link(rows, s.input_field, idx, s.link)
        if not from_resume:
            log(f"  -> {r.status}, {row_cnt} rows, {r.cost.get('usd', '-')} $ (first read)"
                + (f", error: {r.error[:160]}" if r.error else ""))

    def run_parallel_batch(indices: list[int], done: dict[int, tuple[RunResult, bool]]) -> None:
        from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
        ex = ThreadPoolExecutor(cfg.bench.parallel)
        fut_to_k = {ex.submit(one, k): k for k in indices}
        pending = set(fut_to_k)
        try:
            while pending:
                finished, pending = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
                for f in finished:
                    done[fut_to_k[f]] = f.result()
        except KeyboardInterrupt:
            for f in pending:
                f.cancel()
            if hasattr(command_runner, "cancel"):
                command_runner.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        ex.shutdown(wait=True)

    # Apify runs share the money cap run by run, so Apify runs execute sequentially while command runs still use `parallel`.
    use_parallel = cfg.bench.parallel > 1
    try:
        n = 0
        while n < len(plan):
            rep = plan[n][0]
            if n and rep != plan[n - 1][0] and cfg.bench.repeat_delay_s:
                log(f"pause {cfg.bench.repeat_delay_s:.0f} s before repeat {rep + 1}")
                sleep(cfg.bench.repeat_delay_s)
            end = n
            while end < len(plan) and plan[end][0] == rep:
                end += 1
            cmd_indices = [k for k in range(n, end) if plan[k][1].kind != "apify"]
            api_indices = [k for k in range(n, end) if plan[k][1].kind == "apify"]
            if use_parallel and len(cmd_indices) > 1:
                done: dict[int, tuple[RunResult, bool]] = {}
                try:
                    run_parallel_batch(cmd_indices, done)
                    for k in api_indices:
                        done[k] = one(k)
                except KeyboardInterrupt:
                    for k in sorted(done):
                        rr, fr = done[k]
                        keep(k, rr, fr)
                    raise
                for k in range(n, end):
                    rr, fr = done[k]
                    keep(k, rr, fr)
            else:
                for k in range(n, end):
                    rr, fr = one(k)
                    keep(k, rr, fr)
            n = end
    except KeyboardInterrupt:
        res.interrupted = True
        if apify and apify.current_run:
            log("Ctrl-C: stopping the running Apify run")
            apify.abort(apify.current_run)
    if apify:
        log(f"waiting for Apify's final cost figures (>= {apify.settle_s:.0f} s after the last run)")
        try:
            apify.settle_costs(res.runs)
        except KeyboardInterrupt:
            res.interrupted = True
        res.spent_usd = sum(float(r.cost.get("usd") or 0) for r in res.runs
                            if r.cost.get("basis") in (APIFY_COST_BASES | {"http_meter"}))
    return res


def link_stats(linked: list) -> dict:
    c = Counter(l.method for l in linked)
    inputs_hit = len({l.input_index for l in linked if l.input_index is not None})
    return {"rows": len(linked), "linked": sum(1 for l in linked if l.input_index is not None),
            "inputs_with_rows": inputs_hit, "by_method": dict(sorted(c.items()))}
