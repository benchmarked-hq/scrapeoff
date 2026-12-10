"""The A-F grade: formula 3 (default, scrapeoff 3.0+) and formula 2 (legacy, selectable via [grade] formula = 2 or --formula 2).
Quality only: the price and speed sit next to it as sub-grades, never inside the main score."""
from __future__ import annotations

import math

from .config import DEFAULT_FORMULA, MIN_GRADED_INPUTS, MIN_GRADED_REPEATS, MIN_VERIFIED_INPUTS

FORMULA = DEFAULT_FORMULA  # 3 in scrapeoff 3.0+; formula 2 stays selectable unchanged byte-for-byte
WEIGHTS = {"good_rows": 0.45, "fields_filled": 0.35, "stability": 0.20}
LETTERS = [(90, "A"), (80, "B"), (70, "C"), (60, "D")]
ORDER = "ABCDF"
SOLO_GONE_MAX = 0.20  # one scraper alone may mark at most this share of inputs gone before its grade is capped at C

# Logarithmic throughput bands (T_A for score 90, T_D for score 60) in good inputs per minute.
SPEED_BANDS: dict[str, tuple[float, float]] = {
    "api": (3000.0, 30.0),
    "http": (300.0, 10.0),
    "browser": (60.0, 2.0),
    "search": (60.0, 2.0),
}


def _pct(x) -> float:
    return 100.0 * float(x or 0)


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def _letter_for(score: float) -> str:
    return next((l for t, l in LETTERS if score >= t), "F")


def _cap_letter(cur: str, limit: str) -> str:
    return limit if ORDER.index(cur) < ORDER.index(limit) else cur


def _grade_formula2(m: dict, stab: dict, *, inputs: int, repeats: int, complete: bool, falseok: dict) -> dict:
    """Legacy formula 2 (scrapeoff 2.x), unchanged byte-for-byte."""
    identity = {"formula": 2, "falseok": falseok.get("version"), "falseok_rules": falseok.get("rules_fingerprint")}
    parts = {"coverage": _pct(m["coverage"]["value"]), "good_rows": _pct(m["good_rows"]["value"]),
             "fields_filled": _pct(m["fields_filled"]["value"]), "stability": _pct(stab["value"])}
    yield_m = m.get("yield")
    yield_val = yield_m.get("value") if isinstance(yield_m, dict) else None
    if isinstance(yield_val, (int, float)):
        parts["yield"] = _pct(yield_val)
    quality = sum(WEIGHTS[k] * parts[k] for k in WEIGHTS)
    eff_cov = parts["coverage"] * (float(yield_val) if isinstance(yield_val, (int, float)) else 1.0)
    score = round(eff_cov * quality / 100, 2)
    out = {"letter": None, "score": score, "quality": round(quality, 2),
           "parts": {k: round(v, 2) for k, v in parts.items()}, "caps": [], "reason": None, "identity": identity}
    why = []
    if inputs < MIN_GRADED_INPUTS:
        why.append(f"{inputs} inputs (needs {MIN_GRADED_INPUTS})")
    if repeats < MIN_GRADED_REPEATS:
        why.append(f"{repeats} repeat(s) (needs {MIN_GRADED_REPEATS})")
    if not complete:
        why.append("the test did not finish (money cap, Ctrl-C or runs that never started)")
    if not falseok.get("version"):
        why.append("falseok is missing")
    if why:
        out["reason"] = "ungraded: " + "; ".join(why)
        return out
    letter = next((l for t, l in LETTERS if score >= t), "F")
    if parts["coverage"] < 50 and ORDER.index(letter) < ORDER.index("D"):
        letter = "D"
        out["caps"].append("coverage under 50%: at most D")
    req = m.get("required_min")
    if parts["good_rows"] < 50 or (req is not None and req < 0.5):
        letter = "F"
        out["caps"].append("good rows under 50% or a required field under 50%: F")
    out["letter"] = letter
    if isinstance(yield_val, (int, float)):
        out["reason"] = (
            f"score {score} = coverage {parts['coverage']:.1f}% x yield {parts['yield']:.1f}% x quality {quality:.1f} / 100"
        )
    else:
        out["reason"] = f"score {score} = coverage {parts['coverage']:.1f}% x quality {quality:.1f} / 100"
    return out


