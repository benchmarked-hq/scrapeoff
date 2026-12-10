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
MONEY_FILLER: set[str] = set()   # Schema 2: 0 is a valid money value (free items/apps); use min = 0.01 if needed

_NUM_RE = re.compile(r"[-+]?\d[\d.,\s']*")
_WS_QUOTE_RE = re.compile(r"[\s']")
_CUR_SIGN_PAT = r"(?i:r\$|a\$|c\$|[$€£¥₹₽₩₺]|\b(?:lei|kr|zł)\b)"
_CUR_SIGN_PREFIX_RE = re.compile(rf"{_CUR_SIGN_PAT}\s*([-+]?\d[\d.,\s']*)")
_CUR_SIGN_SUFFIX_RE = re.compile(rf"([-+]?\d[\d.,\s']*)\s*{_CUR_SIGN_PAT}")
_CUR_CODE_PREFIX_RE = re.compile(r"\b[A-Z]{3}\b\s*([-+]?\d[\d.,\s']*)")
_CUR_CODE_SUFFIX_RE = re.compile(r"([-+]?\d[\d.,\s']*)\s*\b[A-Z]{3}\b")
CURRENCY_SIGNS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "₽": "RUB", "₩": "KRW", "₺": "TRY",
                  "zł": "PLN", "lei": "RON", "kr": None, "r$": "BRL", "a$": "AUD", "c$": "CAD"}
_CURRENCY_SORTED = tuple(sorted(((k, v) for k, v in CURRENCY_SIGNS.items() if v), key=lambda kv: -len(kv[0])))
_CODE_RE = re.compile(r"\b([A-Z]{3})\b")
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d.%m.%Y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%m/%d/%Y")
_DATE_ONLY_RE = re.compile(r"\s*\d{4}-\d{2}-\d{2}\s*")
_TIME_COLON_RE = re.compile(r"\d:\d")
_BASIC_ISO_TIME_RE = re.compile(r"\d{4}-?\d{2}-?\d{2}[T ]\d{2}", re.I)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_EPOCH_ORDINAL = 719163
_BOOL_STRS = frozenset(("true", "false", "yes", "no", "1", "0"))
_MAX_FILLER_LEN = max(len(x) for x in FILLER)
_MAX_MONEY_FILLER_LEN = 0


def is_filler(value, money: bool = False) -> bool:
    if value is None:
        return True
    tv = type(value)
    if tv is str:
        s = value.strip()
        if not s:
            return True
        s = s.lower() if s.isascii() else s.casefold()
        ls = len(s)
        if ls <= _MAX_FILLER_LEN and s in FILLER:
            return True
        c0 = s[0]
        if c0 in "{$%[" or (c0 == "l" and s.startswith("lorem ipsum")):
            return PLACEHOLDER_RE.fullmatch(s) is not None
        return False
    if tv is int:
        return False
    if tv is float:
        return math.isnan(value)
    if tv is bool:
        return False
    if tv is list or tv is dict:
        return len(value) == 0
    if isinstance(value, (list, dict)):
        return len(value) == 0
    if isinstance(value, float) and math.isnan(value):
        return True
    s = str(value).strip().casefold()
    return s in FILLER or PLACEHOLDER_RE.fullmatch(s) is not None


def parse_number(value) -> float | None:
    """1299 / "1,299.00" / "1.299,00" / "1.299 €" / "1 299" / "2-pack $19.99": returns a float or None."""
    tv = type(value)
    if tv is int or tv is float:
        try:
            f = float(value)
        except OverflowError:          # an int with hundreds of digits: not a usable number
            return None
        return f if math.isfinite(f) else None
    if tv is bool:
        return None
    if tv is not str:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            try:
                f = float(value)
            except OverflowError:
                return None
            return f if math.isfinite(f) else None
        if not isinstance(value, str):
            return None
    has_currency = False
    m = _CUR_SIGN_PREFIX_RE.search(value) or _CUR_SIGN_SUFFIX_RE.search(value)
    if m:
        raw_num = m.group(1)
        has_currency = True
    else:
        m = _CUR_CODE_PREFIX_RE.search(value) or _CUR_CODE_SUFFIX_RE.search(value)
        if m:
            raw_num = m.group(1)
            has_currency = True
        else:
            m = _NUM_RE.search(value)
            if not m:
                return None
            raw_num = m.group(0)
    s = _WS_QUOTE_RE.sub("", raw_num).rstrip(".,")
    if "," in s and "." in s:
        # the later separator is the decimal one
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        # "1,299" and "1,299,000": thousands; "12,5": decimal comma
        s = s.replace(",", "") if s.count(",") > 1 or len(tail) == 3 else head + "." + tail
    elif s.count(".") > 1:
        s = s.replace(".", "")
    elif "." in s and has_currency:
        # European integer prices with dot thousands separator: "1.299 €", "1.299 lei"
        head, _, tail = s.rpartition(".")
        head_digits = head.lstrip("+-")
        if len(tail) == 3 and 1 <= len(head_digits) <= 3 and head_digits[0] != "0":
            s = head + tail
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def currency_of(value) -> str | None:
    if type(value) is not str and not isinstance(value, str):
        return None
    m = _CODE_RE.search(value)
    if m:
        return m.group(1)
    low = value.lower() if value.isascii() else value.casefold()
    for sign, code in _CURRENCY_SORTED:
        if sign in low:
            return code
    return None


