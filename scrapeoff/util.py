"""Small shared helpers: dotted paths, canonical JSON, fingerprints."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

try:
    import _json as _cjson
    _C_CANON_ENCODER = _cjson.make_encoder(
        None, str, _cjson.encode_basestring, None, ":", ",", True, False, False
    )
except Exception:
    _C_CANON_ENCODER = None

_MISSING = object()


_CANON_ENCODE = json.JSONEncoder(
    sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=str
).encode


def sanitize_json(obj: Any) -> Any:
    """Replace non-finite floats (NaN, +/-Infinity) with None for strict RFC 8259 JSON."""
    t = type(obj)
    if t is float:
        return obj if math.isfinite(obj) else None
    if t is dict:
        return {k: sanitize_json(v) for k, v in obj.items()}
    if t is list:
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


def _parse_index(part: str) -> int | None:
    """Parse an integer list index ('0', '-1', '01'), returning None for non-indices like '--1' or '-'."""
    if not part:
        return None
    s = part[1:] if part[0] == "-" else part
    if s and s.isascii() and s.isdigit():
        return int(part)
    return None


def compile_path(path: str | None):
    """Compile a dotted path extractor equivalent to get_path() on every path and value."""
    if not path:
        return lambda obj, default=None: obj
    if "." not in path:
        key = path
        idx = _parse_index(key)
        if idx is None:
            def extract_flat(obj: Any, default: Any = None) -> Any:
                if type(obj) is dict or isinstance(obj, dict):
                    return obj.get(key, default)
                return default
            return extract_flat

        def extract_flat_idx(obj: Any, default: Any = None) -> Any:
            if type(obj) is dict or isinstance(obj, dict):
                return obj.get(key, default)
            if isinstance(obj, list):
                return obj[idx] if -len(obj) <= idx < len(obj) else default
            return default
        return extract_flat_idx

    parts = tuple((p, _parse_index(p)) for p in path.split("."))

    if len(parts) == 2:
        (p0, i0), (p1, i1) = parts
        if i0 is None and i1 is not None:
            def extract_2_ki(obj: Any, default: Any = None) -> Any:
                if type(obj) is dict or isinstance(obj, dict):
                    v = obj.get(p0, _MISSING)
                    if v is _MISSING:
                        return default
                    if type(v) is list or isinstance(v, list):
                        return v[i1] if -len(v) <= i1 < len(v) else default
                    if type(v) is dict or isinstance(v, dict):
                        return v.get(p1, default)
                return default
            return extract_2_ki
        if i0 is None and i1 is None:
            def extract_2_kk(obj: Any, default: Any = None) -> Any:
                if type(obj) is dict or isinstance(obj, dict):
                    v = obj.get(p0, _MISSING)
                    if v is not _MISSING and (type(v) is dict or isinstance(v, dict)):
                        return v.get(p1, default)
                return default
            return extract_2_kk

    def extract(obj: Any, default: Any = None) -> Any:
        cur = obj
        for p, idx in parts:
            if type(cur) is dict or isinstance(cur, dict):
                cur = cur.get(p, _MISSING)
            elif idx is not None and isinstance(cur, list):
                cur = cur[idx] if -len(cur) <= idx < len(cur) else _MISSING
            else:
                cur = _MISSING
            if cur is _MISSING:
                return default
        return cur

    return extract


def get_path(obj: Any, path: str | None, default: Any = None) -> Any:
    """Read `a.b.0.c` from nested dicts/lists. Empty path returns obj itself."""
    if not path:
        return obj
    if "." not in path:
        if type(obj) is dict or isinstance(obj, dict):
            return obj.get(path, default)
        if isinstance(obj, list):
            i = _parse_index(path)
            if i is not None:
                return obj[i] if -len(obj) <= i < len(obj) else default
        return default
    cur = obj
    for part in path.split("."):
        if type(cur) is dict or isinstance(cur, dict):
            cur = cur.get(part, _MISSING)
        elif isinstance(cur, list):
            i = _parse_index(part)
            cur = cur[i] if i is not None and -len(cur) <= i < len(cur) else _MISSING
        else:
            cur = _MISSING
        if cur is _MISSING:
            return default
    return cur


def canonical_json(obj: Any) -> str:
    try:
        if _C_CANON_ENCODER is not None:
            return "".join(_C_CANON_ENCODER(obj, 0))
        return _CANON_ENCODE(obj)
    except ValueError:
        clean = sanitize_json(obj)
        if _C_CANON_ENCODER is not None:
            return "".join(_C_CANON_ENCODER(clean, 0))
        return _CANON_ENCODE(clean)


def sha256_of(obj: Any) -> str:
    data = obj if isinstance(obj, (bytes, bytearray)) else canonical_json(obj).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def run_net_seconds(run: dict) -> float:
    """Seconds a run really worked: Apify's startedAt -> finishedAt when both are known and fit inside the wall clock,
    else the wall clock (`duration_s`). The wall clock also holds queueing, polling and the dataset download."""
    wall = float(run.get("duration_s") or 0)
    a, b = run.get("started_at"), run.get("finished_at")
    if not (a and b):
        return wall
    try:
        from datetime import datetime
        t0 = datetime.fromisoformat(str(a).replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(str(b).replace("Z", "+00:00"))
        net = (t1 - t0).total_seconds()
    except ValueError:
        return wall
    return net if 0 < net <= wall else wall


def link_note(rows: int, linked: int, examples: list, has_rule: bool, unlinked_errors: int = 0) -> str | None:
    """A loud sentence when many rows could not be tied to an input (they count as noise and drag coverage down)."""
    if rows < 10 or linked >= 0.9 * rows:
        return None
    lost = rows - linked
    if unlinked_errors >= lost:   # no link rule helps: the scraper must write the input into its error rows
        return (f"{lost} unlinked rows are error rows without the input field: put the input in them "
                f"({lost * 100 // rows}% of {rows} rows count as noise and coverage drops)")
    ex = ", ".join(f'"{e}"' for e in examples)
    hint = ("the `link` rule found no input for them" if has_rule
            else 'set `link = "prefix"`, `"contains"` or `"regex:<pattern>"` on the scraper')
    return (f"{lost} of {rows} rows ({lost * 100 // rows}%) could not be linked to an input, so they count as noise and "
            f"coverage drops; {hint}" + (f". Values of input_field not found: {ex}" if ex else ""))