def _integrity_rates(m: dict) -> tuple[float, float, float, int]:
    """Return (f_eff, r_noise, r_req_fail, fake_count), mutually exclusive over max(rows.returned, 1)."""
    rows = m.get("rows") or {}
    fake_d = m.get("fake_rows") or {}
    integ = m.get("integrity")
    if isinstance(integ, dict):
        rows_ret = max(int(integ.get("rows_returned") or rows.get("returned") or 0), 1)
        fake_cnt = int(integ.get("fake") or 0)
        noise_cnt = int(integ.get("noise") or 0)
        req_fail_cnt = int(integ.get("req_fail") or 0)
    else:
        raw_ret = rows.get("returned")
        rows_ret = max(int(raw_ret or 0), 1)
        if rows.get("fake") is not None:
            fake_cnt = int(rows["fake"])
        elif fake_d.get("numerator") is not None:
            fake_cnt = int(fake_d["numerator"])
        else:
            fake_cnt = 0
        if raw_ret is not None:
            linked = int(rows["linked"]) if rows.get("linked") is not None else rows_ret
            unlinked = max(0, rows_ret - linked)
            noise_cnt = min(
                max(0, rows_ret - fake_cnt),
                int(rows.get("duplicates") or 0) + int(rows.get("error_rows") or 0) + unlinked,
            )
            good_cnt = int(rows["good"]) if rows.get("good") is not None else max(0, rows_ret - fake_cnt - noise_cnt)
            req_fail_cnt = max(0, rows_ret - good_cnt - fake_cnt - noise_cnt)
        else:
            noise_cnt = 0
            req_fail_cnt = 0

    by_conf = fake_d.get("by_confidence") if isinstance(fake_d, dict) else None
    if isinstance(by_conf, dict) and by_conf:
        weighted_fake = (
            float(by_conf.get("high") or 0)
            + 0.5 * float(by_conf.get("medium") or 0)
            + float(by_conf.get("unclassified") or 0)
        )
        f_eff = weighted_fake / rows_ret
    elif rows.get("returned") is not None or isinstance(integ, dict):
        f_eff = fake_cnt / rows_ret
    elif isinstance(fake_d.get("value"), (int, float)):
        f_eff = float(fake_d["value"])
    else:
        f_eff = 0.0

    r_noise = noise_cnt / rows_ret
    r_req_fail = req_fail_cnt / rows_ret
    return _clamp01(f_eff), _clamp01(r_noise), _clamp01(r_req_fail), fake_cnt


def _fields_multiplier(m: dict) -> tuple[float, list[str]]:
    """Return (M_fields, dead_optional_fields)."""
    rows = m.get("rows") or {}
    n_good = int(rows.get("good") or 0)
    f3 = m.get("fields_f3")
    if isinstance(f3, dict) and f3:
        eligible = [(fn, d) for fn, d in f3.items() if isinstance(d, dict) and (d.get("support") or 0) > 0]
        if not eligible:
            return 0.0, []
        f_vals = [float(d["F"]) for _, d in eligible]
        f_mean = sum(f_vals) / len(f_vals)
        min_supp = max(10, 0.02 * n_good)
        min_cands = [float(d["F"]) for _, d in eligible if (d.get("support") or 0) >= min_supp]
        f_min = min(min_cands) if min_cands else f_mean
        f_eff = _clamp01(0.80 * f_mean + 0.20 * f_min)
        dead_supp = max(20, 0.05 * n_good)
        dead_fields = [
            fn for fn, d in eligible
            if not d.get("required") and (d.get("support") or 0) >= dead_supp and float(d["F"]) < 0.10
        ]
        return f_eff ** 2, dead_fields

    fields_d = m.get("fields")
    if isinstance(fields_d, dict) and fields_d:
        eligible_vals = []
        min_cands = []
        dead_fields = []
        min_supp = max(10, 0.02 * n_good)
        dead_supp = max(20, 0.05 * n_good)
        for fn, fd in fields_d.items():
            if not isinstance(fd, dict):
                continue
            den = fd.get("denominator") or 0
            val = fd.get("value")
            if den <= 0 or not isinstance(val, (int, float)):
                continue
            e_i = max(0.0, 1.0 - float(val))
            f_i = _clamp01(1.0 - e_i)
            eligible_vals.append(f_i)
            if den >= min_supp:
                min_cands.append(f_i)
            if not fd.get("required") and den >= dead_supp and f_i < 0.10:
                dead_fields.append(fn)
        if eligible_vals:
            f_mean = sum(eligible_vals) / len(eligible_vals)
            f_min = min(min_cands) if min_cands else f_mean
            f_eff = _clamp01(0.80 * f_mean + 0.20 * f_min)
            return f_eff ** 2, dead_fields

    ff_val = (m.get("fields_filled") or {}).get("value")
    if isinstance(ff_val, (int, float)):
        return _clamp01(float(ff_val)) ** 2, []
    return 0.0, []


