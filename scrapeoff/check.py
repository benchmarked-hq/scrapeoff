"""scrapeoff check: exit 0 when the report is good enough, 1 when not (for CI)."""
from __future__ import annotations

from .grade import ORDER

DEFAULT_MAX_DROP = 5.0


def _letter_rank(letter) -> int:
    return ORDER.index(letter) if letter in ORDER else len(ORDER)


def check(rep: dict, min_grade: str | None = None, baseline: dict | None = None, scrapers: list[str] | None = None,
          max_drop: float = DEFAULT_MAX_DROP, allow_ungraded: bool = False) -> list[str]:
    """Returns the problems (empty = pass). Reads only keys schema 1 defines; unknown keys are ignored."""
    problems = []
    all_s = rep.get("scrapers") or {}
    names = scrapers or list(all_s)
    for n in names:
        if n not in all_s:
            problems.append(f"{n}: not in the report")
    if rep.get("complete") is False:
        problems.append("the test did not finish (money cap, Ctrl-C or runs that never started)")
    base_s = (baseline or {}).get("scrapers") or {}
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
        b = base_s.get(n)
        if baseline is not None and isinstance(b, dict):
            bg = b.get("grade") or {}
            if bg.get("letter") and letter and _letter_rank(letter) > _letter_rank(bg["letter"]):
                problems.append(f"{n}: grade fell from {bg['letter']} to {letter}")
            if isinstance(bg.get("score"), (int, float)) and isinstance(score, (int, float)) and bg["score"] - score > max_drop:
                problems.append(f"{n}: score fell {bg['score'] - score:.1f} points ({bg['score']} -> {score}; allowed {max_drop})")
            bc = (b.get("coverage") or {}).get("value")
            sc = (s.get("coverage") or {}).get("value")
            if isinstance(bc, (int, float)) and isinstance(sc, (int, float)) and (bc - sc) * 100 > max_drop:
                problems.append(f"{n}: coverage fell from {bc:.1%} to {sc:.1%}")
    return problems
