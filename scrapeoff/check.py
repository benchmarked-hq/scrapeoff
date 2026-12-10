"""scrapeoff check: exit 0 when the report is good enough, 1 when not (for CI)."""
from __future__ import annotations

from pathlib import Path

from .config import FIT_PROFILES
from .grade import ORDER
from .stats import load_per_input_ok, paired_ab_test, two_proportion_pvalue

DEFAULT_MAX_DROP = 5.0


class FormulaMismatchError(ValueError):
    """Raised when check --baseline compares two reports graded with different formulas."""


class ProfileRequiredError(ValueError):
    """Raised when check --min-fit is used without a profile (neither --profile nor [grade] profile)."""


def report_profile(rep: dict) -> str | None:
    """Return the configured fit profile of a report ('strict'|'realtime'|'bulk'), or None."""
    if not isinstance(rep, dict):
        return None
    p = (rep.get("grade") or {}).get("profile") if isinstance(rep.get("grade"), dict) else None
    if p is None and isinstance(rep.get("config"), dict):
        cg = rep["config"].get("grade")
        if isinstance(cg, dict):
            p = cg.get("profile")
    return p if p in FIT_PROFILES else None


def report_formulas(rep: dict) -> set[int]:
    out: set[int] = set()
    for s in (rep.get("scrapers") or {}).values():
        if isinstance(s, dict):
            f = ((s.get("grade") or {}).get("identity") or {}).get("formula")
            if isinstance(f, int) and not isinstance(f, bool):
                out.add(f)
            elif isinstance(f, str) and f.isdigit():
                out.add(int(f))
    return out


def _letter_rank(letter) -> int:
    return ORDER.index(letter) if letter in ORDER else len(ORDER)


def _baseline_drop_is_significant(rep: dict, baseline: dict, scraper_name: str, alpha: float,
                                  report_dir: Path | None, baseline_dir: Path | None) -> tuple[bool, float | None]:
    """Return (is_statistically_significant_drop, p_value). Uses paired McNemar when per-input states exist."""
    now_ok = load_per_input_ok(rep, scraper_name, report_dir)
    base_ok = load_per_input_ok(baseline, scraper_name, baseline_dir)
    if now_ok is not None and base_ok is not None and len(now_ok) == len(base_ok) and len(now_ok) > 0:
        res = paired_ab_test(base_ok, now_ok, alpha=alpha, name_a="baseline", name_b="current")
        # Only a significant regression (baseline > current) fails CI
        is_drop = res["diff"] > 0 and res["p_value"] < alpha
        return is_drop, res["p_value"]
    # Fallback to two-proportion z-test on coverage counts
    b_cov = ((baseline.get("scrapers") or {}).get(scraper_name) or {}).get("coverage") or {}
    s_cov = ((rep.get("scrapers") or {}).get(scraper_name) or {}).get("coverage") or {}
    bn, bd = b_cov.get("numerator"), b_cov.get("denominator")
    sn, sd = s_cov.get("numerator"), s_cov.get("denominator")
    if all(isinstance(x, (int, float)) for x in (bn, bd, sn, sd)) and bd > 0 and sd > 0:
        p_val = two_proportion_pvalue(int(bn), int(bd), int(sn), int(sd))
        is_drop = (bn / bd) > (sn / sd) and p_val < alpha
        return is_drop, p_val
    return True, None


