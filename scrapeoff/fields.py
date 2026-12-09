"""Field types and filler. `check(value, spec)` says whether a value is a real value of its declared type."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .config import FieldSpec

# Values that stand in for "nothing". Compared after strip + casefold.
FILLER = {
    "", "n/a", "na", "n.a.", "null", "none", "nil", "undefined", "nan", "-", "--", "—", "–", "?", "unknown",
    "not available", "not specified", "tbd", "tba", "no data", "empty", "[]", "{}", "0000-00-00",
    "loading", "loading...", "loading…", "please wait", "please wait...", "...", "…", "untitled", "no title",
    "no name", "unnamed", "[object object]", "undefined undefined", "null null", "placeholder",
}
# Template text that was never filled: {{title}}, ${title}, {title}, %TITLE%, lorem ipsum.
PLACEHOLDER_RE = re.compile(r"\{\{.*\}\}|\$\{.*\}|\{[\w.]+\}|%[\w.]+%|lorem ipsum\b.*|\[object \w+\]", re.I | re.S)
MONEY_FILLER = {"0", "0.0", "0.00", "$0", "$0.00", "0,00"}

_NUM_RE = re.compile(r"[-+]?\d[\d.,\s']*")
CURRENCY_SIGNS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "₽": "RUB", "₩": "KRW", "₺": "TRY",
                  "zł": "PLN", "lei": "RON", "kr": None, "r$": "BRL", "a$": "AUD", "c$": "CAD"}
_CODE_RE = re.compile(r"\b([A-Z]{3})\b")
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d.%m.%Y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%m/%d/%Y")


def is_filler(value, money: bool = False) -> bool:
    if value is None:
        return True
    if isinstance(value, (list, dict)):
        return len(value) == 0
    if isinstance(value, float) and math.isnan(value):
        return True
    s = str(value).strip().casefold()
    return (s in FILLER or PLACEHOLDER_RE.fullmatch(s) is not None
            or (money and (s in MONEY_FILLER or value == 0)))


def parse_number(value) -> float | None:
    """1299 / "1,299.00" / "1.299,00" / "1 299" / "$12.5k"-free: returns a float or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            f = float(value)
        except OverflowError:          # an int with hundreds of digits: not a usable number
            return None
        return f if math.isfinite(f) else None
    if not isinstance(value, str):
        return None
    m = _NUM_RE.search(value)
    if not m:
        return None
    s = re.sub(r"[\s']", "", m.group(0)).rstrip(".,")
    if "," in s and "." in s:
        # the later separator is the decimal one
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        # "1,299" and "1,299,000": thousands; "12,5": decimal comma
        s = s.replace(",", "") if s.count(",") > 1 or len(tail) == 3 else head + "." + tail
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def currency_of(value) -> str | None:
    if not isinstance(value, str):
        return None
    m = _CODE_RE.search(value)
    if m:
        return m.group(1)
    low = value.casefold()
    for sign, code in sorted(CURRENCY_SIGNS.items(), key=lambda kv: -len(kv[0])):
        if sign in low and code:
            return code
    return None


def parse_date(value) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e11:          # milliseconds
            v /= 1000
        if 0 < v < 4.2e9:
            return datetime.fromtimestamp(v, tz=timezone.utc)
        return None
    if not isinstance(value, str):
        return None
    s = value.strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def is_url(value) -> bool:
    if not isinstance(value, str) or " " in value.strip():
        return False
    p = urlsplit(value.strip())
    return p.scheme in ("http", "https") and "." in (p.hostname or "")


def check(value, spec: FieldSpec) -> tuple[bool, str]:
    """(passes, reason). Reason is "ok", "missing", "filler" or "type"."""
    if value is None:
        return False, "missing"
    if is_filler(value, money=spec.type == "money") or (
            isinstance(value, str) and value.strip().casefold() == spec.name.casefold()):
        return False, "filler"
    t = spec.type
    if t == "text":
        ok = isinstance(value, (str, int, float)) and not isinstance(value, bool)
    elif t in ("number", "money"):
        n = parse_number(value)
        ok = n is not None and (spec.min is None or n >= spec.min) and (spec.max is None or n <= spec.max)
    elif t == "url":
        ok = is_url(value)
    elif t == "date":
        ok = parse_date(value) is not None
    elif t == "bool":
        ok = isinstance(value, bool) or str(value).strip().casefold() in {"true", "false", "yes", "no", "1", "0"}
    elif t == "enum":
        ok = str(value).strip().casefold() in {v.casefold() for v in spec.values or []}
    elif t == "regex":
        ok = isinstance(value, (str, int, float)) and re.fullmatch(spec.pattern, str(value)) is not None
    else:
        ok = False
    return (True, "ok") if ok else (False, "type")
