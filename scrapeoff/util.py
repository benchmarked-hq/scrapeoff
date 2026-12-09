"""Small shared helpers: dotted paths, canonical JSON, fingerprints."""
from __future__ import annotations

import hashlib
import json
from typing import Any

_MISSING = object()


def get_path(obj: Any, path: str | None, default: Any = None) -> Any:
    """Read `a.b.0.c` from nested dicts/lists. Empty path returns obj itself."""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part, _MISSING)
        elif isinstance(cur, list) and part.lstrip("-").isdigit():
            i = int(part)
            cur = cur[i] if -len(cur) <= i < len(cur) else _MISSING
        else:
            cur = _MISSING
        if cur is _MISSING:
            return default
    return cur


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_of(obj: Any) -> str:
    data = obj if isinstance(obj, (bytes, bytearray)) else canonical_json(obj).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()