def check(rep: dict, min_grade: str | None = None, baseline: dict | None = None, scrapers: list[str] | None = None,
          max_drop: float = DEFAULT_MAX_DROP, allow_ungraded: bool = False, *,
          min_fit: str | None = None, profile: str | None = None,
          significant: bool = False, max_p95_s: float | None = None, max_cost_per_1k: float | None = None,
          alpha: float = 0.05, report_dir: Path | None = None, baseline_dir: Path | None = None) -> list[str]:
    """Returns the problems (empty = pass). Reads only keys schema 1/2/3 define; unknown keys are ignored."""
    eff_profile: str | None = None
    if profile is not None:
        if profile not in FIT_PROFILES:
            raise ProfileRequiredError(f"unknown fit profile {profile!r}; choose one of {', '.join(FIT_PROFILES)}")
        eff_profile = profile
    if min_fit is not None:
        if eff_profile is None:
            eff_profile = report_profile(rep)
        if eff_profile is None:
            raise ProfileRequiredError(
                "no fit profile selected for --min-fit: pass --profile strict|realtime|bulk "
                "or set [grade] profile in scrapeoff.toml"
            )
    if baseline is not None:
        rf = report_formulas(rep)
        bf = report_formulas(baseline)
        if rf and bf and rf != bf:
            r_s = ", ".join(str(x) for x in sorted(rf))
            b_s = ", ".join(str(x) for x in sorted(bf))
            raise FormulaMismatchError(
                f"cannot compare reports graded with different formulas (report uses formula {r_s}, baseline uses formula {b_s}); "
                f"re-grade with --formula {b_s} or update the baseline"
            )
    problems = []
    all_s = rep.get("scrapers") or {}
    names = scrapers or list(all_s)
    for n in names:
        if n not in all_s:
            problems.append(f"{n}: not in the report")
    if rep.get("complete") is False:
        problems.append("the test did not finish (money cap, Ctrl-C or runs that never started)")
    base_s = (baseline or {}).get("scrapers") or {}
    if baseline is not None and scrapers is None:
        for bn in base_s:
            if bn not in all_s:
                problems.append(f"{bn}: present in baseline, missing from the report")
    for n in names:
        s = all_s.get(n)
        if not isinstance(s, dict):
            continue
        g = s.get("grade") or {}
        letter, score = g.get("letter"), g.get("score")
        if min_grade:
            if letter is None:
                if not allow_ungraded:
                    problems.append(f"{n}: ungraded ({g.get('reason') or 'no reason given'})")
            elif _letter_rank(letter) > _letter_rank(min_grade):
                problems.append(f"{n}: grade {letter}, needs {min_grade} or better (score {score})")
        if min_fit and eff_profile is not None:
            fit_map = g.get("fit")
            fit_g = fit_map.get(eff_profile) if isinstance(fit_map, dict) else None
            fit_letter = fit_g.get("letter") if isinstance(fit_g, dict) else None
            fit_score = fit_g.get("score") if isinstance(fit_g, dict) else None
            if fit_letter is None:
                if not allow_ungraded:
                    problems.append(f"{n}: fit {eff_profile} ungraded ({g.get('reason') or 'no fit grade in report'})")
            elif _letter_rank(fit_letter) > _letter_rank(min_fit):
                problems.append(f"{n}: fit {eff_profile} grade {fit_letter}, needs {min_fit} or better (score {fit_score})")
        if max_p95_s is not None:
            p95 = ((s.get("speed") or {}).get("latency_s") or {}).get("p95")
            if isinstance(p95, (int, float)) and p95 > max_p95_s:
                problems.append(f"{n}: p95 latency {p95:.2f}s exceeds max {max_p95_s:.2f}s")
        if max_cost_per_1k is not None:
            cost = s.get("cost") or {}
            mode = (rep.get("bench") or {}).get("mode")
            ckey = "per_1k_good_rows_usd" if mode == "list" else "per_1k_inputs_usd"
            cval = cost.get(ckey)
            if cval is None:
                cval = cost.get("per_1k_inputs_usd")
            if isinstance(cval, (int, float)) and cval > max_cost_per_1k:
                problems.append(f"{n}: cost ${cval:.4f}/1k exceeds max ${max_cost_per_1k:.4f}/1k")
        b = base_s.get(n)
        if baseline is not None and isinstance(b, dict):
            bg = b.get("grade") or {}
            sig_drop = True
            p_val: float | None = None
            if significant:
                sig_drop, p_val = _baseline_drop_is_significant(rep, baseline, n, alpha, report_dir, baseline_dir)
            if bg.get("letter"):
                if letter is None:
                    if not allow_ungraded:
                        problems.append(f"{n}: grade fell from {bg['letter']} to ungraded ({g.get('reason') or 'no reason given'})")
                elif _letter_rank(letter) > _letter_rank(bg["letter"]):
                    if not significant or sig_drop:
                        p_txt = f" (p={p_val:.4f})" if p_val is not None else ""
                        problems.append(f"{n}: grade fell from {bg['letter']} to {letter}{p_txt}")
            if isinstance(bg.get("score"), (int, float)) and isinstance(score, (int, float)) and bg["score"] - score > max_drop:
                if not significant or sig_drop:
                    p_txt = f", p={p_val:.4f}" if p_val is not None else ""
                    problems.append(f"{n}: score fell {bg['score'] - score:.1f} points ({bg['score']} -> {score}; allowed {max_drop}{p_txt})")
            bc = (b.get("coverage") or {}).get("value")
            sc = (s.get("coverage") or {}).get("value")
            if isinstance(bc, (int, float)) and isinstance(sc, (int, float)) and (bc - sc) * 100 > max_drop:
                if not significant or sig_drop:
                    p_txt = f" (p={p_val:.4f})" if p_val is not None else ""
                    problems.append(f"{n}: coverage fell from {bc:.1%} to {sc:.1%}{p_txt}")
    return problems
