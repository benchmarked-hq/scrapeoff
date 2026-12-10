"""Honest statistics: latency percentiles (p50/p90/p95/p99), Wilson 95% intervals, paired A/B tests, and report diffs."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Iterable, Sequence

WILSON_Z_95 = 1.959963984540054


def percentile(sorted_vals: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile matching scor_fc.py: sorted_vals[min(n-1, int(q * n))]."""
    n = len(sorted_vals)
    if n == 0:
        return None
    idx = min(n - 1, max(0, int(q * n)))
    return float(sorted_vals[idx])


def latency_percentiles(values: Iterable[float | int | None]) -> dict | None:
    """Compute {p50, p90, p95, p99, n} in seconds over finite non-negative latency samples."""
    xs = sorted(float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and v >= 0.0)
    if not xs:
        return None
    return {
        "p50": round(percentile(xs, 0.50), 3),
        "p90": round(percentile(xs, 0.90), 3),
        "p95": round(percentile(xs, 0.95), 3),
        "p99": round(percentile(xs, 0.99), 3),
        "n": len(xs),
    }


def wilson_ci(k: int | float, n: int | float, z: float = WILSON_Z_95) -> dict:
    """Wilson score 95% confidence interval for a binomial proportion k / n."""
    if not n or n <= 0:
        return {"low": None, "high": None, "center": None, "n": 0, "level": 0.95}
    kf = max(0.0, min(float(k), float(n)))
    nf = float(n)
    p = kf / nf
    z2 = z * z
    denom = 1.0 + z2 / nf
    center = (p + z2 / (2.0 * nf)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * nf)) / nf)
    low = max(0.0, center - half)
    high = min(1.0, center + half)
    return {
        "low": round(low, 6),
        "high": round(high, 6),
        "center": round(p, 6),
        "n": int(round(nf)),
        "level": 0.95,
    }


def _binom_pmf_half(k: int, n: int) -> float:
    """P(X = k) for X ~ Binomial(n, 0.5), safe for arbitrarily large n."""
    log_p = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) - n * math.log(2.0)
    return math.exp(log_p)


def exact_mcnemar_pvalue(b: int, c: int) -> float:
    """Exact two-sided McNemar test p-value for discordant counts (b = A only, c = B only)."""
    n = b + c
    if n == 0:
        return 1.0
    lo = min(b, c)
    if n <= 1000:
        tail = sum(_binom_pmf_half(i, n) for i in range(lo + 1))
        return min(1.0, 2.0 * tail)
    # Normal approximation with continuity correction for very large discordant counts
    z = (abs(b - c) - 1.0) / math.sqrt(n)
    if z <= 0:
        return 1.0
    return min(1.0, math.erfc(z / math.sqrt(2.0)))


def two_proportion_pvalue(k1: int, n1: int, k2: int, n2: int) -> float:
    """Two-sided pooled z-test p-value for two independent proportions (fallback when per-input pairing is unavailable)."""
    if n1 <= 0 or n2 <= 0:
        return 1.0
    p1 = k1 / n1
    p2 = k2 / n2
    p_pool = (k1 + k2) / (n1 + n2)
    se = math.sqrt(max(0.0, p_pool * (1.0 - p_pool) * (1.0 / n1 + 1.0 / n2)))
    if se == 0.0:
        return 1.0
    z = abs(p1 - p2) / se
    return min(1.0, math.erfc(z / math.sqrt(2.0)))


def paired_ab_test(a_ok: Sequence[bool], b_ok: Sequence[bool], *, alpha: float = 0.05,
                   name_a: str = "A", name_b: str = "B") -> dict:
    """Paired McNemar test comparing two scrapers (or baseline vs candidate) on the same inputs."""
    n = min(len(a_ok), len(b_ok))
    both_ok = both_fail = a_only = b_only = 0
    for i in range(n):
        av = bool(a_ok[i])
        bv = bool(b_ok[i])
        if av and bv:
            both_ok += 1
        elif av and not bv:
            a_only += 1
        elif not av and bv:
            b_only += 1
        else:
            both_fail += 1
    p_val = exact_mcnemar_pvalue(a_only, b_only)
    rate_a = (both_ok + a_only) / n if n else 0.0
    rate_b = (both_ok + b_only) / n if n else 0.0
    diff = rate_a - rate_b
    sig = bool(n > 0 and p_val < alpha)
    if n == 0:
        verdict = "no paired inputs"
    elif sig:
        winner = name_a if diff > 0 else name_b
        verdict = f"{winner} leads by {abs(diff) * 100:.1f} pp (p={p_val:.4f}, significant at n={n})"
    else:
        verdict = f"this gap is noise at n={n} (diff={diff * 100:+.1f} pp, p={p_val:.4f})"
    return {
        "n_paired": n,
        "a_ok": both_ok + a_only,
        "b_ok": both_ok + b_only,
        "both_ok": both_ok,
        "both_fail": both_fail,
        "a_only": a_only,
        "b_only": b_only,
        "rate_a": round(rate_a, 6),
        "rate_b": round(rate_b, 6),
        "diff": round(diff, 6),
        "p_value": round(p_val, 6),
        "alpha": alpha,
        "significant": sig,
        "verdict": verdict,
    }


