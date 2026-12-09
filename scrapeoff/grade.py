"""The A-F grade, formula 1 (docs/grade.md, frozen). Quality only: the price sits next to it, never inside."""
from __future__ import annotations

from .config import MIN_GRADED_INPUTS, MIN_GRADED_REPEATS

FORMULA = 1
WEIGHTS = {"good_rows": 0.45, "fields_filled": 0.35, "stability": 0.20}
LETTERS = [(90, "A"), (80, "B"), (70, "C"), (60, "D")]
ORDER = "ABCDF"


def _pct(x) -> float:
    return 100.0 * float(x or 0)


def grade(m: dict, stab: dict, *, inputs: int, repeats: int, complete: bool, falseok: dict) -> dict:
    """m = one scraper's measures; stab = its stability. Returns {letter|None, score, parts, caps, reason, identity}."""
    identity = {"formula": FORMULA, "falseok": falseok.get("version"), "falseok_rules": falseok.get("rules_fingerprint")}
    parts = {"coverage": _pct(m["coverage"]["value"]), "good_rows": _pct(m["good_rows"]["value"]),
             "fields_filled": _pct(m["fields_filled"]["value"]), "stability": _pct(stab["value"])}
    quality = sum(WEIGHTS[k] * parts[k] for k in WEIGHTS)
    score = round(parts["coverage"] * quality / 100, 2)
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
    out["reason"] = f"score {score} = coverage {parts['coverage']:.1f}% x quality {quality:.1f} / 100"
    return out