def parse_date(value) -> datetime | None:
    tv = type(value)
    if tv is bool:
        return None
    if tv is int or tv is float:
        v = float(value)
        if v > 1e11:          # milliseconds
            v /= 1000
        if 0 < v < 4.2e9:
            return datetime.fromtimestamp(v, tz=timezone.utc)
        return None
    if tv is not str:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            v = float(value)
            if v > 1e11:
                v /= 1000
            if 0 < v < 4.2e9:
                return datetime.fromtimestamp(v, tz=timezone.utc)
            return None
        if not isinstance(value, str):
            return None
    s = value.strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def is_date_only_str(value: str) -> bool:
    """True when a parsed date string has no time-of-day component (handles both extended and basic ISO)."""
    if _DATE_ONLY_RE.fullmatch(value) is not None:
        return True
    return _TIME_COLON_RE.search(value) is None and _BASIC_ISO_TIME_RE.search(value) is None


def parse_date_compact(value) -> tuple[int, int, bool] | None:
    """Return (epoch_us, day_ordinal_utc, is_date_only) with zero datetime allocation for integer epoch timestamps."""
    tv = type(value)
    if tv is int:
        if value > 100_000_000_000:  # > 1e11: milliseconds
            if value < 4_200_000_000_000:
                return (value * 1000, (value // 86_400_000) + _EPOCH_ORDINAL, False)
            return None
        if 0 < value < 4_200_000_000:
            return (value * 1_000_000, (value // 86_400) + _EPOCH_ORDINAL, False)
        return None
    d = parse_date(value)
    if d is None:
        return None
    delta = d - _EPOCH
    ts_us = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    is_do = isinstance(value, str) and is_date_only_str(value)
    return (ts_us, d.date().toordinal(), is_do)


def is_url(value) -> bool:
    if type(value) is not str and not isinstance(value, str):
        return False
    s = value.strip()
    if not s or " " in s:
        return False
    if not (s.startswith("http://") or s.startswith("https://")):
        low = s[:8].lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            return False
    p = urlsplit(s)
    return p.scheme in ("http", "https") and "." in (p.hostname or "")


def check(value, spec: FieldSpec) -> tuple[bool, str]:
    """(passes, reason). Reason is "ok", "missing", "filler" or "type"."""
    if value is None:
        return False, "missing"
    t = spec.type
    money = t == "money"
    if is_filler(value, money=money) or (
            isinstance(value, str) and value.strip().casefold() == spec.name.casefold()):
        return False, "filler"
    if t == "text" or t == "document":
        tv = type(value)
        if tv is str or tv is int or tv is float:
            ok = True
        elif t == "text" and (tv is list or isinstance(value, list)):
            ok = (
                bool(value)
                and all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in value)
                and any(not is_filler(x) for x in value)
            )
        else:
            ok = isinstance(value, (str, int, float)) and not isinstance(value, bool)
    elif t in ("number", "money"):
        n = parse_number(value)
        if n is None:
            return False, "type"
        if spec.nonzero and n == 0.0:
            return False, "nonzero"
        ok = (spec.min is None or n >= spec.min) and (spec.max is None or n <= spec.max)
    elif t == "url":
        ok = is_url(value)
    elif t == "date":
        tv = type(value)
        if tv is int or tv is float:
            v = float(value)
            if v > 1e11:
                v /= 1000
            ok = 0 < v < 4.2e9
        else:
            ok = parse_date(value) is not None
    elif t == "bool":
        ok = isinstance(value, bool) or str(value).strip().casefold() in _BOOL_STRS
    elif t == "enum":
        ok = str(value).strip().casefold() in {v.casefold() for v in spec.values or []}
    elif t == "regex":
        ok = isinstance(value, (str, int, float)) and re.fullmatch(spec.pattern, str(value)) is not None
    else:
        ok = False
    return (True, "ok") if ok else (False, "type")


def compile_checker(spec: FieldSpec, cache_limit: int = 65_536):
    """Compile a specialized per-field checker with bounded memoization for str/int values."""
    t = spec.type
    money = t == "money"
    name_cf = spec.name.lower() if spec.name.isascii() else spec.name.casefold()
    min_v = spec.min
    max_v = spec.max
    nonzero = spec.nonzero
    enum_set = frozenset(v.casefold() for v in spec.values or []) if t == "enum" else None
    pat_rx = re.compile(spec.pattern) if t == "regex" and spec.pattern else None

    str_cache: dict[str, tuple[bool, str]] = {}
    int_cache: dict[int, tuple[bool, str]] = {}

    OK = (True, "ok")
    MISSING = (False, "missing")
    FILLER_RES = (False, "filler")
    TYPE_RES = (False, "type")
    NONZERO_RES = (False, "nonzero")

    def _check_str(s: str) -> tuple[bool, str]:
        res = str_cache.get(s)
        if res is not None:
            return res
        st = s.strip()
        if not st:
            res = FILLER_RES
        else:
            sl = st.lower() if st.isascii() else st.casefold()
            ls = len(sl)
            if (ls <= _MAX_FILLER_LEN and sl in FILLER) or sl == name_cf:
                res = FILLER_RES
            elif (sl[0] in "{$%[" or (sl[0] == "l" and sl.startswith("lorem ipsum"))) and PLACEHOLDER_RE.fullmatch(sl) is not None:
                res = FILLER_RES
            elif t == "text" or t == "document":
                res = OK
            elif t == "enum":
                res = OK if sl in enum_set else TYPE_RES
            elif t == "number" or money:
                n = parse_number(s)
                if n is None:
                    res = TYPE_RES
                elif nonzero and n == 0.0:
                    res = NONZERO_RES
                else:
                    ok = (min_v is None or n >= min_v) and (max_v is None or n <= max_v)
                    res = OK if ok else TYPE_RES
            elif t == "url":
                res = OK if is_url(s) else TYPE_RES
            elif t == "date":
                res = OK if parse_date(s) is not None else TYPE_RES
            elif t == "bool":
                res = OK if sl in _BOOL_STRS else TYPE_RES
            elif t == "regex":
                res = OK if (pat_rx is not None and pat_rx.fullmatch(s) is not None) else TYPE_RES
            else:
                res = TYPE_RES
        if len(str_cache) >= cache_limit:
            str_cache.clear()
        str_cache[s] = res
        return res

    def _check_int(v: int) -> tuple[bool, str]:
        res = int_cache.get(v)
        if res is not None:
            return res
        if t == "text":
            res = OK
        elif t == "date":
            vf = float(v)
            if vf > 1e11:
                vf /= 1000
            res = OK if 0 < vf < 4.2e9 else TYPE_RES
        elif t == "number" or money:
            try:
                vf = float(v)
            except OverflowError:
                res = TYPE_RES
            else:
                if not math.isfinite(vf):
                    res = TYPE_RES
                elif nonzero and vf == 0.0:
                    res = NONZERO_RES
                else:
                    ok = (min_v is None or vf >= min_v) and (max_v is None or vf <= max_v)
                    res = OK if ok else TYPE_RES
        elif t == "bool":
            res = OK if (v == 0 or v == 1) else TYPE_RES
        elif t == "enum":
            res = OK if str(v) in enum_set else TYPE_RES
        elif t == "regex":
            res = OK if (pat_rx is not None and pat_rx.fullmatch(str(v)) is not None) else TYPE_RES
        else:
            res = TYPE_RES
        if len(int_cache) >= cache_limit:
            int_cache.clear()
        int_cache[v] = res
        return res

    def check_val(value) -> tuple[bool, str]:
        if value is None:
            return MISSING
        tv = type(value)
        if tv is str:
            return _check_str(value)
        if tv is int:
            return _check_int(value)
        return check(value, spec)

    return check_val
