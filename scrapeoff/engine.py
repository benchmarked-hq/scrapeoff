"""Streaming single-pass ingest and compact columnar evaluation engine.

Computes bit-for-bit identical results to the reference RowView implementation in measure.py + agree.py,
while discarding raw row dicts immediately on stream-in and storing per-row state in compact arrays.
"""
from __future__ import annotations

import codecs
import gc
import hashlib
import json
import math
import re
import zlib
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import agree as _agree
from . import blocks
from .config import Config
from .fields import (
    FILLER,
    MONEY_FILLER,
    PLACEHOLDER_RE,
    _BOOL_STRS,
    _MAX_FILLER_LEN,
    _MAX_MONEY_FILLER_LEN,
    check as field_check,
    currency_of,
    is_filler,
    is_url,
    parse_date,
    parse_date_compact,
    parse_number,
)
from .link import Linker
from .link import key_suffix
from .link import norm_text as link_norm_text
from .link import norm_url
from .runners.apify import APIFY_COST_BASES
from .stats import latency_percentiles, paired_scraper_comparisons, wilson_ci
from .util import _C_CANON_ENCODER, canonical_json, compile_path, link_note, run_net_seconds, sha256_of

CONSTANT_SHARE = 0.30
CONSTANT_MIN_ROWS = 10
LONG_TEXT = 40
REPEATED_TITLE_INPUTS = 3
TITLE_FIELDS = ("title", "name")
TITLE_LIKE = frozenset(("title", "name", "headline"))
_TITLE_SUFFIXES = ("_title", "_name", "_headline", "Title", "Name", "Headline")
WEAK_TITLE_SHARE = 0.05
ERROR_KEYS = ("error", "errorMessage", "error_message", "#error", "errors")
_ERROR_KEYS_SET = frozenset(ERROR_KEYS)
_LAT_KEYS_SET = frozenset(("seconds", "latency_s", "latency_ms"))
MAX_SCAN_DEPTH = 4
USUAL_SHARE = 0.50
HOLLOW_MIN_ROWS = 20
SCALE_MIN_ROWS = 1000             # below this many rows (or this many on every input) the report says "not tested at scale"
SCALE_MIN_ROWS_PER_INPUT = 200
HOLLOW_MIN_FIELDS = 3

_EQUAL = _agree.EQUAL
_DIFFER = _agree.DIFFER
_NOT_COMPARABLE = _agree.NOT_COMPARABLE
_ONE_MISSING = _agree.ONE_MISSING
_BOTH_MISSING = _agree.BOTH_MISSING
_EXAMPLES = _agree.EXAMPLES
_JSON_SORTED_ENCODE = json.JSONEncoder(sort_keys=True).encode
_JSON_DECODER = json.JSONDecoder()
_RAW_DECODE = _JSON_DECODER.raw_decode
_SCAN_ONCE = _JSON_DECODER.scan_once
_MISSING_SENTINEL = object()

try:
    import orjson as _orjson
except ImportError:
    _orjson = None


@dataclass
class StreamMeta:
    file_fp: str
    total_rows: int
    run_fps: dict[int, str]
    run_counts: dict[int, int]


class CompactInputs:
    """Compact columnar representation of per-input status (2 MB instead of 220 MB for 200k inputs).

    Supports direct JSON serialization, unresolved-item summaries, zero-allocation verify comparison,
    and full list[dict] materialization via to_list().
    """

    __slots__ = ("resolved", "good_rows", "rows", "errors", "duration_s", "repeats", "gone")

    def __init__(
        self,
        resolved: array,
        good_rows: array,
        rows: array,
        errors: dict[int, list[str]],
        duration_s: dict[int, float],
        repeats: int,
        gone: bytearray | None = None,
    ):
        self.resolved = resolved
        self.good_rows = good_rows
        self.rows = rows
        self.errors = errors
        self.duration_s = duration_s
        self.repeats = repeats
        self.gone = gone

    def __len__(self) -> int:
        return len(self.resolved)

    def to_list(self) -> list[dict]:
        res = self.resolved
        good = self.good_rows
        rows = self.rows
        errs = self.errors
        durs = self.duration_s
        rep = self.repeats
        gone = self.gone
        return [
            {
                "index": i,
                "resolved": r,
                "good_rows": good[i],
                "rows": rows[i],
                "errors": errs.get(i, []),
                "duration_s": durs.get(i),
                "state": "gone" if (gone is not None and gone[i]) else ("resolved" if r == rep else ("partial" if r else "missed")),
            }
            for i, r in enumerate(res)
        ]

    def unresolved_summary(self, cap: int) -> tuple[int, list[dict]]:
        res = self.resolved
        good = self.good_rows
        rows = self.rows
        errs = self.errors
        durs = self.duration_s
        rep = self.repeats
        gone = self.gone
        total = 0
        top: list[dict] = []
        for i, r in enumerate(res):
            if gone is not None and gone[i]:
                continue
            if r != rep:
                total += 1
                if len(top) < cap:
                    top.append({
                        "index": i,
                        "resolved": r,
                        "good_rows": good[i],
                        "rows": rows[i],
                        "errors": errs.get(i, []),
                        "duration_s": durs.get(i),
                        "state": "partial" if r else "missed",
                    })
        return total, top

    def format_json(self, pad: str, compact_encode) -> str:
        nxt = pad + "  "
        res = self.resolved
        good = self.good_rows
        rows = self.rows
        errs = self.errors
        durs = self.duration_s
        rep = self.repeats
        gone = self.gone
        has_errs = bool(errs)
        has_durs = bool(durs)
        if not has_errs and not has_durs and gone is None:
            lines = [
                f'{nxt}{{"index":{i},"resolved":{r},"good_rows":{good[i]},"rows":{rows[i]},"errors":[],"duration_s":null,"state":"{"resolved" if r == rep else ("partial" if r else "missed")}"}}'
                for i, r in enumerate(res)
            ]
        else:
            lines = []
            append = lines.append
            for i, r in enumerate(res):
                st = "gone" if (gone is not None and gone[i]) else ("resolved" if r == rep else ("partial" if r else "missed"))
                es = compact_encode(errs[i]) if (has_errs and i in errs) else "[]"
                ds = compact_encode(durs[i]) if (has_durs and i in durs) else "null"
                append(
                    f'{nxt}{{"index":{i},"resolved":{r},"good_rows":{good[i]},"rows":{rows[i]},"errors":{es},"duration_s":{ds},"state":"{st}"}}'
                )
        return "[\n" + ",\n".join(lines) + f"\n{pad}]"

    def equals_list(self, theirs) -> bool:
        if not isinstance(theirs, list) or len(theirs) != len(self.resolved):
            return False
        res = self.resolved
        good = self.good_rows
        rows = self.rows
        errs = self.errors
        durs = self.duration_s
        rep = self.repeats
        gone = self.gone
        for i, t in enumerate(theirs):
            if type(t) is not dict:
                return False
            r = res[i]
            st = "gone" if (gone is not None and gone[i]) else ("resolved" if r == rep else ("partial" if r else "missed"))
            ti = t.get("index")
            tr = t.get("resolved")
            tg = t.get("good_rows")
            trw = t.get("rows")
            if (
                ti != i or type(ti) is not int
                or tr != r or type(tr) is not int
                or tg != good[i] or type(tg) is not int
                or trw != rows[i] or type(trw) is not int
                or t.get("state") != st
            ):
                return False
            te = t.get("errors")
            me = errs.get(i)
            if me is None:
                if te != []:
                    return False
            elif te != me:
                return False
            td = t.get("duration_s")
            md = durs.get(i)
            if md is None:
                if td is not None:
                    return False
            elif type(td) is not type(md) or td != md:
                if canonical_json(td) != canonical_json(md):
                    return False
        return True

    def verify_hash(self) -> str:
        """Streaming SHA-256 of canonical per-input fields for O(1)-RAM sidecar verification."""
        h = hashlib.sha256()
        res = self.resolved
        good = self.good_rows
        rows = self.rows
        errs = self.errors
        durs = self.duration_s
        rep = self.repeats
        gone = self.gone
        has_errs = bool(errs)
        has_durs = bool(durs)
        canon = canonical_json
        buf: list[str] = []
        append = buf.append
        if not has_errs and not has_durs and gone is None:
            for i, r in enumerate(res):
                st = "resolved" if r == rep else ("partial" if r else "missed")
                append(f"{i}\t{r}\t{good[i]}\t{rows[i]}\t{st}\t[]\tnull\n")
                if len(buf) >= 4096:
                    h.update("".join(buf).encode("utf-8"))
                    buf.clear()
        else:
            for i, r in enumerate(res):
                st = "gone" if (gone is not None and gone[i]) else ("resolved" if r == rep else ("partial" if r else "missed"))
                es = canon(errs[i]) if (has_errs and i in errs) else "[]"
                ds = canon(durs[i]) if (has_durs and i in durs) else "null"
                append(f"{i}\t{r}\t{good[i]}\t{rows[i]}\t{st}\t{es}\t{ds}\n")
                if len(buf) >= 4096:
                    h.update("".join(buf).encode("utf-8"))
                    buf.clear()
        if buf:
            h.update("".join(buf).encode("utf-8"))
        return "sha256:" + h.hexdigest()


def _ratio(num: float, den: float) -> dict:
    return {"value": round(num / den, 6) if den else None, "numerator": num, "denominator": den, "n": den}


def _fast_link_norm(s: str) -> str:
    if s.isascii():
        if "  " not in s and "\t" not in s and "\n" not in s and "\r" not in s:
            return s.strip().lower()
        return " ".join(s.lower().split())
    return " ".join(s.casefold().split())


_FO_EMPTY_WORDS = frozenset(("null", "none", "n/a", "na", "nan", "undefined", "-"))
_FO_TRUE = object()
_FO_FALSE = object()
_FO_NAN = object()
_FO_NEG0 = object()
_FO_FLOAT = object()
_FO_JSON = object()
_EPOCH_ORDINAL = 719163
_MAX_UNBOXED_INT_TEXT = (1 << 62) - 1


def _fo_empty(v) -> bool:
    """Exact equivalent of falseok.data._empty(v) without per-row dict overhead."""
    if v is None:
        return True
    tv = type(v)
    if tv is str:
        s = v.strip()
        return not s or (s.lower() if s.isascii() else s.lower()) in _FO_EMPTY_WORDS
    if tv is int or tv is bool:
        return False
    if tv is float:
        return v != v
    if tv is list or tv is dict or isinstance(v, (list, dict, tuple, set)):
        return not v
    return False


def _fo_row_hash(vals: list) -> int:
    """Type-safe hash of a row's mapped field values matching falseok.data._row_key JSON equality."""
    # Fast path: most rows only contain str, int, None
    for v in vals:
        tv = type(v)
        if tv is not str and tv is not int and v is not None:
            out = []
            for x in vals:
                tx = type(x)
                if tx is str or tx is int or x is None:
                    out.append(x)
                elif tx is bool:
                    out.append(_FO_TRUE if x else _FO_FALSE)
                elif tx is float:
                    if x != x:
                        out.append(_FO_NAN)
                    elif x == 0.0 and math.copysign(1.0, x) < 0:
                        out.append(_FO_NEG0)
                    else:
                        out.append((_FO_FLOAT, x))
                else:
                    out.append((_FO_JSON, canonical_json(x)))
            return hash(tuple(out))
    return hash(tuple(vals))