def _stability_parts(stab: dict) -> tuple[float, float, float, float]:
    """Return (M_stab, s_runs, s_rows, s_vals)."""
    if not isinstance(stab, dict):
        return 1.0, 1.0, 1.0, 1.0
    runs_ok_d = stab.get("runs_ok")
    if isinstance(runs_ok_d, dict) and isinstance(runs_ok_d.get("value"), (int, float)):
        s_runs = _clamp01(float(runs_ok_d["value"]))
    else:
        s_runs = 1.0
    s_rows_raw = stab.get("same_rows_between_repeats_ok")
    if s_rows_raw is None:
        s_rows_raw = stab.get("same_rows_between_repeats")
    s_rows = _clamp01(float(s_rows_raw)) if isinstance(s_rows_raw, (int, float)) else 1.0
    vals_d = stab.get("values_same")
    if isinstance(vals_d, dict):
        v_raw = vals_d.get("value")
        s_vals = _clamp01(float(v_raw)) if isinstance(v_raw, (int, float)) else 1.0
    else:
        v_raw = stab.get("value")
        s_vals = _clamp01(float(v_raw)) if isinstance(v_raw, (int, float)) else 1.0
    m_stab = s_runs * ((s_rows * s_vals) ** 2)
    return m_stab, s_runs, s_rows, s_vals


def _speed_axis(m: dict, speed_class: str) -> dict:
    speed = m.get("speed") or {}
    ipm = speed.get("inputs_per_min")
    ipm_f = float(ipm) if isinstance(ipm, (int, float)) and not isinstance(ipm, bool) else None
    runs = m.get("runs") or {}
    planned = max(int(runs.get("planned") or 0), 1)
    by_status = runs.get("by_status") or {}
    t_timeout = _clamp01(int(by_status.get("timeout") or 0) / planned)

    # 429 rate from delivery (page mode), explicit throttled_429_rate, or rate_limited runs
    delivery = m.get("delivery")
    if isinstance(delivery, dict) and (delivery.get("attempted") or 0) > 0:
        t_429 = _clamp01(int(delivery.get("throttled_429") or 0) / int(delivery["attempted"]))
    else:
        run_429 = int(by_status.get("rate_limited") or 0) / planned
        row_429 = float(m.get("throttled_429_rate") or 0.0)
        t_429 = _clamp01(max(run_429, row_429))

    lat = speed.get("latency_s")
    jitter = 1.0
    if isinstance(lat, dict):
        p50, p95 = lat.get("p50"), lat.get("p95")
        if isinstance(p50, (int, float)) and isinstance(p95, (int, float)) and p50 > 0 and p95 >= 0:
            jitter = min(1.0, math.sqrt(3.0 / max(3.0, float(p95) / float(p50))))

    m_health = ((1.0 - t_timeout) ** 4) * ((1.0 - t_429) ** 1.5) * jitter

    if speed_class not in SPEED_BANDS:
        return {
            "score": None,
            "letter": None,
            "speed_class": "none",
            "vs_fastest": None,
            "note": None,
        }

    t_a, t_d = SPEED_BANDS[speed_class]
    if ipm_f is None or ipm_f <= 0.0:
        spd_rate = 0.0
    else:
        raw = 90.0 + 30.0 * (math.log10(ipm_f / t_a) / math.log10(t_a / t_d))
        spd_rate = max(0.0, min(100.0, raw))
    spd_score = round(spd_rate * m_health, 2)
    return {
        "score": spd_score,
        "letter": _letter_for(spd_score),
        "speed_class": speed_class,
        "health": round(m_health, 4),
        "vs_fastest": None,
        "note": None,
    }