def load_per_input_ok(rep: dict, scraper_name: str, report_dir: Path | None = None) -> list[bool] | None:
    """Read per-input resolved flags (list[bool]) from inline Schema-1 inputs or Schema-2 inputs.jsonl.gz."""
    s = (rep.get("scrapers") or {}).get(scraper_name)
    if not isinstance(s, dict):
        return None
    inline = s.get("inputs")
    if isinstance(inline, list) and inline:
        return [bool(isinstance(x, dict) and x.get("state") == "resolved") for x in inline]
    inp_meta = rep.get("inputs")
    if report_dir is not None and isinstance(inp_meta, dict) and isinstance(inp_meta.get("file"), str):
        inp_file = inp_meta["file"]
        if Path(inp_file).name == inp_file:
            p = Path(report_dir) / inp_file
            if p.is_file():
                from .report import _iter_gz_jsonl
                out: list[bool] = []
                for obj in _iter_gz_jsonl(p, hash_file=False):
                    if isinstance(obj, dict):
                        sd = (obj.get("scrapers") or {}).get(scraper_name)
                        out.append(bool(isinstance(sd, dict) and sd.get("state") == "resolved"))
                if out:
                    return out
    return None


def paired_scraper_comparisons(names: list[str], resolved_by_scraper: dict[str, Sequence[bool]],
                               *, alpha: float = 0.05) -> list[dict]:
    """Compute pairwise paired A/B tests between scrapers on the same inputs."""
    out = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            va = resolved_by_scraper.get(a)
            vb = resolved_by_scraper.get(b)
            if va is not None and vb is not None and len(va) == len(vb) and len(va) > 0:
                res = paired_ab_test(va, vb, alpha=alpha, name_a=a, name_b=b)
                res["scrapers"] = [a, b]
                out.append(res)
    return out


def diff_reports(rep_a: dict, rep_b: dict, *, dir_a: Path | None = None, dir_b: Path | None = None) -> dict:
    """Two-report diff: measure/cost/p95 deltas, input flips, and paired p-value per shared scraper."""
    sa = rep_a.get("scrapers") or {}
    sb = rep_b.get("scrapers") or {}
    names = sorted(set(sa) | set(sb))
    per_scraper: dict[str, dict] = {}
    for n in names:
        a = sa.get(n)
        b = sb.get(n)
        if not isinstance(a, dict):
            per_scraper[n] = {"status": "added"}
            continue
        if not isinstance(b, dict):
            per_scraper[n] = {"status": "removed"}
            continue
        ga = (a.get("grade") or {})
        gb = (b.get("grade") or {})
        ca = (a.get("coverage") or {}).get("value")
        cb = (b.get("coverage") or {}).get("value")
        cost_a = (a.get("cost") or {}).get("per_1k_inputs_usd")
        cost_b = (b.get("cost") or {}).get("per_1k_inputs_usd")
        p95_a = ((a.get("speed") or {}).get("latency_s") or {}).get("p95")
        p95_b = ((b.get("speed") or {}).get("latency_s") or {}).get("p95")
        ok_a = load_per_input_ok(rep_a, n, dir_a)
        ok_b = load_per_input_ok(rep_b, n, dir_b)
        paired = None
        if ok_a is not None and ok_b is not None and len(ok_a) == len(ok_b):
            paired = paired_ab_test(ok_b, ok_a, name_a="new", name_b="old")
        entry = {
            "status": "compared",
            "grade": {"old": ga.get("letter"), "new": gb.get("letter")},
            "score_delta": round(gb["score"] - ga["score"], 2) if isinstance(ga.get("score"), (int, float)) and isinstance(gb.get("score"), (int, float)) else None,
            "coverage_delta": round(cb - ca, 6) if isinstance(ca, (int, float)) and isinstance(cb, (int, float)) else None,
            "cost_per_1k_delta": round(cost_b - cost_a, 6) if isinstance(cost_a, (int, float)) and isinstance(cost_b, (int, float)) else None,
            "p95_s_delta": round(p95_b - p95_a, 3) if isinstance(p95_a, (int, float)) and isinstance(p95_b, (int, float)) else None,
            "paired": paired,
        }
        per_scraper[n] = entry
    return {"scrapers": per_scraper}