class _FieldCodec:
    """Single-cache compiled per-field checker + canonical code interner shared across all scrapers.

    Codes:
      0 = missing / filler (as defined by fields.is_filler)
      1 = not comparable (non-filler value that fails to parse for typed fields)
      >= 2 = interned canonical value ID
      < 0 = unboxed canonical value (date: -(epoch_ms + 1); text: -(non_neg_int + 1))
    """

    def __init__(self, spec, is_key: bool, cache_limit: int = 65_536, fo_search=None, fo_skip_digits: bool = False):
        self.spec = spec
        self.type = spec.type
        self.money = spec.type == "money"
        self.is_key = is_key
        self.exact_id_eq = spec.type in ("text", "enum", "regex", "url", "bool")
        self._name_cf = spec.name.lower() if spec.name.isascii() else spec.name.casefold()
        self._name_is_digit = self._name_cf.isdigit()
        self.unboxed_date = spec.type == "date" and not is_key
        self.unboxed_int_text = spec.type == "text" and not is_key and not self._name_is_digit
        self._fo_search = fo_search
        self._fo_skip_digits = fo_skip_digits
        self._min = spec.min
        self._max = spec.max
        self._nonzero = spec.nonzero
        self._enum_set = frozenset(v.casefold() for v in spec.values or []) if spec.type == "enum" else None
        self._pat_rx = re.compile(spec.pattern) if spec.type == "regex" and spec.pattern else None
        self._cache_limit = cache_limit
        self.str_cache: dict[str, tuple[bool, str, int, bool]] = {}
        self.int_cache: dict[int, tuple[bool, str, int]] = {}
        self._intern: dict = {}
        self._next_id = 2
        self._table: list = []

    def _intern_val(self, key) -> int:
        cid = self._intern.get(key)
        if cid is not None:
            return cid
        cid = self._next_id
        self._next_id = cid + 1
        self._intern[key] = cid
        if not self.exact_id_eq:
            self._table.append(key)
        return cid

    def encode_canon(self, value) -> int:
        """Canonical code for agree.compare() semantics (uses is_filler, NOT field-name check)."""
        t = self.type
        money = self.money
        if is_filler(value, money):
            return 0
        if t == "document":
            return self._intern_val(value if type(value) is str else str(value))
        if t == "text" or t == "enum" or t == "regex":
            tv = type(value)
            if self.unboxed_int_text:
                if tv is int and 0 <= value <= _MAX_UNBOXED_INT_TEXT:
                    return -(value + 1)
                if tv is str:
                    st = value.strip()
                    if st and st.isascii() and len(st) <= 18 and st[0] in "0123456789" and (len(st) == 1 or st[0] != "0") and st.isdigit():
                        return -(int(st) + 1)
            if tv is str:
                return self._intern_val(_agree.norm_text(value))
            if tv is dict or tv is list or isinstance(value, (dict, list)):
                return self._intern_val(("J", _JSON_SORTED_ENCODE(value)))
            return self._intern_val(_agree.norm_text(value))
        if t == "date":
            if self.unboxed_date and type(value) is int:
                if 0 < value < 4_200_000_000:
                    return -(value * 1000 + 1)
                if 100_000_000_000 < value < 4_200_000_000_000:
                    return -(value + 1)
                return 1
            d = parse_date_compact(value)
            if d is None:
                return 1
            return self._intern_val(d)
        if t == "number" or money:
            n = parse_number(value)
            if n is None:
                return 1
            cur = currency_of(value) if money else None
            return self._intern_val((n, cur))
        if t == "url":
            u = norm_url(value)
            if u is None:
                return 1
            return self._intern_val(u)
        if t == "bool":
            b = _agree._bool(value)
            if b is None:
                return 1
            return 3 if b else 2
        return self._intern_val(_agree.norm_text(value))

    def eval_str_miss(self, s: str) -> tuple[bool, str, int, bool]:
        t = self.type
        money = self.money
        fo_search = self._fo_search
        if fo_search is not None and s:
            if self._fo_skip_digits and s[0] in "0123456789" and s.isdigit():
                fo_hit = False
            else:
                fo_hit = fo_search(s) is not None
        else:
            fo_hit = False
        st = s.strip()
        if not st:
            res = (False, "filler", 0, fo_hit)
        else:
            sl = st.lower() if st.isascii() else st.casefold()
            ls = len(sl)
            filler = (
                (ls <= _MAX_FILLER_LEN and sl in FILLER)
                or (
                    (sl[0] in "{$%[" or (sl[0] == "l" and sl.startswith("lorem ipsum")))
                    and PLACEHOLDER_RE.fullmatch(sl) is not None
                )
            )
            if filler:
                res = (False, "filler", 0, fo_hit)
            else:
                # Non-filler for agree.compare(); check if it equals field name for fields.check()
                if sl == self._name_cf:
                    ok, reason = False, "filler"
                elif t == "text" or t == "document":
                    ok, reason = True, "ok"
                elif t == "enum":
                    ok, reason = (True, "ok") if sl in self._enum_set else (False, "type")
                elif t == "number" or money:
                    n = parse_number(s)
                    if n is None:
                        ok, reason = False, "type"
                    elif self._nonzero and n == 0.0:
                        ok, reason = False, "nonzero"
                    elif (self._min is None or n >= self._min) and (self._max is None or n <= self._max):
                        ok, reason = True, "ok"
                    else:
                        ok, reason = False, "type"
                elif t == "url":
                    ok, reason = (True, "ok") if is_url(s) else (False, "type")
                elif t == "date":
                    ok, reason = (True, "ok") if parse_date(s) is not None else (False, "type")
                elif t == "bool":
                    ok, reason = (True, "ok") if sl in _BOOL_STRS else (False, "type")
                elif t == "regex":
                    ok, reason = (True, "ok") if (self._pat_rx is not None and self._pat_rx.fullmatch(s) is not None) else (False, "type")
                else:
                    ok, reason = False, "type"

                if self.is_key:
                    code = 0
                elif t == "document":
                    code = self._intern_val(s)
                elif t == "text" or t == "enum" or t == "regex":
                    if (
                        self.unboxed_int_text
                        and ls <= 18
                        and sl[0] in "0123456789"
                        and (ls == 1 or sl[0] != "0")
                        and st.isascii()
                        and sl.isdigit()
                    ):
                        code = -(int(sl) + 1)
                    else:
                        norm = (" ".join(sl.split()) if st.isascii() else _agree.norm_text(s))
                        code = self._intern_val(norm)
                elif t == "date":
                    d = parse_date_compact(s)
                    code = 1 if d is None else self._intern_val(d)
                elif t == "number" or money:
                    n = parse_number(s)
                    if n is None:
                        code = 1
                    else:
                        cur = currency_of(s) if money else None
                        code = self._intern_val((n, cur))
                elif t == "url":
                    u = norm_url(s)
                    code = 1 if u is None else self._intern_val(u)
                elif t == "bool":
                    b = _agree._bool(s)
                    code = 1 if b is None else (3 if b else 2)
                else:
                    code = self._intern_val(_agree.norm_text(s))
                res = (ok, reason, code, fo_hit)
        if len(self.str_cache) >= self._cache_limit:
            self.str_cache.clear()
        self.str_cache[s] = res
        return res

    def eval_int_miss(self, v: int) -> tuple[bool, str, int]:
        t = self.type
        money = self.money
        if t == "date":
            if 0 < v < 4_200_000_000:
                return (True, "ok", 0 if self.is_key else -(v * 1000 + 1))
            if 100_000_000_000 < v < 4_200_000_000_000:
                return (True, "ok", 0 if self.is_key else -(v + 1))
            return (False, "type", 1 if not self.is_key else 0)
        if t == "text":
            if self.unboxed_int_text and 0 <= v <= _MAX_UNBOXED_INT_TEXT:
                return (True, "ok", -(v + 1))
            res = (True, "ok", 0 if self.is_key else self._intern_val(str(v)))
        elif t == "number" or money:
            try:
                vf = float(v)
            except OverflowError:
                res = (False, "type", 1 if not self.is_key else 0)
            else:
                if math.isfinite(vf):
                    code = 0 if self.is_key else self._intern_val((vf, None))
                    if self._nonzero and vf == 0.0:
                        res = (False, "nonzero", code)
                    elif (self._min is None or vf >= self._min) and (self._max is None or vf <= self._max):
                        res = (True, "ok", code)
                    else:
                        res = (False, "type", code)
                else:
                    res = (False, "type", 1 if not self.is_key else 0)
        elif t == "bool":
            if v == 0 or v == 1:
                res = (True, "ok", 0 if self.is_key else (3 if v == 1 else 2))
            else:
                res = (False, "type", 1 if not self.is_key else 0)
        elif t == "enum":
            sv = str(v)
            ok = sv in self._enum_set
            code = 0 if self.is_key else self._intern_val(sv)
            res = (True, "ok", code) if ok else (False, "type", code)
        elif t == "regex":
            sv = str(v)
            ok = self._pat_rx is not None and self._pat_rx.fullmatch(sv) is not None
            code = 0 if self.is_key else self._intern_val(sv)
            res = (True, "ok", code) if ok else (False, "type", code)
        else:
            res = (False, "type", 1 if not self.is_key else 0)
        if len(self.int_cache) >= self._cache_limit:
            self.int_cache.clear()
        self.int_cache[v] = res
        return res

    def eval_other(self, value) -> tuple[bool, str, int]:
        ok, reason = field_check(value, self.spec)
        code = 0 if self.is_key else self.encode_canon(value)
        return ok, reason, code

    def compare_codes(self, ca: int, cb: int) -> str:
        """Compare two canonical codes (>= 2, < 0 unboxed, or 0/1) with exact agree.compare() semantics."""
        if ca == 0:
            return _BOTH_MISSING if cb == 0 else _ONE_MISSING
        if cb == 0:
            return _ONE_MISSING
        if ca == 1 or cb == 1:
            return _NOT_COMPARABLE
        if ca == cb:
            return _EQUAL
        if self.exact_id_eq:
            return _DIFFER
        if self.type == "document":
            from .page import DOCUMENT_SIMILARITY, ngram_jaccard
            return _EQUAL if ngram_jaccard(self._table[ca - 2], self._table[cb - 2]) >= DOCUMENT_SIMILARITY else _DIFFER
        if self.type == "date":
            if ca < 0:
                msa = -ca - 1
                if cb < 0:
                    msb = -cb - 1
                    return _EQUAL if abs(msa - msb) <= _agree.DATE_TOLERANCE_S * 1000 else _DIFFER
                tsb, dob, db = self._table[cb - 2]
                if db:
                    return _EQUAL if (msa // 86_400_000 + _EPOCH_ORDINAL) == dob else _DIFFER
                return _EQUAL if abs(msa * 1000 - tsb) <= _agree.DATE_TOLERANCE_S * 1_000_000 else _DIFFER
            if cb < 0:
                msb = -cb - 1
                tsa, doa, da = self._table[ca - 2]
                if da:
                    return _EQUAL if doa == (msb // 86_400_000 + _EPOCH_ORDINAL) else _DIFFER
                return _EQUAL if abs(tsa - msb * 1000) <= _agree.DATE_TOLERANCE_S * 1_000_000 else _DIFFER
            tsa, doa, da = self._table[ca - 2]
            tsb, dob, db = self._table[cb - 2]
            if da or db:
                return _EQUAL if doa == dob else _DIFFER
            return _EQUAL if abs(tsa - tsb) <= _agree.DATE_TOLERANCE_S * 1_000_000 else _DIFFER
        na, cura = self._table[ca - 2]
        nb, curb = self._table[cb - 2]
        if self.money:
            if (cura is None) != (curb is None):
                return _NOT_COMPARABLE
            if cura != curb:
                return _DIFFER
        return _EQUAL if _agree._num_equal(na, nb) else _DIFFER


class _RunBuffer:
    """Per-run state for constant_value, repeated_title, weak_title, and streaming falseok_data; freed when run ends."""

    __slots__ = (
        "run_idx", "scraper", "count", "track_falseok", "fo_nonempty_mask",
        "fo_seen_hashes", "fo_hash_dupes", "fo_block_hits", "fo_block_example",
        "const_counts", "const_rows",
        "title_inputs", "title_rows", "title_first_sig", "title_distinct", "weak_title_hits",
    )

    def __init__(self, run_idx: int, scraper: str, n_const_fields: int, track_title: bool, track_falseok: bool):
        self.run_idx = run_idx
        self.scraper = scraper
        self.count = 0
        self.track_falseok = track_falseok
        self.fo_nonempty_mask = 0
        self.fo_seen_hashes: set[int] | None = set() if track_falseok else None
        self.fo_hash_dupes = 0
        self.fo_block_hits = 0
        self.fo_block_example: tuple[str, str] | None = None
        self.const_counts: list[dict[str, int]] = [{} for _ in range(n_const_fields)]
        self.const_rows: list[dict[str, list[int]]] = [{} for _ in range(n_const_fields)]
        self.title_inputs: dict[str, set[int]] | None = {} if track_title else None
        self.title_rows: dict[str, list[int]] | None = {} if track_title else None
        self.title_first_sig: dict[str, tuple] | None = {} if track_title else None
        self.title_distinct: set[str] | None = set() if track_title else None
        self.weak_title_hits: dict[str, list[tuple[int, int | None, str]]] | None = None


class _ScraperState:
    """Compact columnar state for one scraper across all its repeats."""

    def __init__(self, spec, field_names: list[str], field_specs: list, key_idx: int):
        self.spec = spec
        self.name = spec.name
        self.n_fields = len(field_names)
        # Flat string keys avoid Python lambda overhead on every row
        if spec.input_field and "." not in spec.input_field:
            self.flat_input_key: str | None = spec.input_field
            self.input_extractor = None
        else:
            self.flat_input_key = None
            self.input_extractor = compile_path(spec.input_field) if spec.input_field else None
        self.flat_field_keys: list[str | None] = []
        self.field_extractors: list = []
        for f in field_names:
            p = spec.field_path(f)
            if p and "." not in p:
                self.flat_field_keys.append(p)
                self.field_extractors.append(None)
            else:
                self.flat_field_keys.append(None)
                self.field_extractors.append(compile_path(p))
        self.all_flat = all(k is not None for k in self.flat_field_keys)
        # raw key -> bits of the fields read straight from it (a weak hit's own field is not "other data")
        self.flat_key_bits: dict[str, int] = {}
        for j, k in enumerate(self.flat_field_keys):
            if k is not None:
                self.flat_key_bits[k] = self.flat_key_bits.get(k, 0) | (1 << j)
        self.title_raw_keys = set(TITLE_LIKE)
        for f in TITLE_LIKE:
            if f in field_names:
                p = spec.field_path(f)
                if p and "." not in p:
                    self.title_raw_keys.add(p)
        inp_f = spec.input_field
        self.input_copied_indices = tuple(
            j for j, f in enumerate(field_names)
            if j != key_idx
            and (not inp_f or (f != inp_f and spec.field_path(f) != inp_f))
        )
        self.row_count = 0
        self.global_idx = array("I")
        self.run_arr = array("i")
        self.rep_arr = array("H")
        self.inp_arr = array("i")
        self.key_arr = array("i")
        self.mask_arr = array("Q") if self.n_fields <= 64 else []
        self.filler_mask_arr = array("Q") if self.n_fields <= 64 else []
        self.nm_fail_mask_arr = array("Q") if self.n_fields <= 64 else []
        self.err_arr = bytearray()
        self.dup_arr = bytearray()
        self.gone_matched_arr = bytearray()
        self.throttled_429_rows = 0
        self.codes: list[array | None] = [
            None if j == key_idx else (array("q") if field_specs[j].type in ("date", "text") else array("I"))
            for j in range(self.n_fields)
        ]
        self.fake_map: dict[int, list[str]] = {}
        self.const_cands: dict[tuple[str, str], list[int]] = {}   # (field, value) seen on > 30% of one run's rows -> row indices, judged across inputs later
        self.unlinked_examples: list[str] = []
        # row -> the other inputs a list `input_field` names (first one is in inp_arr); credited in coverage only
        self.extra_inps: dict[int, tuple[int, ...]] = {}
        self.field_failures: list[Counter] = [Counter() for _ in range(self.n_fields)]
        self.field_valid_counts: list[int] = [0] * self.n_fields
        self.per_in_errors: dict[int, list[str]] = {}
        self.row_latencies: list[float] = []
        self.falseok_issues: dict[int, list] = {}
        self.good_arr: bytearray = bytearray()
        self.chosen_arr: array | None = None
        self.chosen_map: dict[int, int] | None = None
        self.chosen_count: int = 0
        self.match_idx: dict[int, int] = {}
        self.match_arr: array | None = None
        self.match_count: int = 0
        self.rep_match_counts: list[int] = []

    def extract_field(self, raw: dict, j: int):
        fk = self.flat_field_keys[j]
        if fk is not None:
            return raw.get(fk)
        return self.field_extractors[j](raw)

    def add_fake(self, local_idx: int, reason: str) -> None:
        lst = self.fake_map.get(local_idx)
        if lst is None:
            self.fake_map[local_idx] = [reason]
        else:
            lst.append(reason)


def _scan_block_text_nested(val, check_block, block_cache_get, rich: bool, weak: str | None, start_depth: int = 1):
    """Fallback DFS scan for nested dict/list values inside raw (depth start_depth..MAX_SCAN_DEPTH).

    Scans everything (a strong hit counts only when the row has no rich text): returns (first strong, rich, weak)."""
    strong = None
    rich_len = blocks.RICH_TEXT
    scan_all = blocks.SCAN_ALL
    scan_head = blocks.SCAN_HEAD
    stack = [(val, start_depth)]
    while stack:
        cur, depth = stack.pop()
        tc = type(cur)
        if tc is str:
            ls = len(cur)
            if ls >= 3:
                c0 = cur[0]
                if c0 not in " \t\r\n{[<" and ls != 3 and cur.isdigit():
                    if not rich and ls >= rich_len:
                        rich = True
                    continue
                key = cur if (ls <= scan_all or c0 in " \t\r\n{[<") else (True, cur[:scan_head])
                h = block_cache_get(key, _MISSING_SENTINEL)
                if h is _MISSING_SENTINEL:
                    h = check_block(cur)
                if h is None:
                    if not rich and ls >= rich_len and not is_url(cur):
                        rich = True
                elif h[0] == "strong":
                    if strong is None:
                        strong = h[1]
                elif weak is None:
                    weak = h[1]
        elif depth < MAX_SCAN_DEPTH:
            if tc is dict or isinstance(cur, dict):
                vals = list(cur.values())
                for sub in reversed(vals):
                    if type(sub) is str or isinstance(sub, (str, dict, list)):
                        stack.append((sub, depth + 1))
            elif tc is list or isinstance(cur, list):
                for sub in reversed(cur):
                    if type(sub) is str or isinstance(sub, (str, dict, list)):
                        stack.append((sub, depth + 1))
        elif isinstance(cur, str):
            h = check_block(cur)
            if h is None:
                if not rich and len(cur) >= rich_len and not is_url(cur):
                    rich = True
            elif h[0] == "strong":
                if strong is None:
                    strong = h[1]
            elif weak is None:
                weak = h[1]
    return strong, rich, weak


def _iter_jsonl_gz_batches(path: Path, *, skip_row_hash: bool = False):
    """Stream-parse rows.jsonl.gz in chunks (yielding (base_gidx, batch)) while hashing raw bytes and per-run canonical rows."""
    file_hash = hashlib.sha256()
    run_hashes: dict[int, hashlib._Hash] = {}
    run_counts: dict[int, int] = {}
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    gidx = 0
    canon = canonical_json

    if _orjson is not None:
        orjson_loads = _orjson.loads
        buf_b = b""
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                file_hash.update(chunk)
                buf_b += dec.decompress(chunk)
                if b"\n" not in buf_b:
                    continue
                lines_b = buf_b.split(b"\n")
                buf_b = lines_b.pop()
                batch = []
                b_app = batch.append
                base_g = gidx
                for line in lines_b:
                    if not line:
                        continue
                    r = orjson_loads(line)
                    rn = r["run"]
                    if skip_row_hash:
                        run_counts[rn] = run_counts.get(rn, 0) + 1
                    else:
                        h = run_hashes.get(rn)
                        if h is None:
                            h = hashlib.sha256()
                            h.update(b"[")
                            run_hashes[rn] = h
                            run_counts[rn] = 1
                        else:
                            h.update(b",")
                            run_counts[rn] += 1
                        h.update(canon(r["row"]).encode("utf-8"))
                    b_app(r)
                    gidx += 1
                if batch:
                    yield base_g, batch
            buf_b += dec.flush()
            if buf_b:
                batch = []
                b_app = batch.append
                base_g = gidx
                for line in buf_b.split(b"\n"):
                    if not line:
                        continue
                    r = orjson_loads(line)
                    rn = r["run"]
                    if skip_row_hash:
                        run_counts[rn] = run_counts.get(rn, 0) + 1
                    else:
                        h = run_hashes.get(rn)
                        if h is None:
                            h = hashlib.sha256()
                            h.update(b"[")
                            run_hashes[rn] = h
                            run_counts[rn] = 1
                        else:
                            h.update(b",")
                            run_counts[rn] += 1
                        h.update(canon(r["row"]).encode("utf-8"))
                    b_app(r)
                    gidx += 1
                if batch:
                    yield base_g, batch
    else:
        utf8_dec = codecs.getincrementaldecoder("utf-8")()
        buf = ""
        scan_once = _SCAN_ONCE
        raw_decode = _RAW_DECODE
        c_enc = _C_CANON_ENCODER
        run_bufs: dict[int, list[str]] = {}
        run_started: set[int] = set()
        last_rn = -1
        last_rb: list[str] | None = None
        last_rb_app = None

        def _flush_all_hash_bufs() -> None:
            for rn_k, rb in run_bufs.items():
                if not rb:
                    continue
                h = run_hashes[rn_k]
                if rn_k in run_started:
                    h.update(("," + ",".join(rb)).encode("utf-8"))
                else:
                    run_started.add(rn_k)
                    h.update(("[" + ",".join(rb)).encode("utf-8"))
                rb.clear()

        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                file_hash.update(chunk)
                text = utf8_dec.decode(dec.decompress(chunk), False)
                if not text:
                    continue
                buf += text
                if "\n" not in buf:
                    continue
                lines = buf.split("\n")
                buf = lines.pop()
                batch = []
                b_app = batch.append
                base_g = gidx
                if skip_row_hash:
                    for line in lines:
                        if not line:
                            continue
                        try:
                            r = scan_once(line, 0)[0]
                        except StopIteration:
                            r = raw_decode(line, 0)[0]
                        rn = r["run"]
                        run_counts[rn] = run_counts.get(rn, 0) + 1
                        b_app(r)
                        gidx += 1
                else:
                    for line in lines:
                        if not line:
                            continue
                        try:
                            r = scan_once(line, 0)[0]
                        except StopIteration:
                            r = raw_decode(line, 0)[0]
                        rn = r["run"]
                        if rn != last_rn:
                            rb = run_bufs.get(rn)
                            if rb is None:
                                run_hashes[rn] = hashlib.sha256()
                                rb = []
                                run_bufs[rn] = rb
                                run_counts[rn] = 0
                            last_rn = rn
                            last_rb = rb
                            last_rb_app = rb.append
                        run_counts[rn] += 1
                        row_obj = r["row"]
                        if c_enc is not None:
                            try:
                                last_rb_app("".join(c_enc(row_obj, 0)))
                            except ValueError:
                                last_rb_app(canon(row_obj))
                        else:
                            last_rb_app(canon(row_obj))
                        b_app(r)
                        gidx += 1
                    _flush_all_hash_bufs()
                if batch:
                    yield base_g, batch
            tail = utf8_dec.decode(dec.flush(), True)
            if tail:
                buf += tail
            if buf:
                batch = []
                b_app = batch.append
                base_g = gidx
                for line in buf.split("\n"):
                    if not line:
                        continue
                    try:
                        r = scan_once(line, 0)[0]
                    except StopIteration:
                        r = raw_decode(line, 0)[0]
                    rn = r["run"]
                    if skip_row_hash:
                        run_counts[rn] = run_counts.get(rn, 0) + 1
                    else:
                        if rn != last_rn:
                            rb = run_bufs.get(rn)
                            if rb is None:
                                run_hashes[rn] = hashlib.sha256()
                                rb = []
                                run_bufs[rn] = rb
                                run_counts[rn] = 0
                            last_rn = rn
                            last_rb = rb
                            last_rb_app = rb.append
                        run_counts[rn] += 1
                        row_obj = r["row"]
                        if c_enc is not None:
                            try:
                                last_rb_app("".join(c_enc(row_obj, 0)))
                            except ValueError:
                                last_rb_app(canon(row_obj))
                        else:
                            last_rb_app(canon(row_obj))
                    b_app(r)
                    gidx += 1
                if not skip_row_hash:
                    _flush_all_hash_bufs()
                if batch:
                    yield base_g, batch

    run_fps = {}
    for rn, h in run_hashes.items():
        h.update(b"]")
        run_fps[rn] = "sha256:" + h.hexdigest()
    return StreamMeta(
        file_fp="sha256:" + file_hash.hexdigest(),
        total_rows=gidx,
        run_fps=run_fps,
        run_counts=run_counts,
    )


def _iter_jsonl_gz_with_meta(path: Path, *, skip_row_hash: bool = False):
    """Row-by-row wrapper around _iter_jsonl_gz_batches for compatibility."""
    gen = _iter_jsonl_gz_batches(path, skip_row_hash=skip_row_hash)
    try:
        while True:
            base_g, batch = next(gen)
            for off, r in enumerate(batch):
                yield base_g + off, r
    except StopIteration as stop:
        return stop.value


def scan_rows_meta(path: Path) -> StreamMeta:
    """Compute file_fp, total_rows, run_fps, run_counts in one streaming pass (no row storage)."""
    gen = _iter_jsonl_gz_batches(path)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        return stop.value


def _fetch_raw_rows_from_gz(path: Path, need_gidx: set[int]) -> dict[int, dict]:
    """Second targeted pass: skip lines without JSON parsing except for the <= ~30 needed row indices."""
    if not need_gidx:
        return {}
    max_needed = max(need_gidx)
    out: dict[int, dict] = {}
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    buf = b""
    gidx = 0
    loads = json.loads

    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            buf += dec.decompress(chunk)
            if b"\n" not in buf:
                continue
            lines = buf.split(b"\n")
            buf = lines.pop()
            for line in lines:
                if not line:
                    continue
                if gidx in need_gidx:
                    r = loads(line)
                    raw = r["row"]
                    out[gidx] = raw if isinstance(raw, dict) else {"_value": raw}
                    if len(out) == len(need_gidx):
                        return out
                if gidx >= max_needed:
                    return out
                gidx += 1
        buf += dec.flush()
        if buf:
            for line in buf.split(b"\n"):
                if not line:
                    continue
                if gidx in need_gidx:
                    r = loads(line)
                    raw = r["row"]
                    out[gidx] = raw if isinstance(raw, dict) else {"_value": raw}
                    if len(out) == len(need_gidx):
                        return out
                if gidx >= max_needed:
                    return out
                gidx += 1
    return out


class _TopK:
    """Maintain the K smallest items by sort key `sk` without sorting all N."""

    __slots__ = ("k", "items")

    def __init__(self, k: int = _EXAMPLES):
        self.k = k
        self.items: list = []

    def add(self, sk: str, payload) -> None:
        if len(self.items) < self.k:
            self.items.append((sk, payload))
            if len(self.items) == self.k:
                self.items.sort(key=lambda x: x[0])
        elif sk < self.items[-1][0]:
            self.items[-1] = (sk, payload)
            self.items.sort(key=lambda x: x[0])

    def sorted_payloads(self) -> list:
        if len(self.items) > 1:
            self.items.sort(key=lambda x: x[0])
        return [p for _, p in self.items]


def _gone_eq(val, target) -> bool:
    """Strict equality for gone_when rules: bool never matches int (True != 1, False != 0)."""
    if isinstance(target, bool):
        return isinstance(val, bool) and val is target
    if isinstance(val, bool):
        return False
    return val == target


def _compile_gone_rules(gone_when: list[dict], spec) -> list[tuple[str | None, object, object]]:
    """Precompile (flat_key_or_None, extractor_or_None, target_value) tuples for one scraper."""
    out = []
    for rule in gone_when:
        fld = rule["field"]
        path = spec.map.get(fld, fld)
        if "." not in path:
            out.append((path, None, rule["equals"]))
        else:
            out.append((None, compile_path(path), rule["equals"]))
    return out


def _status_int(raw: dict) -> int | None:
    st = raw.get("status")
    if st is None:
        st = raw.get("status_code")
    if isinstance(st, bool) or st is None:
        return None
    if isinstance(st, int):
        return st
    if isinstance(st, str) and st.isdigit():
        return int(st)
    return None


def _evaluate_core(
    cfg: Config,
    doc: dict,
    row_source,
    *,
    is_path: bool,
    falseok_id: dict,
    block_rx,
    compact_inputs: bool = False,
    known_file_fp: str | None = None,
    known_run_fps: dict[int, str] | None = None,
) -> tuple[dict, StreamMeta | None]:
    from .bench import plan_runs
    from .grade import ORDER, SOLO_GONE_MAX, attach_peer_speed, grade

    try:
        from falseok.data import check_rows as falseok_check_rows
    except Exception:
        falseok_check_rows = None
    has_falseok_data = falseok_check_rows is not None

    formula = cfg.grade.formula if hasattr(cfg, "grade") else 3
    use_f3 = formula != 2
    runs = doc["runs"]
    n_runs = len(runs)
    n_inputs = len(cfg.inputs)
    repeats = cfg.bench.repeats
    is_page_mode = cfg.bench.mode == "page"
    detail = cfg.bench.mode in ("detail", "page")
    gone_when = getattr(cfg.bench, "gone_when", None) or []
    track_gone = use_f3 and (bool(gone_when) or is_page_mode)
    key_name = cfg.bench.key
    field_names = list(cfg.fields)
    field_specs = [cfg.fields[f] for f in field_names]
    n_fields = len(field_names)
    doc_raw_keys_by_scraper: dict[str, set[str]] = {}
    if is_page_mode:
        for s in cfg.scrapers:
            dk = set()
            for fn, sp in cfg.fields.items():
                if sp.type == "document":
                    p = s.field_path(fn)
                    if p and "." not in p:
                        dk.add(p)
            doc_raw_keys_by_scraper[s.name] = dk
    page_raw_rows: dict[str, dict[int, dict]] | None = {s.name: {} for s in cfg.scrapers} if is_page_mode else None
    all_fields_mask = (1 << n_fields) - 1
    key_idx = field_names.index(key_name) if key_name else -1
    key_is_url = key_idx >= 0 and field_specs[key_idx].type == "url"
    describe_pages = cfg.bench.rows_describe_pages
    # [bench] error_rows: (field position, its values); err flag 2 = declared by the config, never good nor fake
    err_rule = tuple((field_names.index(f), tuple(v)) for f, v in cfg.bench.error_rows.items())
    # `key = [a, b, c]`: per scraper, readers of the parts after the first (appended to the key text)
    key_extra_exts = ({s.name: tuple(compile_path(s.field_path(f)) for f in cfg.bench.key_extra) for s in cfg.scrapers}
                      if cfg.bench.key_extra else None)

    fo_search =block_rx.search if (has_falseok_data and block_rx is not None) else None
    fo_skip_digits = (not bool(re.search(r"\\d|[0-9]", block_rx.pattern))) if (fo_search is not None) else False

    codecs_list = [
        _FieldCodec(field_specs[j], j == key_idx, fo_search=fo_search, fo_skip_digits=fo_skip_digits)
        for j in range(n_fields)
    ]
    str_caches = [c.str_cache for c in codecs_list]
    int_caches = [c.int_cache for c in codecs_list]
    str_misses = [c.eval_str_miss for c in codecs_list]
    int_misses = [c.eval_int_miss for c in codecs_list]
    other_evals = [c.eval_other for c in codecs_list]
    unboxed_date_flags = tuple(c.unboxed_date for c in codecs_list)
    unboxed_int_text_flags = tuple(c.unboxed_int_text for c in codecs_list)
    key_is_fast_text = (
        key_idx >= 0
        and field_specs[key_idx].type == "text"
        and not codecs_list[key_idx]._name_is_digit
    )

    text_indices = tuple(j for j, sp in enumerate(field_specs) if sp.type == "text")
    text_is_title = tuple(field_names[j] in TITLE_LIKE for j in text_indices)
    non_key_text_indices = tuple(j for j in text_indices if j != key_idx)
    non_key_text_names = tuple(field_names[j] for j in non_key_text_indices)
    non_key_text_set = frozenset(non_key_text_indices)
    other_non_key_mask = sum(
        1 << j for j, fname in enumerate(field_names) if j != key_idx and fname not in TITLE_LIKE
    )
    other_non_key_text_mask = sum(
        1 << j for j, fname in enumerate(field_names)
        if j != key_idx and fname not in TITLE_LIKE and field_specs[j].type == "text"
    )
    title_field_name = next((f for f in TITLE_FIELDS if f in cfg.fields), None) if detail else None
    title_field_idx = field_names.index(title_field_name) if title_field_name else -1
    other_title_sig_indices = tuple(
        j for j in range(n_fields) if j != key_idx and j != title_field_idx
    ) if title_field_idx >= 0 else ()

    linker = Linker(cfg.inputs)
    linker_find = linker.find
    linker_exact_get = linker.exact.get
    # Reuse inp.value string object directly whenever it is already normalized (saves ~15 MiB on 100k inputs)
    norm_inputs = []
    if detail:
        ni_app = norm_inputs.append
        for inp in cfg.inputs:
            iv = inp.value
            if iv.isascii() and " " not in iv and "\t" not in iv and "\n" not in iv and "\r" not in iv:
                nv = iv.lower()
                ni_app(iv if nv == iv else nv)
            else:
                nv = _fast_link_norm(iv)
                ni_app(iv if nv == iv else nv)
    norm_input_lens = array("I", (len(x) for x in norm_inputs)) if detail else None

    check_block = blocks.make_checker(block_rx, cache_limit=131_072)
    block_cache_get = check_block.cache.get
    rich_len = blocks.RICH_TEXT
    scan_all = blocks.SCAN_ALL
    scan_head = blocks.SCAN_HEAD

    states: dict[str, _ScraperState] = {
        s.name: _ScraperState(s, field_names, field_specs, key_idx) for s in cfg.scrapers
    }
    gone_rules_by_scraper = {
        s.name: _compile_gone_rules(gone_when, s) for s in cfg.scrapers
    } if (track_gone and gone_when) else {}
    key_to_id: dict[str, int] = {}
    id_to_key: list[str] = []

    expected_run_counts: dict[int, int] = {}
    for i, r in enumerate(runs):
        rc = r.get("row_count")
        if isinstance(rc, int) and rc > 0:
            expected_run_counts[i] = rc

    open_runs: dict[tuple[str, int], _RunBuffer] = {}
    flushed_runs: set[tuple[str, int]] = set()
    prev_run_key: tuple[str, int] | None = None

    def flush_run(rk: tuple[str, int]) -> None:
        buf = open_runs.pop(rk, None)
        if buf is None:
            return
        flushed_runs.add(rk)
        st = states[buf.scraper]
        rcount = buf.count
        if buf.weak_title_hits is not None:
            min_share = WEAK_TITLE_SHARE * rcount
            for items in buf.weak_title_hits.values():
                if len(items) >= min_share:
                    distinct_inps = {inp for _, inp, _ in items if inp is not None}
                    if len(distinct_inps) >= REPEATED_TITLE_INPUTS:
                        for li, _, hit_txt in items:
                            st.add_fake(li, f"block_text:{hit_txt[:40]}")
        if rcount >= CONSTANT_MIN_ROWS:
            thresh = CONSTANT_SHARE * rcount
            for ci, fname in enumerate(non_key_text_names):
                cc = buf.const_counts[ci]
                if not cc:
                    continue
                best_val, best_n = max(cc.items(), key=lambda kv: kv[1])
                if best_n > thresh and best_n > 1:
                    # Not marked yet: a value constant inside one input (a hotel name on all its reviews) is
                    # honest; it is judged across inputs once all rows are in (pass 2A).
                    st.const_cands.setdefault((fname, best_val), []).extend(buf.const_rows[ci][best_val])
            if buf.title_inputs is not None:
                reason = f"repeated_title:{title_field_name}"
                trows = buf.title_rows
                tdist = buf.title_distinct
                for t_val, idx_set in buf.title_inputs.items():
                    if len(idx_set) >= REPEATED_TITLE_INPUTS and t_val not in tdist:
                        for li in trows[t_val]:
                            st.add_fake(li, reason)
        if buf.track_falseok and rcount > 0:
            issues = []
            dupes = buf.fo_hash_dupes
            if dupes / rcount > 0.05:
                issues.append({
                    "kind": "duplicates",
                    "field": None,
                    "message": f"{dupes} of {rcount} rows are exact repeats ({dupes / rcount * 100:.0f}%)",
                })
            if buf.fo_block_hits and buf.fo_block_example is not None:
                f_name, ex_val = buf.fo_block_example
                noun = "row contains" if buf.fo_block_hits == 1 else "rows contain"
                issues.append({
                    "kind": "block_text",
                    "field": f_name,
                    "message": f'{buf.fo_block_hits} {noun} block-page text, e.g. {f_name} = "{ex_val}"',
                })
            # A field empty in every row with no earlier run is only a note in falseok >= 0.8.1, never an issue.
            if issues:
                st.falseok_issues[buf.run_idx] = issues[:10]
        # Release per-run buffers immediately
        buf.const_counts.clear()
        buf.const_rows.clear()
        buf.title_inputs = None
        buf.title_rows = None
        buf.title_first_sig = None
        buf.title_distinct = None
        buf.weak_title_hits = None
        buf.fo_seen_hashes = None

    skip_hash = bool(is_path and known_file_fp and known_run_fps is not None)
    meta: StreamMeta | None = None
    batch_gen = _iter_jsonl_gz_batches(row_source, skip_row_hash=skip_hash) if is_path else iter(((0, row_source),))

    is_fake_markup = blocks.is_fake_markup
    is_filler_fn = is_filler
    fo_empty_fn = _fo_empty
    fo_row_hash_fn = _fo_row_hash
    field_range = tuple(range(n_fields))
    text_pairs = tuple(zip(text_indices, text_is_title))
    non_key_text_enum = tuple(enumerate(non_key_text_indices))
    key_bit = (1 << key_idx) if key_idx >= 0 else 0
    _miss = _MISSING_SENTINEL
    err_keys_set = _ERROR_KEYS_SET
    min_rep_seen = 0
    max_rep_seen = -1
    cur_sname = None
    cur_st = None
    cur_rn = -1
    cur_rbuf = None
    # Bound per-scraper references updated only on scraper switch (eliminates millions of attr lookups)
    st_spec = None
    st_all_flat = False
    st_flat_keys = None
    st_field_exts = None
    st_key_exts = None
    st_failures = None
    st_vcounts = None
    st_codes_app = None
    st_title_raw_keys = None
    st_flat_key_bits = None
    st_inp_copied = None
    st_gidx_app = None
    st_run_app = None
    st_rep_app = None
    st_inp_app = None
    st_key_app = None
    st_mask_app = None
    st_fmask_app = None
    st_nmmask_app = None
    st_err_app = None
    st_gone_app = None
    st_gone_rules = None
    st_per_in_errors = None
    st_add_fake = None
    key_to_id_get = key_to_id.get
    id_to_key_app = id_to_key.append
    extra = None

    try:
        while True:
            base_g, batch = next(batch_gen)
            gidx = base_g - 1
            for r in batch:
                gidx += 1
                sname = r["scraper"]
                if sname != cur_sname:
                    st = states.get(sname)
                    if st is None:
                        continue
                    cur_sname = sname
                    cur_st = st
                    cur_rn = -1
                    cur_rbuf = None
                    st_spec = st.spec
                    st_all_flat = st.all_flat
                    st_flat_keys = st.flat_field_keys
                    st_field_exts = st.field_extractors
                    st_key_exts = key_extra_exts[sname] if key_extra_exts is not None else None
                    st_failures = st.field_failures
                    st_vcounts = st.field_valid_counts
                    st_codes_app = [c.append if c is not None else None for c in st.codes]
                    st_title_raw_keys = st.title_raw_keys
                    st_flat_key_bits = st.flat_key_bits
                    st_inp_copied = st.input_copied_indices
                    st_gidx_app = st.global_idx.append
                    st_run_app = st.run_arr.append
                    st_rep_app = st.rep_arr.append
                    st_inp_app = st.inp_arr.append
                    st_key_app = st.key_arr.append
                    st_mask_app = st.mask_arr.append
                    st_fmask_app = st.filler_mask_arr.append
                    st_nmmask_app = st.nm_fail_mask_arr.append
                    st_err_app = st.err_arr.append
                    st_gone_app = st.gone_matched_arr.append
                    st_gone_rules = gone_rules_by_scraper.get(sname)
                    st_per_in_errors = st.per_in_errors
                    st_add_fake = st.add_fake
                else:
                    st = cur_st
                raw_obj = r["row"]
                rn = r["run"]
                rep = r["repeat"]
                if rep < min_rep_seen:
                    min_rep_seen = rep
                if rep > max_rep_seen:
                    max_rep_seen = rep
                inp_idx = r["input_index"]

                is_dict = type(raw_obj) is dict
                if st_spec.input_field and (is_dict or isinstance(raw_obj, dict)):
                    if not st_spec.per_input:
                        fk = st.flat_input_key
                        iv = raw_obj.get(fk) if fk is not None else st.input_extractor(raw_obj)
                        tiv = type(iv)
                        if tiv is list:
                            many = linker.find_many(iv, st_spec.link)
                            inp_idx = many[0] if many else None
                            if len(many) > 1:
                                extra = many
                        elif st_spec.link:
                            inp_idx = linker.find_rule(iv, st_spec.link)[0]
                        elif tiv is str:
                            hit = linker_exact_get(iv)
                            inp_idx = hit if hit is not None else linker_find(iv)[0]
                        elif tiv is int:
                            hit = linker_exact_get(str(iv))
                            inp_idx = hit if hit is not None else linker_find(iv)[0]
                        else:
                            inp_idx = linker_find(iv)[0]
                        if inp_idx is None and iv is not None and len(st.unlinked_examples) < 3:
                            ex = str(iv)[:60]
                            if ex not in st.unlinked_examples:
                                st.unlinked_examples.append(ex)
                    elif 0 <= rn < n_runs and runs[rn].get("input_index") is not None:
                        inp_idx = linker.for_run(raw_obj, st_spec.input_field, runs[rn]["input_index"], st_spec.link)[0]
                        if inp_idx is None and len(st.unlinked_examples) < 3:
                            ex = str(st.input_extractor(raw_obj) if st.input_extractor else raw_obj.get(st.flat_input_key))[:60]
                            if ex not in st.unlinked_examples:
                                st.unlinked_examples.append(ex)
                raw = raw_obj if (is_dict or isinstance(raw_obj, dict)) else {"_value": raw_obj}
                raw_get = raw.get

                if rn != cur_rn:
                    rk = (sname, rn)
                    if prev_run_key is not None and prev_run_key != rk:
                        prev_buf = open_runs.get(prev_run_key)
                        if prev_buf is not None:
                            exp = expected_run_counts.get(prev_buf.run_idx)
                            if exp is not None and prev_buf.count == exp:
                                flush_run(prev_run_key)
                    prev_run_key = rk
                    rbuf = open_runs.get(rk)
                    if rbuf is None:
                        if rk in flushed_runs:
                            flushed_runs.discard(rk)
                        rbuf = _RunBuffer(
                            rn, sname, len(non_key_text_indices),
                            track_title=(title_field_idx >= 0),
                            track_falseok=has_falseok_data,
                        )
                        open_runs[rk] = rbuf
                    cur_rn = rn
                    cur_rbuf = rbuf
                else:
                    rbuf = cur_rbuf
                rbuf.count += 1

                local_idx = st.row_count
                st.row_count = local_idx + 1
                st_gidx_app(gidx)
                st_run_app(rn)
                st_rep_app(rep)
                st_inp_app(-1 if inp_idx is None else inp_idx)
                if extra is not None:
                    st.extra_inps[local_idx] = tuple(extra[1:])
                    extra = None

                # Extract fields positionally (direct C dict.get for flat paths!)
                if st_all_flat:
                    vals = [raw_get(k) for k in st_flat_keys]
                else:
                    vals = [raw_get(st_flat_keys[j]) if st_flat_keys[j] is not None else st_field_exts[j](raw) for j in field_range]

                # Validate & canonicalize with inlined cache, unboxed int/key fast paths, & merged falseok block_text
                mask = 0
                filler_mask = 0
                nm_fail_mask = 0
                row_codes = [0] * n_fields
                fo_plain = True
                fo_row_hit_j = -1
                fast_kstr: str | None = None
                for j in field_range:
                    v = vals[j]
                    if v is None:
                        st_failures[j]["missing"] += 1
                        if j != key_idx:
                            st_codes_app[j](0)
                        continue
                    tv = type(v)
                    if tv is str:
                        if j == key_idx and key_is_fast_text and v and v[0] in "0123456789" and v.isascii() and v.isdigit():
                            mask |= key_bit
                            st_vcounts[j] += 1
                            fast_kstr = v
                            if not fo_skip_digits and fo_search is not None and fo_row_hit_j < 0 and fo_search(v) is not None:
                                fo_row_hit_j = j
                            continue
                        res = str_caches[j].get(v)
                        if res is None:
                            res = str_misses[j](v)
                        if res[3] and fo_row_hit_j < 0:
                            fo_row_hit_j = j
                    elif tv is int:
                        if j == key_idx and key_is_fast_text:
                            mask |= key_bit
                            st_vcounts[j] += 1
                            fast_kstr = str(v)
                            continue
                        if unboxed_date_flags[j]:
                            if 0 < v < 4_200_000_000:
                                mask |= (1 << j)
                                st_vcounts[j] += 1
                                c_val = -(v * 1000 + 1)
                                st_codes_app[j](c_val)
                                row_codes[j] = c_val
                                continue
                            if 100_000_000_000 < v < 4_200_000_000_000:
                                mask |= (1 << j)
                                st_vcounts[j] += 1
                                c_val = -(v + 1)
                                st_codes_app[j](c_val)
                                row_codes[j] = c_val
                                continue
                            st_failures[j]["type"] += 1
                            nm_fail_mask |= (1 << j)
                            st_codes_app[j](1)
                            row_codes[j] = 1
                            continue
                        if unboxed_int_text_flags[j] and 0 <= v <= _MAX_UNBOXED_INT_TEXT:
                            mask |= (1 << j)
                            st_vcounts[j] += 1
                            c_val = -(v + 1)
                            st_codes_app[j](c_val)
                            row_codes[j] = c_val
                            continue
                        res = int_caches[j].get(v)
                        if res is None:
                            res = int_misses[j](v)
                    else:
                        fo_plain = False
                        res = other_evals[j](v)
                    if res[0]:
                        mask |= (1 << j)
                        st_vcounts[j] += 1
                    else:
                        reason_j = res[1]
                        st_failures[j][reason_j] += 1
                        if reason_j == "filler":
                            filler_mask |= (1 << j)
                            nm_fail_mask |= (1 << j)
                        elif reason_j != "missing":
                            nm_fail_mask |= (1 << j)
                    if j != key_idx:
                        c_val = res[2]
                        st_codes_app[j](c_val)
                        row_codes[j] = c_val
                st_mask_app(mask)
                if use_f3:
                    st_fmask_app(filler_mask)
                    st_nmmask_app(nm_fail_mask)
                    st_http = _status_int(raw) if ("status" in raw or "status_code" in raw) else None
                    if st_http == 429:
                        st.throttled_429_rows += 1
                    if track_gone:
                        g_hit = 0
                        if is_page_mode and st_http in (404, 410):
                            g_hit = 1
                        elif st_gone_rules:
                            for g_fk, g_ext, g_eq in st_gone_rules:
                                gv = raw_get(g_fk) if g_fk is not None else g_ext(raw)
                                if _gone_eq(gv, g_eq):
                                    g_hit = 1
                                    break
                        st_gone_app(g_hit)

                # Streaming falseok_data (duplicates, block_text, field_emptied)
                if rbuf.track_falseok:
                    rh = hash(tuple(vals)) if fo_plain else fo_row_hash_fn(vals)
                    fseen = rbuf.fo_seen_hashes
                    if rh in fseen:
                        rbuf.fo_hash_dupes += 1
                    else:
                        fseen.add(rh)
                    if rbuf.fo_nonempty_mask != all_fields_mask:
                        nem = rbuf.fo_nonempty_mask
                        for j in field_range:
                            bit = 1 << j
                            if not (nem & bit):
                                v_fo = vals[j]
                                if v_fo is not None and not fo_empty_fn(v_fo):
                                    nem |= bit
                        rbuf.fo_nonempty_mask = nem
                    if fo_row_hit_j >= 0:
                        rbuf.fo_block_hits += 1
                        if rbuf.fo_block_example is None:
                            rbuf.fo_block_example = (field_names[fo_row_hit_j], vals[fo_row_hit_j][:60])

                # Key interning
                if key_idx >= 0 and (mask & key_bit):
                    if fast_kstr is not None:
                        kstr = fast_kstr
                    else:
                        kv = vals[key_idx]
                        if key_is_url:
                            kstr = norm_url(kv) or (_fast_link_norm(kv) if type(kv) is str else link_norm_text(kv))
                        else:
                            kstr = _fast_link_norm(kv) if type(kv) is str else link_norm_text(kv)
                    if st_key_exts is not None:
                        kstr = kstr + key_suffix([e(raw) for e in st_key_exts])
                    kid = key_to_id_get(kstr)
                    if kid is None:
                        kid = len(id_to_key)
                        key_to_id[kstr] = kid
                        id_to_key_app(kstr)
                    st_key_app(kid)
                else:
                    st_key_app(-1)

                if is_page_mode and inp_idx is not None and 0 <= inp_idx < n_inputs:
                    page_raw_rows[cur_sname][inp_idx] = raw

                # 0) a row the scraper declares an error is an error row, never a block page: decided before the scan
                if raw.keys().isdisjoint(err_keys_set):
                    is_err = False
                else:
                    is_err = False
                    for ek in ERROR_KEYS:
                        ev = raw_get(ek)
                        if ev is not None and not is_filler_fn(ev):
                            is_err = True
                            break
                err_by_rule = None
                if err_rule:
                    for e_j, e_vals in err_rule:
                        if vals[e_j] in e_vals:
                            err_by_rule = f"{field_names[e_j]}: {vals[e_j]}"
                            is_err = True
                            break

                # 1) block_text scan with inlined cache lookup, flat-list fast path & early exit on a strong title hit
                strong = None
                strong_title = None
                weak_other = None
                weak_other_bits = 0
                weak_title = None
                rich = False
                skip_doc_keys = doc_raw_keys_by_scraper.get(cur_sname) if is_page_mode else None
                for rk_name, val in (() if (is_err or describe_pages) else raw.items()):
                    if skip_doc_keys and rk_name in skip_doc_keys:
                        continue
                    tv = type(val)
                    if tv is str:
                        ls = len(val)
                        if ls < 3:
                            continue
                        c0 = val[0]
                        if c0 in "0123456789" and ls != 3 and val.isdigit():
                            if not rich and ls >= rich_len:
                                rich = True
                            continue
                        bkey = val if (ls <= scan_all or c0 in " \t\r\n{[<") else (True, val[:scan_head])
                        h = block_cache_get(bkey, _miss)
                        if h is _miss:
                            h = check_block(val)
                        if h is None:
                            if not rich and ls >= rich_len and not is_url(val):
                                rich = True
                        elif rk_name in st_title_raw_keys or (type(rk_name) is str and rk_name.endswith(_TITLE_SUFFIXES)):
                            if h[0] == "strong":
                                strong_title = h[1]
                                break
                            if weak_title is None:
                                weak_title = h[1]
                        elif h[0] == "strong":
                            if strong is None:
                                strong = h[1]
                        elif weak_other is None:
                            weak_other = h[1]
                            weak_other_bits = st_flat_key_bits.get(rk_name, 0)
                    elif tv is int or val is None or tv is float or tv is bool:
                        continue
                    elif tv is list:
                        for sub in val:
                            ts = type(sub)
                            if ts is str:
                                ls = len(sub)
                                if ls >= 3:
                                    c0 = sub[0]
                                    if c0 in "0123456789" and ls != 3 and sub.isdigit():
                                        if not rich and ls >= rich_len:
                                            rich = True
                                        continue
                                    bkey = sub if (ls <= scan_all or c0 in " \t\r\n{[<") else (True, sub[:scan_head])
                                    h = block_cache_get(bkey, _miss)
                                    if h is _miss:
                                        h = check_block(sub)
                                    if h is None:
                                        if not rich and ls >= rich_len and not is_url(sub):
                                            rich = True
                                    elif h[0] == "strong":
                                        if strong is None:
                                            strong = h[1]
                                    elif weak_other is None:
                                        weak_other = h[1]
                            elif ts is dict or ts is list or isinstance(sub, (dict, list)):
                                s2, rich, weak_other = _scan_block_text_nested(
                                    sub, check_block, block_cache_get, rich, weak_other, start_depth=2
                                )
                                if strong is None:
                                    strong = s2
                    elif tv is dict or isinstance(val, (dict, list)):
                        s2, rich, weak_other = _scan_block_text_nested(val, check_block, block_cache_get, rich, weak_other)
                        if strong is None:
                            strong = s2
                if strong_title is not None:
                    st_add_fake(local_idx, f"block_text:{strong_title[:40]}")
                elif strong is not None and not rich:   # next to real long text elsewhere it is a mention
                    st_add_fake(local_idx, f"block_text:{strong[:40]}")
                elif (weak_other is not None or weak_title is not None) and not rich:
                    hit_txt = weak_other if weak_other is not None else weak_title
                    m_other = mask & ~weak_other_bits if weak_other is not None else mask
                    # a weak hit on a row that holds other data counts only when it repeats across inputs (flush_run)
                    if (m_other & other_non_key_text_mask) or (m_other & other_non_key_mask).bit_count() >= 2:
                        nk = _fast_link_norm(hit_txt)
                        if rbuf.weak_title_hits is None:
                            rbuf.weak_title_hits = {nk: [(local_idx, inp_idx, hit_txt)]}
                        else:
                            rbuf.weak_title_hits.setdefault(nk, []).append((local_idx, inp_idx, hit_txt))
                    else:
                        st_add_fake(local_idx, f"block_text:{hit_txt[:40]}")

                # 2) markup
                for j, is_t in text_pairs:
                    v = vals[j]
                    if type(v) is str and len(v) >= 2 and v[0] in " \t\r\n{[<" and is_fake_markup(v, is_title=is_t, check_block=check_block):
                        st_add_fake(local_idx, f"markup:{field_names[j]}")
                        break

                # 3) input_copied (skip bench.key and scraper.input_field)
                if detail and inp_idx is not None:
                    inp_n = norm_inputs[inp_idx]
                    inp_len = norm_input_lens[inp_idx]
                    inp_c0 = inp_n[0] if inp_len else ""
                    for j in st_inp_copied:
                        if j not in non_key_text_set:
                            continue
                        v = vals[j]
                        if type(v) is str:
                            if v.isascii():
                                lv = len(v)
                                if lv < inp_len:
                                    continue
                                if lv == inp_len and inp_len and v[0] != inp_c0 and v[0].lower() != inp_c0:
                                    continue
                                if lv > inp_len and " " not in v and "\t" not in v and "\n" not in v and "\r" not in v:
                                    continue
                            if _fast_link_norm(v) == inp_n:
                                st_add_fake(local_idx, f"input_copied:{field_names[j]}")
                                break

                # Per-run fake buffers: constant_value & repeated_title (row_codes[j] == 0 iff is_filler!)
                for ci, j in non_key_text_enum:
                    v = vals[j]
                    if type(v) is str and len(v) >= LONG_TEXT and row_codes[j] != 0:
                        nv = _fast_link_norm(v)
                        if len(nv) >= LONG_TEXT:
                            cc = rbuf.const_counts[ci]
                            cc[nv] = cc.get(nv, 0) + 1
                            cr = rbuf.const_rows[ci]
                            lst = cr.get(nv)
                            if lst is None:
                                cr[nv] = [local_idx]
                            else:
                                lst.append(local_idx)

                if rbuf.title_inputs is not None and inp_idx is not None:
                    tv_val = vals[title_field_idx]
                    if type(tv_val) is str and (row_codes[title_field_idx] != 0 if title_field_idx != key_idx else not is_filler_fn(tv_val)):
                        nt = _fast_link_norm(tv_val)
                        sig = tuple(row_codes[j] if (mask & (1 << j)) else 0 for j in other_title_sig_indices)
                        iset = rbuf.title_inputs.get(nt)
                        if iset is None:
                            rbuf.title_inputs[nt] = {inp_idx}
                            rbuf.title_rows[nt] = [local_idx]
                            rbuf.title_first_sig[nt] = sig
                        else:
                            if len(iset) < REPEATED_TITLE_INPUTS:
                                iset.add(inp_idx)
                            if nt not in rbuf.title_distinct and sig != rbuf.title_first_sig[nt]:
                                rbuf.title_distinct.add(nt)
                            rbuf.title_rows[nt].append(local_idx)

                # Row-level latency capture (1 C isdisjoint check on rows without latency keys)
                if not raw.keys().isdisjoint(_LAT_KEYS_SET):
                    lv = raw_get("seconds")
                    if lv is None:
                        lv = raw_get("latency_s")
                    if lv is None:
                        lms = raw_get("latency_ms")
                        if isinstance(lms, (int, float)) and not isinstance(lms, bool):
                            lv = float(lms) / 1000.0
                    if isinstance(lv, (int, float)) and not isinstance(lv, bool):
                        cur_st.row_latencies.append(float(lv))

                # Error row check & capture first <=3 error strings per input (1 C isdisjoint check on clean rows)
                if not is_err:
                    st_err_app(0)
                else:
                    st_err_app(1 if err_by_rule is None else 2)
                    if is_err and inp_idx is not None and 0 <= inp_idx < n_inputs:
                        elst = st_per_in_errors.get(inp_idx)
                        if elst is None or len(elst) < 3:
                            emsg = next((str(raw[k])[:200] for k in ERROR_KEYS if raw_get(k)), err_by_rule or "error row")
                            if elst is None:
                                st_per_in_errors[inp_idx] = [emsg]
                            elif emsg not in elst:
                                elst.append(emsg)
    except StopIteration as stop:
        if is_path:
            meta = stop.value

    if is_path and skip_hash and meta is not None:
        if meta.file_fp == known_file_fp:
            meta.run_fps = dict(known_run_fps)
        else:
            # rows.jsonl.gz changed since report.json was written: compute fresh per-run fingerprints
            meta = scan_rows_meta(row_source)

    for rk in list(open_runs):
        flush_run(rk)

    # Free ingest-only structures immediately
    check_block.cache.clear()
    for c in codecs_list:
        c.str_cache.clear()
        c.int_cache.clear()
    del norm_inputs, norm_input_lens, linker, open_runs, flushed_runs

    need_raw_rows: set[int] = set()
    fake_ex_pending: dict[str, list[tuple[int, int, list[str]]]] = {}

    req_mask = sum(1 << j for j, sp in enumerate(field_specs) if sp.required)
    opt_indices = [j for j, sp in enumerate(field_specs) if not sp.required]
    has_key = key_idx >= 0
    n_things = len(id_to_key) if has_key else n_inputs
    use_flat_match = (
        (has_key or detail)
        and n_things > 0
        and repeats > 0
        and min_rep_seen >= 0
        and max_rep_seen < repeats
        and repeats * n_things <= 10_000_000
    )
    n_slots = repeats * n_things if use_flat_match else 0
    use_flat_ri = (
        n_inputs > 0
        and repeats > 0
        and min_rep_seen >= 0
        and max_rep_seen < repeats
        and repeats * n_inputs <= 10_000_000
    )
    n_ri_slots = repeats * n_inputs if use_flat_ri else 0

    scrapers_out: dict[str, dict] = {}
    compact_inputs_by_scraper: dict[str, CompactInputs] = {}
    # Schema 2 union-oracle for optional fields & list-mode relative yield
    oracle_ri = (array("Q", [0]) * (repeats * n_inputs)) if (detail or not has_key) and n_fields <= 64 else (
        [0] * (repeats * n_inputs) if (detail or not has_key) else None
    )
    oracle_mid_arr = (array("Q", [0]) * n_slots) if (not detail and has_key and use_flat_match and n_fields <= 64) else None
    oracle_mid: dict[int, int] | None = {} if (not detail and has_key and oracle_mid_arr is None) else None
    resolved_ri_by_scraper: dict[str, array] = {}
    good_ri_counts_by_scraper: dict[str, Counter] = {}
    best_good_per_ri: dict[int, int] = {}
    any_scraper_good_input = bytearray(n_inputs) if use_f3 else None
    any_scraper_data_input = bytearray(n_inputs) if use_f3 else None   # some scraper returned a row that is not an error row
    any_scraper_gone_candidate = bytearray(n_inputs) if track_gone else None
    per_scraper_loop_a: dict[str, tuple] = {}

    # Pass 2A: mark hollow, duplicates, good rows, oracle, and gone candidates across all scrapers
    for s in cfg.scrapers:
        st = states[s.name]
        n = st.row_count

        if n >= HOLLOW_MIN_ROWS and not describe_pages:
            mask_arr = st.mask_arr
            mask_counts = Counter(mask_arr)
            pop_counts = [0] * n_fields
            pop_n = 0
            for m_val, cnt in mask_counts.items():
                if m_val.bit_count() >= HOLLOW_MIN_FIELDS:
                    pop_n += cnt
                    for j in field_range:
                        if m_val & (1 << j):
                            pop_counts[j] += cnt
            if pop_n >= max(3, int(0.10 * n)):
                usual = [j for j in field_range if pop_counts[j] >= USUAL_SHARE * pop_n]
            else:
                usual = [j for j in field_range if st.field_valid_counts[j] >= USUAL_SHARE * n]
            u = len(usual)
            if u >= HOLLOW_MIN_FIELDS:
                usual_set = set(usual)
                usual_mask = sum(1 << j for j in usual)
                subtype_min = max(3, int(0.05 * n))
                subtype_mask = sum(
                    1 << j for j in field_range
                    if j not in usual_set and st.field_valid_counts[j] >= subtype_min
                )
                hollow_reasons: dict[int, str] = {}
                for m_val in mask_counts:
                    filled = (m_val & usual_mask).bit_count()
                    if filled * 2 < u:
                        if subtype_mask and (m_val & subtype_mask) and m_val.bit_count() >= HOLLOW_MIN_FIELDS:
                            continue
                        hollow_reasons[m_val] = f"hollow:{filled}/{u}"
                if hollow_reasons:
                    hr_get = hollow_reasons.get
                    add_f = st.add_fake
                    for i, m_i in enumerate(mask_arr):
                        hr = hr_get(m_i)
                        if hr is not None:
                            add_f(i, hr)

        if st.const_cands:
            inp_c = st.inp_arr
            for (fname_c, _val), lis in st.const_cands.items():
                linked_inputs = {inp_c[li] for li in lis if inp_c[li] >= 0}
                # one input only = constant by nature (per-input value); unlinked rows keep the old verdict
                if len(linked_inputs) != 1:
                    for li in lis:
                        st.add_fake(li, f"constant_value:{fname_c}")
            st.const_cands.clear()
        if st.fake_map:
            # A row that declares its own error (blocked, dead, cut by the clock) is honest, not fake: it only
            # counts against coverage. A row that also carries real data (>= HOLLOW_MIN_FIELDS fields) keeps its verdict.
            err_c, mask_c = st.err_arr, st.mask_arr
            for li in [li for li in st.fake_map if err_c[li] == 2 or (err_c[li] and mask_c[li].bit_count() < HOLLOW_MIN_FIELDS)]:
                del st.fake_map[li]

        good_arr = bytearray(n)
        st.good_arr = good_arr
        dup_arr = bytearray(n) if use_f3 else None
        st.dup_arr = dup_arr if dup_arr is not None else bytearray()

        run_arr = st.run_arr
        rep_arr = st.rep_arr
        inp_arr = st.inp_arr
        key_arr = st.key_arr
        mask_arr = st.mask_arr
        err_arr = st.err_arr
        fake_map = st.fake_map
        gone_m_arr = st.gone_matched_arr if track_gone else None

        # Dense per-run duplicate bitmap when small enough (400 KB vs 14 MiB set[int] on HN 100k)
        use_flat_dup = has_key and n_things > 0 and n_runs > 0 and n_runs * n_things <= 10_000_000
        seen_keys_ba = bytearray(n_runs * n_things) if use_flat_dup else None
        seen_keys: set[int] | None = None if use_flat_dup else set()

        covered_ba = bytearray(n_ri_slots) if use_flat_ri else None
        covered: dict[int, set[int]] | None = None if use_flat_ri else defaultdict(set)
        chosen_arr = (array("i", [-1]) * n_ri_slots) if (detail and use_flat_ri) else None
        chosen: dict[int, int] | None = None if (chosen_arr is not None or not detail) else {}
        chosen_count = 0

        if use_flat_match:
            match_arr = array("i", [-1]) * n_slots
            st.match_arr = match_arr
            rep_match_counts = [0] * repeats
            st.rep_match_counts = rep_match_counts
            match_count = 0
            match_idx = None
        else:
            match_arr = None
            rep_match_counts = None
            match_count = 0
            match_idx = st.match_idx

        linked_count = 0
        dup_count = 0
        good_count = 0
        error_rows = 0
        covered_n = 0

        per_in_rows = array("I", [0]) * n_inputs
        per_in_good = array("I", [0]) * n_inputs
        per_in_resolved = array("H", [0]) * n_inputs
        good_ri_counts = Counter() if not detail else None

        extra_get = st.extra_inps.get if st.extra_inps else None
        for i in range(n):
            inp = inp_arr[i]
            ex = extra_get(i) if extra_get is not None else None
            if ex is not None:
                # A list input_field: the row also answers these inputs (counted once as a row, credited per input)
                for e in ex:
                    if e < n_inputs:
                        per_in_rows[e] += 1
                        if track_gone and gone_m_arr[i]:
                            any_scraper_gone_candidate[e] = 1
                        if use_f3 and not err_arr[i]:
                            any_scraper_data_input[e] = 1
            if inp >= 0:
                linked_count += 1
                if inp < n_inputs:
                    per_in_rows[inp] += 1
                    if track_gone and gone_m_arr[i]:
                        any_scraper_gone_candidate[inp] = 1
            if use_f3 and 0 <= inp < n_inputs and not err_arr[i]:
                any_scraper_data_input[inp] = 1
            is_dup = False
            if has_key:
                kid = key_arr[i]
                if kid >= 0:
                    rn_i = run_arr[i]
                    if use_flat_dup and 0 <= rn_i < n_runs:
                        dslot = rn_i * n_things + kid
                        if seen_keys_ba[dslot]:
                            is_dup = True
                            dup_count += 1
                        else:
                            seen_keys_ba[dslot] = 1
                    else:
                        if seen_keys is None:
                            seen_keys = set()
                        rk_int = (rn_i << 32) | kid
                        if rk_int in seen_keys:
                            is_dup = True
                            dup_count += 1
                        else:
                            seen_keys.add(rk_int)
            if is_dup and dup_arr is not None:
                dup_arr[i] = 1
            is_good = (
                inp >= 0
                and (i not in fake_map)
                and not is_dup
                and (not has_key or key_arr[i] >= 0)
                and ((mask_arr[i] & req_mask) == req_mask)
                and err_arr[i] != 2
            )
            if is_good:
                good_arr[i] = 1
                good_count += 1
                if inp < n_inputs:
                    per_in_good[inp] += 1
                    if use_f3:
                        any_scraper_good_input[inp] = 1
                rep = rep_arr[i]
                if covered_ba is not None and inp < n_inputs:
                    ri_flat = rep * n_inputs + inp
                    if not covered_ba[ri_flat]:
                        covered_ba[ri_flat] = 1
                        covered_n += 1
                        per_in_resolved[inp] += 1
                else:
                    if covered is None:
                        covered = defaultdict(set)
                    covered[rep].add(inp)
                if detail:
                    if chosen_arr is not None and inp < n_inputs:
                        ri_flat = rep * n_inputs + inp
                        if chosen_arr[ri_flat] < 0:
                            chosen_arr[ri_flat] = i
                            chosen_count += 1
                            oracle_ri[ri_flat] |= mask_arr[i]
                    else:
                        ri = (rep << 32) | inp
                        if ri not in chosen:
                            chosen[ri] = i
                            if 0 <= rep < repeats and 0 <= inp < n_inputs:
                                oracle_ri[rep * n_inputs + inp] |= mask_arr[i]
                else:
                    ri_flat = rep * n_inputs + inp
                    good_ri_counts[ri_flat] += 1
                    if has_key:
                        if oracle_mid_arr is not None:
                            oracle_mid_arr[rep * n_things + key_arr[i]] |= mask_arr[i]
                        else:
                            mid_k = (rep << 32) | key_arr[i]
                            oracle_mid[mid_k] = oracle_mid.get(mid_k, 0) | mask_arr[i]
                    elif 0 <= rep < repeats and 0 <= inp < n_inputs:
                        oracle_ri[ri_flat] |= mask_arr[i]
                if ex is not None:
                    for e in ex:
                        if e >= n_inputs:
                            continue
                        per_in_good[e] += 1
                        if use_f3:
                            any_scraper_good_input[e] = 1
                        ri_e = rep * n_inputs + e
                        if covered_ba is not None:
                            if not covered_ba[ri_e]:
                                covered_ba[ri_e] = 1
                                covered_n += 1
                                per_in_resolved[e] += 1
                        elif covered is not None:
                            covered[rep].add(e)
                        if detail:
                            if chosen_arr is not None:
                                if chosen_arr[ri_e] < 0:
                                    chosen_arr[ri_e] = i
                                    chosen_count += 1
                                    oracle_ri[ri_e] |= mask_arr[i]
                            elif ((rep << 32) | e) not in chosen:
                                chosen[(rep << 32) | e] = i
                                if 0 <= rep < repeats:
                                    oracle_ri[ri_e] |= mask_arr[i]
                        else:
                            good_ri_counts[ri_e] += 1
                            if not has_key and 0 <= rep < repeats:
                                oracle_ri[ri_e] |= mask_arr[i]
                if match_arr is not None:
                    tid = key_arr[i] if has_key else inp
                    if tid >= 0:
                        slot = rep * n_things + tid
                        if match_arr[slot] < 0:
                            match_arr[slot] = i
                            match_count += 1
                            rep_match_counts[rep] += 1
                elif has_key:
                    kid = key_arr[i]
                    if kid >= 0:
                        mid = (rep << 32) | kid
                        if mid not in match_idx:
                            match_idx[mid] = i
                elif detail:
                    mid = (rep << 32) | inp
                    if mid not in match_idx:
                        match_idx[mid] = i
            elif err_arr[i]:
                error_rows += 1

        if match_arr is not None:
            st.match_count = match_count
        del seen_keys, seen_keys_ba
        if covered is not None:
            covered_n = sum(len(x) for x in covered.values())
            for rep_set in covered.values():
                for idx in rep_set:
                    if 0 <= idx < n_inputs:
                        per_in_resolved[idx] += 1
        del covered, covered_ba

        st.chosen_arr = chosen_arr
        st.chosen_map = chosen
        st.chosen_count = chosen_count

        if detail:
            res_ri = array("I")
            if chosen_arr is not None:
                for ri_flat, ci_idx in enumerate(chosen_arr):
                    if ci_idx >= 0:
                        res_ri.append(ri_flat)
            else:
                for ri_packed in chosen:
                    rep_k = ri_packed >> 32
                    inp_k = ri_packed & 0xFFFFFFFF
                    if 0 <= rep_k < repeats and 0 <= inp_k < n_inputs:
                        res_ri.append(rep_k * n_inputs + inp_k)
            resolved_ri_by_scraper[s.name] = res_ri
        else:
            good_ri_counts_by_scraper[s.name] = good_ri_counts
            for ri_flat, cnt in good_ri_counts.items():
                if cnt > best_good_per_ri.get(ri_flat, 0):
                    best_good_per_ri[ri_flat] = cnt

        per_scraper_loop_a[s.name] = (
            linked_count, dup_count, good_count, error_rows, covered_n,
            per_in_rows, per_in_good, per_in_resolved,
        )

    # Compute confirmed gone inputs (at least one scraper matched gone_when/404/410 AND no scraper got a good row)
    gone_input_ba: bytearray | None = None
    n_gone = 0
    if track_gone and any_scraper_gone_candidate is not None and any_scraper_good_input is not None:
        gone_input_ba = bytearray(n_inputs)
        for idx_i in range(n_inputs):
            if any_scraper_gone_candidate[idx_i] and not any_scraper_good_input[idx_i]:
                gone_input_ba[idx_i] = 1
                n_gone += 1
        if n_gone == 0:
            gone_input_ba = None
    # Dead inputs: no scraper got a good row AND (the pre-run check found the address dead, or at least two scrapers
    # all returned nothing / only error rows). One scraper alone is not believed on its own word.
    dead_ba: bytearray | None = None
    dead_list: list[dict] = []
    if use_f3 and any_scraper_good_input is not None:
        check_dead = {int(k): v for k, v in ((doc.get("input_check") or {}).get("dead") or {}).items()}
        many = len(cfg.scrapers) >= 2
        for idx_i in range(n_inputs):
            if any_scraper_good_input[idx_i] or (gone_input_ba is not None and gone_input_ba[idx_i]):
                continue
            why = check_dead.get(idx_i)
            if why is None and many and not any_scraper_data_input[idx_i]:
                why = "every scraper returned no rows or only error rows"
            if why is not None:
                if dead_ba is None:
                    dead_ba = bytearray(n_inputs)
                dead_ba[idx_i] = 1
                dead_list.append({"index": idx_i, "reason": why})
    n_dead = len(dead_list)
    if dead_ba is not None:
        if gone_input_ba is None:
            gone_input_ba = bytearray(n_inputs)
        for dl in dead_list:
            gone_input_ba[dl["index"]] = 1
    del any_scraper_good_input, any_scraper_gone_candidate, any_scraper_data_input
    n_live = n_inputs - n_gone - n_dead
    req_indices = tuple(j for j, sp in enumerate(field_specs) if sp.required)
    req_linked_rates_by_scraper: dict[str, dict[str, float]] = {}
    fake_inp_counts_by_scraper: dict[str, Counter] = {}

    # Pass 2B: assemble per-scraper measures, mutually exclusive integrity counts, and input-level Wilson CIs
    for s in cfg.scrapers:
        st = states[s.name]
        n = st.row_count
        (linked_count, dup_count, good_count, error_rows, covered_n,
         per_in_rows, per_in_good, per_in_resolved) = per_scraper_loop_a[s.name]

        mask_arr = st.mask_arr
        inp_arr = st.inp_arr
        err_arr = st.err_arr
        dup_arr = st.dup_arr
        fake_map = st.fake_map
        gone_m_arr = st.gone_matched_arr
        good_arr = st.good_arr
        chosen_arr = st.chosen_arr
        chosen = st.chosen_map
        chosen_count = st.chosen_count

        fields_out = {}
        if detail:
            if chosen_arr is not None:
                den = chosen_count
                field_nums = [0] * n_fields
                for ci_idx in chosen_arr:
                    if ci_idx >= 0:
                        m_i = mask_arr[ci_idx]
                        for j in field_range:
                            if m_i & (1 << j):
                                field_nums[j] += 1
                for j, fname in enumerate(field_names):
                    fields_out[fname] = {
                        **_ratio(field_nums[j], den),
                        "required": field_specs[j].required,
                        "failures": dict(sorted(st.field_failures[j].items())),
                    }
            else:
                den = len(chosen)
                chosen_indices = list(chosen.values())
                for j, fname in enumerate(field_names):
                    bit = 1 << j
                    num = sum(1 for i in chosen_indices if mask_arr[i] & bit)
                    fields_out[fname] = {
                        **_ratio(num, den),
                        "required": field_specs[j].required,
                        "failures": dict(sorted(st.field_failures[j].items())),
                    }
        else:
            den = good_count
            for j, fname in enumerate(field_names):
                bit = 1 << j
                num = sum(1 for i in range(n) if good_arr[i] and (mask_arr[i] & bit))
                fields_out[fname] = {
                    **_ratio(num, den),
                    "required": field_specs[j].required,
                    "failures": dict(sorted(st.field_failures[j].items())),
                }

        # Mutually exclusive integrity breakdown & gone-input row accounting (Formula 3)
        integ_fake = 0
        integ_noise = 0
        integ_req_fail = 0
        gone_tombstone_rows = 0
        s_gone_rows = 0
        s_gone_inputs_set: set[int] = set()
        req_linked_valid = [0] * len(req_indices)
        linked_non_gone = 0
        cleared_page_gone: set[int] = set()
        if use_f3:
            has_gone = gone_input_ba is not None
            for i in range(n):
                inp = inp_arr[i]
                is_gone_row = has_gone and 0 <= inp < n_inputs and gone_input_ba[inp] == 1
                is_dead_row = dead_ba is not None and is_gone_row and dead_ba[inp] == 1
                if is_dead_row and not good_arr[i]:
                    # a row on an input that is dead for everyone: left out, never fake or noise
                    gone_tombstone_rows += 1
                    if i in fake_map:
                        cleared_page_gone.add(i)
                    if err_arr[i]:
                        error_rows -= 1
                    continue
                if is_gone_row:
                    s_gone_rows += 1
                    if track_gone and gone_m_arr[i]:
                        s_gone_inputs_set.add(inp)
                if inp >= 0 and not is_gone_row:
                    linked_non_gone += 1
                    m_i = mask_arr[i]
                    for rk_i, rj in enumerate(req_indices):
                        if m_i & (1 << rj):
                            req_linked_valid[rk_i] += 1
                if is_page_mode and is_gone_row and track_gone and gone_m_arr[i]:
                    # Confirmed 404/410 page on a gone input: tombstone, not fake or noise
                    gone_tombstone_rows += 1
                    if i in fake_map:
                        cleared_page_gone.add(i)
                    if err_arr[i] and not good_arr[i]:
                        error_rows -= 1
                    continue
                if i in fake_map:
                    integ_fake += 1
                elif dup_arr[i] or (err_arr[i] and not good_arr[i]) or inp < 0:
                    integ_noise += 1
                elif not good_arr[i]:
                    if is_gone_row:
                        gone_tombstone_rows += 1
                    else:
                        integ_req_fail += 1
            if cleared_page_gone:
                for ci in cleared_page_gone:
                    del fake_map[ci]
            if is_page_mode and fake_map:
                fake_inp_counts_by_scraper[s.name] = Counter(inp_arr[i] for i in fake_map if inp_arr[i] >= 0)

        fake_reasons = Counter(r.split(":")[0] for reasons in fake_map.values() for r in reasons)
        fake_rows = len(fake_map)
        top_fake = sorted(fake_map)[:5]
        fake_ex_pending[s.name] = [(li, st.global_idx[li], fake_map[li][:3]) for li in top_fake]
        for li in top_fake:
            need_raw_rows.add(st.global_idx[li])

        my_runs = [r for r in runs if r["scraper"] == s.name]
        statuses = Counter(r["status"] for r in my_runs)
        metered_bases = APIFY_COST_BASES | {"http_meter"}
        apify_runs = [r for r in my_runs if r.get("cost", {}).get("basis") in metered_bases]
        cost_usd = round(sum(float(r["cost"].get("usd") or 0) for r in apify_runs), 6) if apify_runs else None
        if apify_runs:
            bases = {r["cost"]["basis"] for r in apify_runs}
            basis = "billed" if bases == {"billed"} else next(iter(sorted(bases)))
        elif s.declared_per_1k is not None:
            basis = "declared"
        else:
            basis = None
        if basis == "declared":
            attempted = sum(1 if r.get("input_index") is not None else n_inputs for r in my_runs) if my_runs else (n_inputs * repeats)
            cost_usd = round(s.declared_per_1k * attempted / 1000, 6)
        duration_wall = sum(float(r.get("duration_s") or 0) for r in my_runs)
        duration = sum(run_net_seconds(r) for r in my_runs)
        req = [fields_out[f]["value"] for f, sp in cfg.fields.items() if sp.required and fields_out[f]["value"] is not None]
        req_min_linked = (
            min(cnt / linked_non_gone for cnt in req_linked_valid)
            if (use_f3 and linked_non_gone > 0 and req_indices)
            else None
        )
        req_min_linked_field = None
        if use_f3 and linked_non_gone > 0 and req_indices:
            req_linked_rates_by_scraper[s.name] = {
                field_names[rj]: req_linked_valid[rk_i] / linked_non_gone
                for rk_i, rj in enumerate(req_indices)
            }
            # name of the worst required field (first one on ties), shown in the fill-rate cap reason
            req_min_linked_field = field_names[req_indices[req_linked_valid.index(min(req_linked_valid))]]

        per_in_dur: dict[int, float] = {}
        run_durs: list[float] = []  # latența e pe rulare, nu suma pe intrare
        per_in_errs = st.per_in_errors
        for r in my_runs:
            idx = r.get("input_index")
            if idx is None or not 0 <= idx < n_inputs:
                continue
            if r.get("duration_s") is not None:
                per_in_dur[idx] = round(per_in_dur.get(idx, 0.0) + float(r["duration_s"]), 3)
                run_durs.append(float(r["duration_s"]))
            if r["status"] != "ok":
                elst = per_in_errs.setdefault(idx, [])
                if len(elst) < 3:
                    elst.append(f"run {r['status']}" + (f": {str(r['error'])[:200]}" if r.get("error") else ""))

        compact_inputs_by_scraper[s.name] = CompactInputs(
            per_in_resolved, per_in_good, per_in_rows, per_in_errs, per_in_dur, repeats,
            gone=gone_input_ba,
        )

        lat_samples = run_durs if run_durs else st.row_latencies
        lat_stats = latency_percentiles(lat_samples) if lat_samples else None
        speed_out: dict = {
            "duration_s": round(duration, 3),
            "inputs_per_min": round(covered_n / (duration / 60), 3) if duration else None,
        }
        if lat_stats is not None:
            speed_out["latency_s"] = lat_stats
        if duration_wall - duration > 0.0005:
            speed_out["platform_overhead_s"] = round(duration_wall - duration, 3)   # wall clock minus Apify's own run time: not charged to speed

        # Free arrays no longer needed for this scraper (mask/filler/chosen/rep freed after fields_f3)
        st.run_arr = array("i")
        if not use_f3:
            st.rep_arr = array("H")
            st.mask_arr = array("Q")
            st.chosen_arr = None
            st.chosen_map = None
        st.err_arr = bytearray()
        st.dup_arr = bytearray()
        st.gone_matched_arr = bytearray()
        st.row_latencies.clear()
        st.fake_map.clear()

        falseok_data = [{"run": rn, "issues": iss} for rn, iss in sorted(st.falseok_issues.items())]

        if use_f3:
            cov_den = n_live * repeats
            cov_m = _ratio(covered_n, cov_den)
            cov_m["wilson_95"] = wilson_ci(covered_n / repeats, n_live) if (repeats > 0 and n_live > 0) else wilson_ci(0, 0)
            gr_den = n - error_rows - gone_tombstone_rows
            gr_m = _ratio(good_count, gr_den)
            if repeats > 0 and gr_den > 0 and n_live > 0:
                gr_n_in = min(float(n_live), gr_den / repeats)
                gr_p = good_count / gr_den
                gr_m["wilson_95"] = wilson_ci(gr_p * gr_n_in, gr_n_in)
            else:
                gr_m["wilson_95"] = wilson_ci(0, 0)
        else:
            cov_m = _ratio(covered_n, n_inputs * repeats)
            cov_m["wilson_95"] = wilson_ci(covered_n, n_inputs * repeats)
            gr_m = _ratio(good_count, n - error_rows)
            gr_m["wilson_95"] = wilson_ci(good_count, n - error_rows)

        s_dict = {
            "scraper": s.name,
            "kind": s.kind,
            "verifiable": s.kind == "apify",
            "runs": {"planned": len(my_runs), "by_status": dict(sorted(statuses.items()))},
            "rows": {
                "returned": n,
                "linked": linked_count,
                "good": good_count,
                "duplicates": dup_count,
                "fake": fake_rows,
                "error_rows": error_rows,
            },
            "coverage": cov_m,
            "good_rows": gr_m,
            "fake_rows": {
                **_ratio(fake_rows, n),
                "by_reason": dict(sorted(fake_reasons.items())),
                "examples": [],
            },
            "fields": fields_out,
            "fields_filled": _ratio(
                sum(fields_out[f]["numerator"] for f in cfg.fields),
                sum(fields_out[f]["denominator"] for f in cfg.fields),
            ),
            "required_min": min(req) if req else None,
            "inputs": compact_inputs_by_scraper[s.name],
            "speed": speed_out,
            "cost": {
                "basis": basis,
                "usd": cost_usd,
                "per_1k_inputs_usd": round(cost_usd / covered_n * 1000, 6) if cost_usd is not None and covered_n else None,
                "per_1k_good_rows_usd": round(cost_usd / good_count * 1000, 6) if cost_usd is not None and good_count else None,
                "resolved_inputs": covered_n,
                "small_sample": covered_n < 20,
            },
            "falseok_data": falseok_data,
        }
        if use_f3:
            s_dict["inputs_gone"] = {
                "count": len(s_gone_inputs_set),
                "share": round(len(s_gone_inputs_set) / n_inputs, 6) if n_inputs else 0.0,
                "rows": s_gone_rows,
                "excluded": n_gone,
            }
            s_dict["integrity"] = {
                "rows_returned": n,
                "fake": integ_fake,
                "noise": integ_noise,
                "req_fail": integ_req_fail,
            }
            s_dict["required_min_linked"] = req_min_linked
            s_dict["required_min_linked_field"] = req_min_linked_field
            if n > 0 and st.throttled_429_rows > 0:
                s_dict["throttled_429_rate"] = st.throttled_429_rows / n
        notes = []
        ln = link_note(n, linked_count, st.unlinked_examples, bool(s.link),
                       sum(1 for i, e in zip(st.inp_arr, st.err_arr) if i < 0 and e) if linked_count < n else 0)
        if ln:
            notes.append(ln)
        if s.kind == "apify" and s.per_input and len(my_runs) > 1:
            notes.append("one Apify run per input: speed is measured on each run's own start-to-finish time (the queue, "
                         "polling and download are left out); the container start inside the run is still counted")
        if n_dead:
            notes.append(f"{n_dead} input(s) dead for everyone were left out of coverage (see inputs.dead in report.json)")
        if notes:
            s_dict["notes"] = notes
        max_rows_in = max(per_in_rows) if len(per_in_rows) else 0
        if n < SCALE_MIN_ROWS or max_rows_in < SCALE_MIN_ROWS_PER_INPUT:
            s_dict["scale"] = {"tested": False, "inputs": n_inputs, "rows": n, "max_rows_per_input": max_rows_in,
                               "line": f"not tested at scale ({n_inputs} inputs, max {max_rows_in} rows per input)"}
        scrapers_out[s.name] = s_dict
        rl_info = (doc.get("rate_limited") or {}).get(s.name)
        if rl_info is not None:
            scrapers_out[s.name]["rate_limited"] = rl_info
    del per_scraper_loop_a

    # --- Stability ---
    non_vol_indices = [j for j, sp in enumerate(field_specs) if not sp.volatile and j != key_idx]
    stab_ex_pending: dict[str, list[tuple[int, str, int, int]]] = {}

    for s in cfg.scrapers:
        st = states[s.name]
        mine = [r for r in runs if r["scraper"] == s.name]
        ok_runs = sum(1 for r in mine if r["status"] == "ok")
        changed = 0
        compared = 0
        pending_ex: list[tuple[int, str, int, int]] = []
        st_codes = st.codes
        g_arr = st.global_idx
        overlap = None

        if use_flat_match:
            m_arr = st.match_arr
            non_empty_reps = [r for r in range(repeats) if st.rep_match_counts[r] > 0]
            n_ne = len(non_empty_reps)
            inter_cnt = 0
            union_cnt = 0
            if repeats == 2:
                base1 = n_things
                for tid in range(n_things):
                    i0 = m_arr[tid]
                    i1 = m_arr[base1 + tid]
                    if i0 >= 0:
                        if i1 >= 0:
                            inter_cnt += 1
                            union_cnt += 1
                            for j in non_vol_indices:
                                c1 = st_codes[j][i0]
                                c2 = st_codes[j][i1]
                                if c1 == 0 and c2 == 0:
                                    continue
                                if c1 == 0 or c2 == 0:
                                    compared += 1
                                    changed += 1
                                    if len(pending_ex) < _EXAMPLES:
                                        thing_str = (id_to_key[tid] if has_key else str(tid))[:60]
                                        g1, g2 = g_arr[i0], g_arr[i1]
                                        pending_ex.append((j, thing_str, g1, g2))
                                        need_raw_rows.add(g1)
                                        need_raw_rows.add(g2)
                                    continue
                                if c1 == 1 or c2 == 1:
                                    continue
                                if c1 == c2:
                                    compared += 1
                                    continue
                                codec = codecs_list[j]
                                res = _DIFFER if codec.exact_id_eq else codec.compare_codes(c1, c2)
                                if res == _EQUAL:
                                    compared += 1
                                elif res == _DIFFER:
                                    compared += 1
                                    changed += 1
                                    if len(pending_ex) < _EXAMPLES:
                                        thing_str = (id_to_key[tid] if has_key else str(tid))[:60]
                                        g1, g2 = g_arr[i0], g_arr[i1]
                                        pending_ex.append((j, thing_str, g1, g2))
                                        need_raw_rows.add(g1)
                                        need_raw_rows.add(g2)
                        else:
                            union_cnt += 1
                    elif i1 >= 0:
                        union_cnt += 1
                if n_ne >= 2 and union_cnt:
                    overlap = round(inter_cnt / union_cnt, 6)
            else:
                rep_offsets = [r * n_things for r in range(repeats)]
                ne_offsets = [r * n_things for r in non_empty_reps]
                for tid in range(n_things):
                    present_li = []
                    for off in rep_offsets:
                        li = m_arr[off + tid]
                        if li >= 0:
                            present_li.append(li)
                    if present_li:
                        union_cnt += 1
                        if n_ne >= 2 and all(m_arr[off + tid] >= 0 for off in ne_offsets):
                            inter_cnt += 1
                        if len(present_li) >= 2:
                            for i1, i2 in zip(present_li, present_li[1:]):
                                for j in non_vol_indices:
                                    c1 = st_codes[j][i1]
                                    c2 = st_codes[j][i2]
                                    if c1 == 0 and c2 == 0:
                                        continue
                                    if c1 == 0 or c2 == 0:
                                        compared += 1
                                        changed += 1
                                        if len(pending_ex) < _EXAMPLES:
                                            thing_str = (id_to_key[tid] if has_key else str(tid))[:60]
                                            g1, g2 = g_arr[i1], g_arr[i2]
                                            pending_ex.append((j, thing_str, g1, g2))
                                            need_raw_rows.add(g1)
                                            need_raw_rows.add(g2)
                                        continue
                                    if c1 == 1 or c2 == 1:
                                        continue
                                    if c1 == c2:
                                        compared += 1
                                        continue
                                    codec = codecs_list[j]
                                    res = _DIFFER if codec.exact_id_eq else codec.compare_codes(c1, c2)
                                    if res == _EQUAL:
                                        compared += 1
                                    elif res == _DIFFER:
                                        compared += 1
                                        changed += 1
                                        if len(pending_ex) < _EXAMPLES:
                                            thing_str = (id_to_key[tid] if has_key else str(tid))[:60]
                                            g1, g2 = g_arr[i1], g_arr[i2]
                                            pending_ex.append((j, thing_str, g1, g2))
                                            need_raw_rows.add(g1)
                                            need_raw_rows.add(g2)
                if n_ne >= 2 and union_cnt:
                    overlap = round(inter_cnt / union_cnt, 6)
        else:
            by_thing: dict[int, dict[int, int]] = {}
            seen_by_rep: list[set[int]] = [set() for _ in range(repeats)]
            for mid, li in st.match_idx.items():
                rep = mid >> 32
                tid = mid & 0xFFFFFFFF
                d = by_thing.get(tid)
                if d is None:
                    by_thing[tid] = {rep: li}
                else:
                    d[rep] = li
                if 0 <= rep < repeats:
                    seen_by_rep[rep].add(tid)

            for tid, reps_map in by_thing.items():
                if len(reps_map) < 2:
                    continue
                order = sorted(reps_map)
                for r1, r2 in zip(order, order[1:]):
                    i1, i2 = reps_map[r1], reps_map[r2]
                    for j in non_vol_indices:
                        c1 = st_codes[j][i1]
                        c2 = st_codes[j][i2]
                        if c1 == 0 and c2 == 0:
                            continue
                        if c1 == 0 or c2 == 0:
                            compared += 1
                            changed += 1
                            if len(pending_ex) < _EXAMPLES:
                                thing_str = (id_to_key[tid] if has_key else str(tid))[:60]
                                g1, g2 = g_arr[i1], g_arr[i2]
                                pending_ex.append((j, thing_str, g1, g2))
                                need_raw_rows.add(g1)
                                need_raw_rows.add(g2)
                            continue
                        if c1 == 1 or c2 == 1:
                            continue
                        if c1 == c2:
                            compared += 1
                            continue
                        codec = codecs_list[j]
                        res = _DIFFER if codec.exact_id_eq else codec.compare_codes(c1, c2)
                        if res == _EQUAL:
                            compared += 1
                        elif res == _DIFFER:
                            compared += 1
                            changed += 1
                            if len(pending_ex) < _EXAMPLES:
                                thing_str = (id_to_key[tid] if has_key else str(tid))[:60]
                                g1, g2 = g_arr[i1], g_arr[i2]
                                pending_ex.append((j, thing_str, g1, g2))
                                need_raw_rows.add(g1)
                                need_raw_rows.add(g2)

            non_empty_seen = [x for x in seen_by_rep if x]
            if len(non_empty_seen) >= 2:
                inter = set.intersection(*non_empty_seen)
                union = set.union(*non_empty_seen)
                overlap = round(len(inter) / len(union), 6) if union else None
        runs_part = ok_runs / len(mine) if mine else 0.0
        values_part = 1 - changed / compared if compared else None
        score = values_part if values_part is not None else 1.0
        stab_ex_pending[s.name] = pending_ex
        stab_d = {
            "runs_ok": {"value": round(runs_part, 6), "numerator": ok_runs, "denominator": len(mine), "n": len(mine)},
            "values_same": {
                "value": round(values_part, 6) if values_part is not None else None,
                "numerator": compared - changed,
                "denominator": compared,
                "n": compared,
            },
            "value": round(score, 6),
            "same_rows_between_repeats": overlap,
            "examples": [],
        }
        if use_f3:
            ok_rep_set = {r.get("repeat") for r in mine if r.get("status") == "ok" and isinstance(r.get("repeat"), int)}
            if len(ok_rep_set) >= 2:
                if use_flat_match:
                    ok_non_empty = [r for r in ok_rep_set if 0 <= r < repeats and st.rep_match_counts[r] > 0]
                    if len(ok_non_empty) == 0:
                        overlap_ok = 1.0
                    elif len(ok_non_empty) < len(ok_rep_set):
                        overlap_ok = 0.0
                    else:
                        overlap_ok = overlap if overlap is not None else 1.0
                else:
                    ok_non_empty = [r for r in ok_rep_set if 0 <= r < repeats and seen_by_rep[r]]
                    if len(ok_non_empty) == 0:
                        overlap_ok = 1.0
                    elif len(ok_non_empty) < len(ok_rep_set):
                        overlap_ok = 0.0
                    else:
                        overlap_ok = overlap if overlap is not None else 1.0
                stab_d["same_rows_between_repeats_ok"] = overlap_ok
        scrapers_out[s.name]["stability"] = stab_d

    # --- Truth / Correctness (and Page mode evaluation) ---
    truth = None
    page_truth = None
    truth_unreadable = None
    if cfg.bench.truth:
        tp = (cfg.path.parent / cfg.bench.truth).resolve()
        try:
            if is_page_mode:
                from .page import read_page_truth
                page_truth = read_page_truth(tp, cfg) if tp.is_file() else None
            else:
                truth = _agree.read_truth(tp, cfg) if tp.is_file() else None
        except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as e:
            truth = None
            page_truth = None
            truth_unreadable = f"truth file unreadable: {type(e).__name__}"

    drift_out: dict = {}
    if is_page_mode and page_raw_rows is not None:
        from .page import evaluate_page_mode
        drift_out = evaluate_page_mode(cfg, doc, page_raw_rows, scrapers_out, page_truth=page_truth)
        page_raw_rows.clear()

    corr_ex_pending: dict[str, dict[str, list[tuple[int, int, object]]]] = {}
    if truth is not None:
        non_key_indices = [j for j in range(n_fields) if j != key_idx]
        truth_by_key: dict[int, tuple[dict, dict[int, int]]] = {}
        truth_by_inp: dict[int, tuple[dict, dict[int, int]]] = {}
        for tk, obj in truth.items():
            enc = {j: codecs_list[j].encode_canon(obj[field_names[j]]) for j in non_key_indices if field_names[j] in obj}
            # Truth also contributes to the optional-field union oracle
            t_mask = 0
            for j in opt_indices:
                fn = field_names[j]
                if fn in obj and field_check(obj[fn], field_specs[j])[0]:
                    t_mask |= (1 << j)
            if tk[0] == "key":
                kid = key_to_id.get(tk[1])
                if kid is not None:
                    truth_by_key[kid] = (obj, enc)
                    if t_mask:
                        if oracle_mid_arr is not None:
                            for rep_k in range(repeats):
                                sl = rep_k * n_things + kid
                                if oracle_mid_arr[sl]:
                                    oracle_mid_arr[sl] |= t_mask
                        elif oracle_mid is not None:
                            for rep_k in range(repeats):
                                mk = (rep_k << 32) | kid
                                if mk in oracle_mid:
                                    oracle_mid[mk] |= t_mask
            else:
                truth_by_inp[tk[1]] = (obj, enc)
                if t_mask and oracle_ri is not None and 0 <= tk[1] < n_inputs:
                    for rep_k in range(repeats):
                        oracle_ri[rep_k * n_inputs + tk[1]] |= t_mask

        for s in cfg.scrapers:
            st = states[s.name]
            cfields = {field_names[j]: {"compared": 0, "match": 0, "examples": []} for j in non_key_indices}
            cpending: dict[str, list[tuple[int, int, object]]] = defaultdict(list)
            good_arr = st.good_arr
            key_arr = st.key_arr
            inp_arr = st.inp_arr
            g_arr = st.global_idx
            st_codes = st.codes
            for i in range(st.row_count):
                if not good_arr[i]:
                    continue
                tpair = truth_by_key.get(key_arr[i]) if key_arr[i] >= 0 else None
                if tpair is None and detail and inp_arr[i] >= 0:
                    tpair = truth_by_inp.get(inp_arr[i])
                if tpair is None:
                    continue
                tobj, tenc = tpair
                for j, tcode in tenc.items():
                    code = st_codes[j][i]
                    res = codecs_list[j].compare_codes(code, tcode)
                    if res == _BOTH_MISSING:
                        continue
                    fname = field_names[j]
                    d = cfields[fname]
                    d["compared"] += 1
                    if res == _EQUAL:
                        d["match"] += 1
                    elif len(cpending[fname]) < _EXAMPLES:
                        g = g_arr[i]
                        cpending[fname].append((j, g, tobj[fname]))
                        need_raw_rows.add(g)
            num = sum(d["match"] for d in cfields.values())
            den = sum(d["compared"] for d in cfields.values())
            for d in cfields.values():
                d["share"] = round(d["match"] / d["compared"], 6) if d["compared"] else None
            corr_ex_pending[s.name] = cpending
            scrapers_out[s.name]["correctness"] = {
                "value": round(num / den, 6) if den else None,
                "numerator": num,
                "denominator": den,
                "n": den,
                "fields": cfields,
            }

    # --- Schema 2: Union-oracle fields_filled for optional fields & list-mode relative yield ---
    # --- Schema 3: Per-field resolvable F_i (missing/type/nonzero e_i + 1.5x filler phi_i) ---
    opt_mask = sum(1 << j for j in opt_indices)
    for s in cfg.scrapers:
        st = states[s.name]
        sm = scrapers_out[s.name]
        fout = sm["fields"]
        ff_num = sum(fout[f]["numerator"] for f in field_names)
        ff_den = sum(fout[field_names[j]]["denominator"] for j in range(n_fields) if field_specs[j].required)
        if opt_mask:
            if detail:
                res_ri = resolved_ri_by_scraper[s.name]
                ff_den += sum((oracle_ri[ri] & opt_mask).bit_count() for ri in res_ri)
            elif has_key:
                if oracle_mid_arr is not None:
                    m_arr = st.match_arr
                    ff_den += sum((oracle_mid_arr[sl] & opt_mask).bit_count() for sl in range(n_slots) if m_arr[sl] >= 0)
                else:
                    mids_s = st.match_idx
                    ff_den += sum((oracle_mid.get(mid_k, 0) & opt_mask).bit_count() for mid_k in mids_s)
            else:
                gcounts = good_ri_counts_by_scraper[s.name]
                ff_den += sum(cnt * (oracle_ri[ri] & opt_mask).bit_count() for ri, cnt in gcounts.items())
        sm["fields_filled"] = _ratio(ff_num, ff_den)
        if not detail:
            gcounts = good_ri_counts_by_scraper[s.name]
            y_num = sum(gcounts.values())
            y_den = sum(best_good_per_ri.get(ri, cnt) for ri, cnt in gcounts.items())
            sm["yield"] = _ratio(y_num, y_den)

        if use_f3:
            supp_cnt = [0] * n_fields
            val_cnt = [0] * n_fields
            fill_cnt = [0] * n_fields
            m_arr_f = st.mask_arr
            fm_arr = st.filler_mask_arr
            nm_arr = st.nm_fail_mask_arr
            if detail:
                ch_arr = st.chosen_arr
                if ch_arr is not None:
                    for ri_flat, ci_idx in enumerate(ch_arr):
                        if ci_idx < 0:
                            continue
                        om = oracle_ri[ri_flat]
                        vm = m_arr_f[ci_idx]
                        flm = fm_arr[ci_idx]
                        nmm = nm_arr[ci_idx]
                        res_m = req_mask | om | nmm
                        for j in field_range:
                            bit = 1 << j
                            if res_m & bit:
                                supp_cnt[j] += 1
                                if vm & bit:
                                    val_cnt[j] += 1
                                elif flm & bit:
                                    fill_cnt[j] += 1
                elif st.chosen_map is not None:
                    for ri_packed, ci_idx in st.chosen_map.items():
                        rep_k = ri_packed >> 32
                        inp_k = ri_packed & 0xFFFFFFFF
                        om = oracle_ri[rep_k * n_inputs + inp_k] if (0 <= rep_k < repeats and 0 <= inp_k < n_inputs) else 0
                        vm = m_arr_f[ci_idx]
                        flm = fm_arr[ci_idx]
                        nmm = nm_arr[ci_idx]
                        res_m = req_mask | om | nmm
                        for j in field_range:
                            bit = 1 << j
                            if res_m & bit:
                                supp_cnt[j] += 1
                                if vm & bit:
                                    val_cnt[j] += 1
                                elif flm & bit:
                                    fill_cnt[j] += 1
            else:
                g_arr_f = st.good_arr
                rep_arr_f = st.rep_arr
                key_arr_f = st.key_arr
                inp_arr_f = st.inp_arr
                for ci_idx in range(st.row_count):
                    if not g_arr_f[ci_idx]:
                        continue
                    rep_k = rep_arr_f[ci_idx]
                    if has_key:
                        kid = key_arr_f[ci_idx]
                        if oracle_mid_arr is not None:
                            om = oracle_mid_arr[rep_k * n_things + kid]
                        else:
                            om = oracle_mid.get((rep_k << 32) | kid, 0)
                    else:
                        inp_k = inp_arr_f[ci_idx]
                        om = oracle_ri[rep_k * n_inputs + inp_k] if (0 <= rep_k < repeats and 0 <= inp_k < n_inputs) else 0
                    vm = m_arr_f[ci_idx]
                    flm = fm_arr[ci_idx]
                    nmm = nm_arr[ci_idx]
                    res_m = req_mask | om | nmm
                    for j in field_range:
                        bit = 1 << j
                        if res_m & bit:
                            supp_cnt[j] += 1
                            if vm & bit:
                                val_cnt[j] += 1
                            elif flm & bit:
                                fill_cnt[j] += 1
            f3_map = {}
            s_req_rates = req_linked_rates_by_scraper.get(s.name) or {}
            for j, fname in enumerate(field_names):
                sup = supp_cnt[j]
                if sup > 0:
                    vn = val_cnt[j]
                    fn_cnt = fill_cnt[j]
                    oth = sup - vn - fn_cnt
                    e_i = oth / sup
                    phi_i = fn_cnt / sup
                    f_i = max(0.0, 1.0 - e_i - 1.5 * phi_i)
                else:
                    vn = fn_cnt = oth = 0
                    e_i = phi_i = 0.0
                    f_i = 1.0
                entry_f3: dict[str, object] = {
                    "support": sup,
                    "valid": vn,
                    "filler": fn_cnt,
                    "other": oth,
                    "e": e_i,
                    "phi": phi_i,
                    "F": f_i,
                    "required": field_specs[j].required,
                    "weight": field_specs[j].weight,
                    "critical": field_specs[j].critical,
                }
                if fname in s_req_rates:
                    entry_f3["linked_rate"] = s_req_rates[fname]
                f3_map[fname] = entry_f3
            sm["fields_f3"] = f3_map
            # Page mode: map falseok page confidences onto fake rows when available
            if is_page_mode and s.name in fake_inp_counts_by_scraper and isinstance(sm.get("page"), dict):
                pages_list = sm["page"].get("per_input") or []
                by_conf = {"high": 0, "medium": 0, "low": 0, "unclassified": 0}
                for inp_k, cnt in fake_inp_counts_by_scraper[s.name].items():
                    p_entry = pages_list[inp_k] if 0 <= inp_k < len(pages_list) else None
                    conf = p_entry.get("confidence") if isinstance(p_entry, dict) else None
                    if conf in ("high", "medium", "low"):
                        by_conf[conf] += cnt
                    else:
                        by_conf["unclassified"] += cnt
                if any(by_conf[k] for k in ("high", "medium", "low")):
                    sm["fake_rows"]["by_confidence"] = by_conf
            # Free Formula 3 temporary arrays now
            st.rep_arr = array("H")
            st.mask_arr = array("Q")
            st.filler_mask_arr = array("Q")
            st.nm_fail_mask_arr = array("Q")
            st.chosen_arr = None
            st.chosen_map = None

    del oracle_ri, oracle_mid, oracle_mid_arr, resolved_ri_by_scraper, good_ri_counts_by_scraper, best_good_per_ri, fake_inp_counts_by_scraper

    # --- Grade ---
    planned = len(plan_runs(cfg))
    complete = (
        not doc.get("interrupted")
        and len(runs) == planned
        and not any(r["status"] == "budget_stopped" for r in runs)
    )
    for s in cfg.scrapers:
        sm = scrapers_out[s.name]
        sm["grade"] = grade(
            sm,
            sm["stability"],
            inputs=n_live if use_f3 else n_inputs,
            repeats=repeats,
            complete=complete,
            falseok=falseok_id,
            formula=formula,
            speed_class=cfg.bench.speed_class,
        )
    if use_f3 and len(cfg.scrapers) == 1 and n_inputs and n_gone / n_inputs > SOLO_GONE_MAX:
        # Alone, a scraper is the only witness that an input is gone: it could hide its misses as "deleted".
        g = scrapers_out[cfg.scrapers[0].name]["grade"]
        solo_msg = f"one scraper alone marked {n_gone / n_inputs:.0%} of inputs gone (over {SOLO_GONE_MAX:.0%}), nobody to confirm: at most C"
        if g.get("letter"):
            if ORDER.index(g["letter"]) < ORDER.index("C"):
                g["letter"] = "C"
            g["caps"].append(solo_msg)
            for fp in (g.get("fit") or {}).values():
                if isinstance(fp, dict) and fp.get("letter"):
                    if ORDER.index(fp["letter"]) < ORDER.index("C"):
                        fp["letter"] = "C"
                    fp["caps"].append(solo_msg)
    if use_f3:
        attach_peer_speed(scrapers_out)
        for s in cfg.scrapers:
            sm = scrapers_out[s.name]
            sm.pop("integrity", None)
            sm.pop("fields_f3", None)
            sm.pop("required_min_linked", None)
            sm.pop("required_min_linked_field", None)
            sm.pop("throttled_429_rate", None)
            if isinstance(sm.get("stability"), dict):
                sm["stability"].pop("same_rows_between_repeats_ok", None)

    # --- Disagreement ---
    def _mid_sort_key(mid_int: int) -> str:
        if use_flat_match:
            rep, tid = divmod(mid_int, n_things)
        else:
            rep = mid_int >> 32
            tid = mid_int & 0xFFFFFFFF
        if has_key:
            return str((rep, id_to_key[tid]))
        return str((rep, "input", tid))

    def _mid_label(mid_int: int) -> str:
        if use_flat_match:
            rep, tid = divmod(mid_int, n_things)
        else:
            rep = mid_int >> 32
            tid = mid_int & 0xFFFFFFFF
        if has_key:
            return f"repeat {rep + 1}, {key_name} {id_to_key[tid][:60]}"
        return f"repeat {rep + 1}, input {cfg.inputs[tid].value[:60]}"

    names = [s.name for s in cfg.scrapers]
    non_key_indices = [j for j in range(n_fields) if j != key_idx]
    pair_ex_pending: dict[str, list[tuple[int, str, int, int]]] = {}
    maj_ex_pending: dict[tuple[str, str], list[tuple[int, str, int, int, str]]] = {}

    if len(names) < 2:
        dis_out = {"mode": None, "reason": "one scraper"}
    elif not has_key and not detail:
        dis_out = {"mode": None, "reason": "list mode needs bench.key to know which rows are the same"}
    elif len(names) == 2:
        a, b = names
        sa, sb = states[a], states[b]
        rows_a = array("I")
        rows_b = array("I")
        mids = array("Q")
        if use_flat_match:
            ma, mb = sa.match_arr, sb.match_arr
            for sl in range(n_slots):
                ra = ma[sl]
                if ra >= 0:
                    rb = mb[sl]
                    if rb >= 0:
                        rows_a.append(ra)
                        rows_b.append(rb)
                        mids.append(sl)
            matched = len(rows_a)
            only_a = sa.match_count - matched
            only_b = sb.match_count - matched
        else:
            idx_a, idx_b = sa.match_idx, sb.match_idx
            if len(idx_a) <= len(idx_b):
                get_b = idx_b.get
                for mid, ra in idx_a.items():
                    rb = get_b(mid)
                    if rb is not None:
                        rows_a.append(ra)
                        rows_b.append(rb)
                        mids.append(mid)
            else:
                get_a = idx_a.get
                for mid, rb in idx_b.items():
                    ra = get_a(mid)
                    if ra is not None:
                        rows_a.append(ra)
                        rows_b.append(rb)
                        mids.append(mid)
            matched = len(rows_a)
            only_a = len(idx_a) - matched
            only_b = len(idx_b) - matched
        ga_arr, gb_arr = sa.global_idx, sb.global_idx

        per_field = {}
        for j in non_key_indices:
            fname = field_names[j]
            codec = codecs_list[j]
            ca_arr = sa.codes[j]
            cb_arr = sb.codes[j]
            eq = diff = nc = om = 0
            top = _TopK(_EXAMPLES)

            if codec.exact_id_eq:
                for k in range(matched):
                    ca = ca_arr[rows_a[k]]
                    cb = cb_arr[rows_b[k]]
                    if ca == cb:
                        if ca != 0:
                            if ca == 1:
                                nc += 1
                            else:
                                eq += 1
                    elif ca == 0 or cb == 0:
                        om += 1
                    elif ca == 1 or cb == 1:
                        nc += 1
                    else:
                        diff += 1
                        top.add(_mid_sort_key(mids[k]), (mids[k], rows_a[k], rows_b[k]))
            else:
                cmp_codes = codec.compare_codes
                for k in range(matched):
                    ca = ca_arr[rows_a[k]]
                    cb = cb_arr[rows_b[k]]
                    if ca == cb:
                        if ca != 0:
                            if ca == 1:
                                nc += 1
                            else:
                                eq += 1
                    elif ca == 0 or cb == 0:
                        om += 1
                    elif ca == 1 or cb == 1:
                        nc += 1
                    else:
                        res = cmp_codes(ca, cb)
                        if res == _EQUAL:
                            eq += 1
                        elif res == _DIFFER:
                            diff += 1
                            top.add(_mid_sort_key(mids[k]), (mids[k], rows_a[k], rows_b[k]))
                        elif res == _NOT_COMPARABLE:
                            nc += 1

            compared = eq + diff
            ex_list = []
            for mid_int, ra, rb in top.sorted_payloads():
                ga, gb = ga_arr[ra], gb_arr[rb]
                ex_list.append((j, _mid_label(mid_int), ga, gb))
                need_raw_rows.add(ga)
                need_raw_rows.add(gb)
            pair_ex_pending[fname] = ex_list
            per_field[fname] = {
                "compared": compared,
                "differ": diff,
                "share": round(diff / compared, 6) if compared else None,
                "not_comparable": nc,
                "one_missing": om,
                "volatile": field_specs[j].volatile,
                "examples": [],
            }
        dis_out = {
            "mode": "pair",
            "scrapers": [a, b],
            "matched_rows": matched,
            "only_" + a: only_a,
            "only_" + b: only_b,
            "fields": per_field,
        }
    else:
        dev = {n: {field_names[j]: {"compared": 0, "deviates": 0, "examples": []} for j in non_key_indices} for n in names}
        tops = {(n, field_names[j]): _TopK(_EXAMPLES) for n in names for j in non_key_indices}
        if use_flat_match:
            m_arrs = [(n, states[n].match_arr) for n in names]
            common_iter = range(n_slots)
        else:
            mid_counts: dict[int, int] = {}
            for n in names:
                for mid in states[n].match_idx:
                    mid_counts[mid] = mid_counts.get(mid, 0) + 1
            common_iter = [mid for mid, c in mid_counts.items() if c >= 3]
            m_arrs = None

        for mid in common_iter:
            if use_flat_match:
                present = [(n, ma[mid]) for n, ma in m_arrs if ma[mid] >= 0]
            else:
                present = [(n, states[n].match_idx[mid]) for n in names if mid in states[n].match_idx]
            if len(present) < 3:
                continue
            sk = None
            for j in non_key_indices:
                fname = field_names[j]
                codec = codecs_list[j]
                cmp_codes = codec.compare_codes
                vals_n: list[tuple[str, int, int]] = []
                for n, li in present:
                    c = states[n].codes[j][li]
                    if c != 0:
                        vals_n.append((n, li, c))
                if len(vals_n) < 3:
                    continue
                nbrs = [
                    {n2 for n2, _, c2 in vals_n if n2 == n1 or c1 == c2 or cmp_codes(c1, c2) == _EQUAL}
                    for n1, _, c1 in vals_n
                ]
                max_sz = max(len(nb) for nb in nbrs)
                if max_sz * 2 <= len(vals_n):
                    continue
                maj_set: set[str] = set()
                maj_centers: list[tuple[str, int]] = []
                for (n1, li1, _), nb in zip(vals_n, nbrs):
                    if len(nb) == max_sz:
                        maj_set |= nb
                        maj_centers.append((n1, li1))
                maj_centers.sort(key=lambda x: x[0])
                maj_rep_name, maj_rep_li = maj_centers[0]
                maj_g = states[maj_rep_name].global_idx[maj_rep_li]
                for n, li, _ in vals_n:
                    d = dev[n][fname]
                    d["compared"] += 1
                    if n not in maj_set:
                        d["deviates"] += 1
                        if sk is None:
                            sk = _mid_sort_key(mid)
                        tops[(n, fname)].add(sk, (mid, states[n].global_idx[li], maj_g, maj_rep_name))

        for n in names:
            for j in non_key_indices:
                fname = field_names[j]
                d = dev[n][fname]
                d["share"] = round(d["deviates"] / d["compared"], 6) if d["compared"] else None
                plist = []
                for mid_int, ng, mg, mname in tops[(n, fname)].sorted_payloads():
                    plist.append((j, _mid_label(mid_int), ng, mg, mname))
                    need_raw_rows.add(ng)
                    need_raw_rows.add(mg)
                maj_ex_pending[(n, fname)] = plist
        dis_out = {"mode": "majority", "scrapers": names, "fields": dev}

    # --- Hydrate the <= ~30 raw example rows ---
    if need_raw_rows:
        if is_path:
            raw_by_gidx = _fetch_raw_rows_from_gz(row_source, need_raw_rows)
        else:
            raw_by_gidx = {}
            for gidx in need_raw_rows:
                raw_obj = row_source[gidx]["row"]
                raw_by_gidx[gidx] = raw_obj if isinstance(raw_obj, dict) else {"_value": raw_obj}

        short = _agree._short

        for s in cfg.scrapers:
            st = states[s.name]
            ex_out = []
            for li, gidx, reasons in fake_ex_pending[s.name]:
                raw = raw_by_gidx[gidx]
                vals_d = {}
                for j, fname in enumerate(field_names):
                    v = st.extract_field(raw, j)
                    if v is not None:
                        vals_d[fname] = str(v)[:120]
                inp_i = st.inp_arr[li]
                ex_out.append({
                    "input_index": None if inp_i < 0 else inp_i,
                    "reasons": reasons,
                    "values": vals_d,
                })
            scrapers_out[s.name]["fake_rows"]["examples"] = ex_out

        for s in cfg.scrapers:
            st = states[s.name]
            ex_out = []
            for j, thing_str, g1, g2 in stab_ex_pending[s.name]:
                v1 = st.extract_field(raw_by_gidx[g1], j)
                v2 = st.extract_field(raw_by_gidx[g2], j)
                ex_out.append({
                    "field": field_names[j],
                    "thing": thing_str,
                    "before": short(v1),
                    "after": short(v2),
                })
            scrapers_out[s.name]["stability"]["examples"] = ex_out

        for sname, cpending in corr_ex_pending.items():
            st = states[sname]
            cfields = scrapers_out[sname]["correctness"]["fields"]
            for fname, items in cpending.items():
                cfields[fname]["examples"] = [
                    {"got": short(st.extract_field(raw_by_gidx[g], j)), "true": short(tval)}
                    for j, g, tval in items
                ]

        if dis_out.get("mode") == "pair":
            a, b = dis_out["scrapers"]
            sa, sb = states[a], states[b]
            for fname, items in pair_ex_pending.items():
                dis_out["fields"][fname]["examples"] = [
                    {
                        "match": label,
                        a: short(sa.extract_field(raw_by_gidx[ga], j)),
                        b: short(sb.extract_field(raw_by_gidx[gb], j)),
                    }
                    for j, label, ga, gb in items
                ]
        elif dis_out.get("mode") == "majority":
            for (n, fname), items in maj_ex_pending.items():
                sn = states[n]
                dis_out["fields"][n][fname]["examples"] = [
                    {
                        "match": label,
                        "value": short(sn.extract_field(raw_by_gidx[ng], j)),
                        "majority": short(states[mname].extract_field(raw_by_gidx[mg], j)),
                    }
                    for j, label, ng, mg, mname in items
                ]

    # Free all columnar evaluation arrays BEFORE returning (and before optional to_list())
    del states, codecs_list, key_to_id, id_to_key
    gc.collect()

    # Paired A/B significance tests across scrapers on per-input resolved status
    paired_ab = []
    if len(names) >= 2 and n_inputs > 0:
        resolved_bools = {
            n: [r == repeats for r in compact_inputs_by_scraper[n].resolved]
            for n in names
        }
        paired_ab = paired_scraper_comparisons(names, resolved_bools)

    if not compact_inputs:
        for s in cfg.scrapers:
            scrapers_out[s.name]["inputs"] = compact_inputs_by_scraper[s.name].to_list()

    out = {
        "scrapers": scrapers_out,
        "falseok": falseok_id,
        "disagreement": dis_out,
        "complete": complete,
        "runs_planned": planned,
    }
    if use_f3:
        out["inputs_gone"] = {
            "count": n_gone,
            "share": round(n_gone / n_inputs, 6) if n_inputs else 0.0,
        }
        if dead_list:
            out["inputs_dead"] = {"count": n_dead, "share": round(n_dead / n_inputs, 6) if n_inputs else 0.0,
                                  "items": dead_list[:50],
                                  "note": "left out of coverage: dead for everyone (checked before the run, or every scraper failed)"}
    if paired_ab:
        out["paired_ab"] = paired_ab
    if drift_out:
        out["drift"] = drift_out
    if cfg.bench.truth and truth is None and page_truth is None:
        out["truth_error"] = truth_unreadable or f"truth file not found: {cfg.bench.truth}"
    return out, meta


def evaluate_rows(cfg: Config, doc: dict, rows: list[dict], *, falseok_id: dict, block_rx) -> dict:
    m, _ = _evaluate_core(cfg, doc, rows, is_path=False, falseok_id=falseok_id, block_rx=block_rx, compact_inputs=False)
    return m


def evaluate_stream(
    cfg: Config,
    doc: dict,
    rows_path: Path,
    *,
    falseok_id: dict,
    block_rx,
    compact_inputs: bool = False,
    known_file_fp: str | None = None,
    known_run_fps: dict[int, str] | None = None,
) -> tuple[dict, StreamMeta]:
    m, meta = _evaluate_core(
        cfg, doc, rows_path, is_path=True, falseok_id=falseok_id, block_rx=block_rx,
        compact_inputs=compact_inputs, known_file_fp=known_file_fp, known_run_fps=known_run_fps,
    )
    assert meta is not None
    return m, meta