def _cost_axis(m: dict) -> dict:
    cost = m.get("cost") or {}
    basis = cost.get("basis")
    small_sample = bool(cost.get("small_sample"))
    usd_1k = cost.get("per_1k_good_rows_usd")
    if usd_1k is None and "per_1k_good_rows_usd" not in cost:
        usd_1k = cost.get("per_1k_inputs_usd")
    if (
        basis is None
        or small_sample
        or not isinstance(usd_1k, (int, float))
        or isinstance(usd_1k, bool)
        or not math.isfinite(float(usd_1k))
    ):
        return {
            "score": None,
            "letter": None,
            "display": "?",
            "declared": basis == "declared",
            "small_sample": small_sample,
            "usd_per_1k_good_rows": float(usd_1k) if isinstance(usd_1k, (int, float)) and not isinstance(usd_1k, bool) else None,
            "basis": basis,
        }
    v = max(0.0, float(usd_1k))
    if v <= 0.0:
        score = 100.0
        letter = "A"
    elif v <= 0.25:
        score = 100.0 - 10.0 * (v / 0.25)
        letter = "A"
    elif v <= 1.0:
        score = 90.0 - 10.0 * (math.log10(v / 0.25) / math.log10(4.0))
        letter = "B"
    elif v <= 5.0:
        score = 80.0 - 10.0 * (math.log10(v / 1.0) / math.log10(5.0))
        letter = "C"
    elif v <= 20.0:
        score = 70.0 - 10.0 * (math.log10(v / 5.0) / math.log10(4.0))
        letter = "D"
    else:
        score = max(0.0, 60.0 - 10.0 * (math.log10(v / 20.0) / math.log10(4.0)))
        letter = "F"
    declared = basis == "declared"
    return {
        "score": round(score, 2),
        "letter": letter,
        "display": f"{letter}*" if declared else letter,
        "declared": declared,
        "small_sample": False,
        "usd_per_1k_good_rows": round(v, 6),
        "basis": basis,
    }


def _apply_formula3_caps(
    score: float,
    *,
    c: float,
    f_eff: float,
    fake_count: int,
    req_min: float | None,
    good_rows_val: float,
    dead_fields: list[str],
    s_runs: float,
    s_rows_vals: float,
) -> tuple[str, list[str]]:
    letter = _letter_for(score)
    caps: list[str] = []

    if fake_count >= 2:
        if f_eff >= 0.05:
            letter = _cap_letter(letter, "F")
            caps.append("effective fake rate >= 5%: F")
        elif f_eff >= 0.02:
            letter = _cap_letter(letter, "C")
            caps.append("effective fake rate >= 2%: at most C")
        elif f_eff >= 0.01:
            letter = _cap_letter(letter, "B")
            caps.append("effective fake rate >= 1%: at most B")

    if c < 0.60:
        letter = _cap_letter(letter, "F")
        caps.append("effective coverage under 60%: F")
    elif c < 0.75:
        letter = _cap_letter(letter, "D")
        caps.append("effective coverage under 75%: at most D")
    elif c < 0.90:
        letter = _cap_letter(letter, "C")
        caps.append("effective coverage under 90%: at most C")

    if req_min is not None:
        if req_min < 0.75:
            letter = _cap_letter(letter, "F")
            caps.append("required field fill rate under 75% over linked rows: F")
        elif req_min < 0.90:
            letter = _cap_letter(letter, "C")
            caps.append("required field fill rate under 90% over linked rows: at most C")

    if good_rows_val < 0.75:
        letter = _cap_letter(letter, "F")
        caps.append("good rows under 75%: F")

    if dead_fields:
        letter = _cap_letter(letter, "D")
        shown = ", ".join(dead_fields[:3])
        caps.append(f"dead optional field ({shown}) under 10%: at most D")

    if s_runs < 0.75:
        letter = _cap_letter(letter, "F")
        caps.append("run reliability under 75%: F")
    elif s_runs < 0.95:
        letter = _cap_letter(letter, "C")
        caps.append("failed runs (runs_ok under 95%): at most C")

    if s_rows_vals < 0.85:
        letter = _cap_letter(letter, "D")
        caps.append("repeat stability under 85%: at most D")

    return letter, caps


