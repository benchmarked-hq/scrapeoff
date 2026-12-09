"""Link each scraped row to the input it answers. No guessing: exact, then normalized, then a unique containment."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from .config import Input
from .util import get_path

TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|dclid|msclkid|mc_eid|ref|ref_src|igshid|_ga)$", re.I)
MIN_CONTAIN = 4   # a containment link needs at least this many characters on the shorter side


def norm_text(v) -> str:
    return re.sub(r"\s+", " ", str(v)).strip().casefold()


def norm_url(v) -> str | None:
    s = str(v).strip()
    if not re.match(r"^(https?:)?//|^www\.", s, re.I):
        return None
    if s.lower().startswith("www."):
        s = "//" + s
    p = urlsplit(s)
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)]
    path = p.path.rstrip("/")
    return host + path + ("?" + urlencode(sorted(q)) if q else "")


def _contains(long_: str, short: str) -> bool:
    """`short` inside `long_` as a whole token: digits may touch letters ("id284882215"), not other digits."""
    left = r"(?<!\d)" if short[0].isdigit() else r"(?<![^\W_])"
    right = r"(?!\d)" if short[-1].isdigit() else r"(?![^\W_])"
    return re.search(left + re.escape(short) + right, long_) is not None


def _url_parts(s: str) -> list[str]:
    p = urlsplit(s if "//" in s else "//" + s)
    parts = [unquote(x) for x in p.path.split("/") if x]
    parts += [v for _, v in parse_qsl(p.query) if v]
    return [norm_text(x) for x in parts]


@dataclass
class Linked:
    row: dict
    input_index: int | None
    method: str          # run | exact | normalized | url | url_part | contains | ambiguous | none | no_value


class Linker:
    def __init__(self, inputs: list[Input]):
        self.inputs = inputs
        self.exact: dict[str, int] = {}
        self.normal: dict[str, int] = {}
        self.urls: dict[str, int] = {}
        for i, inp in enumerate(inputs):
            for val in filter(None, (inp.value, inp.key)):
                self.exact.setdefault(val, i)
                self.normal.setdefault(norm_text(val), i)
                u = norm_url(val)
                if u:
                    self.urls.setdefault(u, i)

    def for_run(self, row: dict, input_field: str | None, run_input: int) -> tuple[int | None, str]:
        """A run made for one input: its rows answer that input, unless the row itself names another one.
        (Found 9 Dec 2026: a scraper given one app's page returned a different app; it counted as resolved.)"""
        if not input_field:
            return run_input, "run"
        idx, how = self.find(get_path(row, input_field))
        if how in ("no_value", "ambiguous"):
            return run_input, "run"
        if idx == run_input:
            return run_input, "run_checked"
        return None, "other_input"

    def find(self, value) -> tuple[int | None, str]:
        if value is None or value == "" or isinstance(value, (dict, list)):
            return None, "no_value"
        s = str(value).strip()
        if s in self.exact:
            return self.exact[s], "exact"
        n = norm_text(s)
        if n in self.normal:
            return self.normal[n], "normalized"
        u = norm_url(s)
        if u and u in self.urls:
            return self.urls[u], "url"
        # A whole URL piece equal to an input: ".../quote/SPY/" answers "SPY" (too short for containment).
        if u:
            hits = {self.normal[part] for part in _url_parts(s) if part in self.normal}
            if len(hits) == 1:
                return hits.pop(), "url_part"
            if len(hits) > 1:
                return None, "ambiguous"
        # Unique containment: "284882215" inside ".../id284882215", or "AAPL" inside "AAPL - Apple Inc."
        hits = set()
        for cand, i in self.normal.items():
            short, long_ = (n, cand) if len(n) <= len(cand) else (cand, n)
            if len(short) >= MIN_CONTAIN and _contains(long_, short):
                hits.add(i)
                if len(hits) > 1:
                    return None, "ambiguous"
        if hits:
            return hits.pop(), "contains"
        return None, "none"

    def link(self, rows: list, input_field: str | None, run_input: int | None = None) -> list[Linked]:
        out = []
        for row in rows:
            if not isinstance(row, dict):
                out.append(Linked({"_value": row}, run_input, "run" if run_input is not None else "not_object"))
                continue
            if run_input is not None:
                idx, how = self.for_run(row, input_field, run_input)
                out.append(Linked(row, idx, how))
                continue
            if not input_field:
                out.append(Linked(row, None, "no_input_field"))
                continue
            idx, how = self.find(get_path(row, input_field))
            out.append(Linked(row, idx, how))
        return out


def flatten_items(items: list, rows_path: str | None) -> list:
    """Apify: `rows` points inside each dataset item (one item per search holding a list of results)."""
    if not rows_path:
        return items
    out = []
    for it in items:
        out.extend(extract_rows(it, rows_path))
    return out


def extract_rows(output, rows_path: str | None) -> list:
    """Rows from what a scraper returned: a list, or a list deeper inside (`rows = "data.items"`)."""
    data = get_path(output, rows_path) if rows_path else output
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    return []
