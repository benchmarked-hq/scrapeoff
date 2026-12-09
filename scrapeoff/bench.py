"""Run every scraper on the same inputs, repeats interleaved, under one money cap; link rows to inputs."""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from .config import Config, substitute
from .link import Linker, flatten_items
from .runners.apify import ApifyRunner, RunResult


@dataclass
class BenchResult:
    runs: list[RunResult] = field(default_factory=list)
    linked: dict[int, list] = field(default_factory=dict)     # index in runs -> list[Linked]
    interrupted: bool = False
    budget_usd: float = 0.0
    spent_usd: float = 0.0


def plan_runs(cfg: Config) -> list[tuple[int, object, int | None]]:
    """(repeat, scraper, input_index) in run order: scrapers interleaved inside each repeat."""
    out = []
    for rep in range(cfg.bench.repeats):
        for s in cfg.scrapers:
            if s.per_input:
                out.extend((rep, s, i) for i in range(len(cfg.inputs)))
            else:
                out.append((rep, s, None))
    return out


def run_bench(cfg: Config, max_cost_usd: float, apify: ApifyRunner | None = None, command_runner=None,
              log: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep) -> BenchResult:
    res = BenchResult(budget_usd=max_cost_usd)
    linker = Linker(cfg.inputs)
    plan = plan_runs(cfg)

    def one(n: int) -> RunResult:
        rep, s, idx = plan[n]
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
        else:
            if command_runner is None:
                r = RunResult(scraper=s.name, repeat=rep, input_index=idx, error="command scrapers: not built yet")
            else:
                log(f"run {label}")
                r = command_runner.run(s, substitute(s.command, cfg.inputs, inp), cfg.bench.timeout_s, rep, idx,
                                       inputs=cfg.inputs)
        return r

    def keep(n: int, r: RunResult) -> None:
        rep, s, idx = plan[n]
        res.spent_usd += float(r.cost.get("usd") or 0) if r.cost.get("basis") == "billed" else 0.0
        res.runs.append(r)
        res.linked[len(res.runs) - 1] = linker.link(r.rows if s.kind == "command" else flatten_items(r.rows, s.rows), s.input_field, idx)
        log(f"  -> {r.status}, {len(r.rows)} rows, {r.cost.get('usd', '-')} $ (first read)"
            + (f", error: {r.error[:160]}" if r.error else ""))

    # Apify runs share the money cap run by run, so a bench with any Apify scraper always runs one by one
    parallel = cfg.bench.parallel > 1 and all(x.kind != "apify" for x in cfg.scrapers)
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
            # parallel > 1 (command scrapers only): the runs of one repeat start together; results are kept in plan
            # order, so the report is the same as one by one
            if parallel and end - n > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(cfg.bench.parallel) as ex:
                    got = list(ex.map(one, range(n, end)))
                for k, r in zip(range(n, end), got):
                    keep(k, r)
            else:
                for k in range(n, end):
                    keep(k, one(k))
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
        res.spent_usd = sum(float(r.cost.get("usd") or 0) for r in res.runs if r.cost.get("basis") == "billed")
    return res


def link_stats(linked: list) -> dict:
    c = Counter(l.method for l in linked)
    inputs_hit = len({l.input_index for l in linked if l.input_index is not None})
    return {"rows": len(linked), "linked": sum(1 for l in linked if l.input_index is not None),
            "inputs_with_rows": inputs_hit, "by_method": dict(sorted(c.items()))}