def _grade_formula3(
    m: dict,
    stab: dict,
    *,
    inputs: int,
    repeats: int,
    complete: bool,
    falseok: dict,
    speed_class: str = "none",
) -> dict:
    identity = {"formula": 3, "falseok": falseok.get("version"), "falseok_rules": falseok.get("rules_fingerprint")}
    cov_raw = (m.get("coverage") or {}).get("value")
    cov_val = _clamp01(float(cov_raw or 0.0))
    yield_m = m.get("yield")
    yield_val = yield_m.get("value") if isinstance(yield_m, dict) else None
    has_yield = isinstance(yield_val, (int, float)) and not isinstance(yield_val, bool)
    c = _clamp01(cov_val * (float(yield_val) if has_yield else 1.0))

    m_cov = c ** 2.5
    f_eff, r_noise, r_req_fail, fake_cnt = _integrity_rates(m)
    m_int = ((1.0 - f_eff) ** 12) * ((1.0 - r_noise) ** 3) * (1.0 - r_req_fail)
    m_fields, dead_fields = _fields_multiplier(m)
    m_stab, s_runs, s_rows, s_vals = _stability_parts(stab)
    if has_yield:
        # List mode: a search legitimately returns new rows hours later (new jobs, new posts). Row-set overlap between
        # repeats measures the world changing, not the scraper; it is reported, never graded (calibration on real runs, see CHANGELOG 3.0.0).
        s_rows = 1.0
        m_stab = s_runs * (s_vals ** 2)

    score = round(100.0 * m_cov * m_int * m_fields * m_stab, 2)
    quality = round(100.0 * m_int * m_fields * m_stab, 2)

    parts = {
        "coverage": round(_pct(cov_raw), 2),
        "good_rows": round(_pct((m.get("good_rows") or {}).get("value")), 2),
        "fields_filled": round(_pct((m.get("fields_filled") or {}).get("value")), 2),
        "stability": round(_pct(stab.get("value") if isinstance(stab, dict) else 1.0), 2),
    }
    if has_yield:
        parts["yield"] = round(_pct(yield_val), 2)

    cov_s = round(100.0 * m_cov, 2)
    int_s = round(100.0 * m_int, 2)
    fld_s = round(100.0 * m_fields, 2)
    stb_s = round(100.0 * m_stab, 2)
    axes = {
        "cov": {"score": cov_s, "letter": _letter_for(cov_s)},
        "int": {"score": int_s, "letter": _letter_for(int_s)},
        "fld": {"score": fld_s, "letter": _letter_for(fld_s)},
        "stb": {"score": stb_s, "letter": _letter_for(stb_s)},
        "spd": _speed_axis(m, speed_class),
        "cst": _cost_axis(m),
    }

    out = {
        "letter": None,
        "score": score,
        "quality": quality,
        "parts": parts,
        "caps": [],
        "reason": None,
        "identity": identity,
        "axes": axes,
        "provisional": False,
        "grade_band": None,
    }

    why = []
    if inputs < MIN_GRADED_INPUTS:
        why.append(f"{inputs} inputs (needs {MIN_GRADED_INPUTS})")
    if repeats < MIN_GRADED_REPEATS:
        why.append(f"{repeats} repeat(s) (needs {MIN_GRADED_REPEATS})")
    if not complete:
        why.append("the test did not finish (money cap, Ctrl-C or runs that never started)")
    if not falseok.get("version"):
        why.append("falseok is missing")
    if why:
        out["reason"] = "ungraded: " + "; ".join(why)
        return out

    req_min = m.get("required_min_linked")
    if req_min is None:
        req_min = m.get("required_min")
    gr_val = (m.get("good_rows") or {}).get("value")
    good_rows_val = float(gr_val) if isinstance(gr_val, (int, float)) else 0.0

    letter, caps = _apply_formula3_caps(
        score,
        c=c,
        f_eff=f_eff,
        fake_count=fake_cnt,
        req_min=float(req_min) if isinstance(req_min, (int, float)) else None,
        good_rows_val=good_rows_val,
        dead_fields=dead_fields,
        s_runs=s_runs,
        s_rows_vals=s_rows * s_vals,
    )
    out["letter"] = letter
    out["caps"] = caps
    out["provisional"] = inputs < MIN_VERIFIED_INPUTS

    # Grade confidence band from input-level Wilson 95% bounds on coverage
    w95 = (m.get("coverage") or {}).get("wilson_95")
    if isinstance(w95, dict) and isinstance(w95.get("low"), (int, float)) and isinstance(w95.get("high"), (int, float)):
        yld_f = float(yield_val) if has_yield else 1.0
        c_lo = _clamp01(float(w95["low"]) * yld_f)
        c_hi = _clamp01(float(w95["high"]) * yld_f)
        sc_lo = round(100.0 * (c_lo ** 2.5) * m_int * m_fields * m_stab, 2)
        sc_hi = round(100.0 * (c_hi ** 2.5) * m_int * m_fields * m_stab, 2)
        l_lo, _ = _apply_formula3_caps(
            sc_lo,
            c=c_lo,
            f_eff=f_eff,
            fake_count=fake_cnt,
            req_min=float(req_min) if isinstance(req_min, (int, float)) else None,
            good_rows_val=good_rows_val,
            dead_fields=dead_fields,
            s_runs=s_runs,
            s_rows_vals=s_rows * s_vals,
        )
        l_hi, _ = _apply_formula3_caps(
            sc_hi,
            c=c_hi,
            f_eff=f_eff,
            fake_count=fake_cnt,
            req_min=float(req_min) if isinstance(req_min, (int, float)) else None,
            good_rows_val=good_rows_val,
            dead_fields=dead_fields,
            s_runs=s_runs,
            s_rows_vals=s_rows * s_vals,
        )
        # Ensure monotonicity around point-estimate letter
        if ORDER.index(l_lo) < ORDER.index(letter):
            l_lo = letter
        if ORDER.index(l_hi) > ORDER.index(letter):
            l_hi = letter
        out["grade_band"] = {
            "low": l_lo,
            "high": l_hi,
            "low_score": sc_lo,
            "high_score": sc_hi,
            "n": int(w95.get("n") or inputs),
        }

    out["reason"] = (
        f"score {score} = 100 x cov {m_cov:.3f} x int {m_int:.3f} x fld {m_fields:.3f} x stb {m_stab:.3f}"
    )
    return out


def attach_peer_speed(scrapers_out: dict) -> None:
    """Populate `vs_fastest` and `note` on each scraper's `grade.axes.spd` against scrapers with COV >= 50 and fake < 5%."""
    qualifying_ipms: list[float] = []
    for sm in scrapers_out.values():
        if not isinstance(sm, dict):
            continue
        g = sm.get("grade") or {}
        axes = g.get("axes")
        if not isinstance(axes, dict):
            continue
        cov_s = (axes.get("cov") or {}).get("score")
        spd = axes.get("spd") or {}
        ipm = (sm.get("speed") or {}).get("inputs_per_min")
        if ipm is None:
            ipm = spd.get("inputs_per_min")
        f_eff, _, _, _ = _integrity_rates(sm)
        if (
            isinstance(cov_s, (int, float))
            and cov_s >= 50.0
            and f_eff < 0.05
            and isinstance(ipm, (int, float))
            and ipm > 0.0
        ):
            qualifying_ipms.append(float(ipm))
    if not qualifying_ipms:
        return
    fastest = max(qualifying_ipms)
    for sm in scrapers_out.values():
        if not isinstance(sm, dict):
            continue
        axes = (sm.get("grade") or {}).get("axes")
        if not isinstance(axes, dict):
            continue
        spd = axes.get("spd")
        if not isinstance(spd, dict):
            continue
        ipm = (sm.get("speed") or {}).get("inputs_per_min")
        if ipm is None:
            ipm = spd.get("inputs_per_min")
        if isinstance(ipm, (int, float)) and ipm > 0.0:
            ratio = round(fastest / float(ipm), 2)
            spd["vs_fastest"] = ratio
            if ratio > 1.0:
                spd["note"] = f"{ratio:.1f}x slower than the fastest"
            else:
                spd["note"] = None


def grade(
    m: dict,
    stab: dict,
    *,
    inputs: int,
    repeats: int,
    complete: bool,
    falseok: dict,
    formula: int = FORMULA,
    speed_class: str = "none",
) -> dict:
    """m = one scraper's measures; stab = its stability. Returns grade dict for formula 3 (default) or formula 2."""
    if formula == 2:
        return _grade_formula2(m, stab, inputs=inputs, repeats=repeats, complete=complete, falseok=falseok)
    return _grade_formula3(
        m, stab, inputs=inputs, repeats=repeats, complete=complete, falseok=falseok, speed_class=speed_class
    )
