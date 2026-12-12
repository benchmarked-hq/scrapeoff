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
    s = v if type(v) is str else str(v)
    if s.isascii():
        return " ".join(s.lower().split())
    return " ".join(s.casefold().split())


def key_suffix(values) -> str:
    """The extra parts of a composite key, normalized and joined, appended to the first part's key text."""
    return "".join("\x1f" + ("" if v is None else norm_text(v)) for v in values)


_URL_START_RE = re.compile(r"^(?:https?:)?//|^www\.", re.I)
_TOKEN_RE = re.compile(r"\d+|[^\W\d_]+")


def norm_url(v) -> str | None:
    s = (v if type(v) is str else str(v)).strip()
    if not _URL_START_RE.match(s):
        return None
    if s[:4].lower() == "www.":
        s = "//" + s
    p = urlsplit(s)
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)] if p.query else []
    path = p.path.rstrip("/")
    frag = ("#" + p.fragment.rstrip("/")) if p.fragment.startswith(("/", "!/")) else ""
    return host + path + ("?" + urlencode(sorted(q)) if q else "") + frag


def _contains(long_: str, short: str) -> bool:
    """`short` inside `long_` as a whole token: digits may touch letters ("id284882215"), not other digits."""
    if short not in long_:
        return False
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
        same_as_exact = True
        exact = self.exact
        normal = self.normal
        urls = self.urls
        for i, inp in enumerate(inputs):
            for val in (inp.value, inp.key):
                if not val:
                    continue
                if val not in exact:
                    exact[val] = i
                if val.isascii() and " " not in val and "\t" not in val and "\n" not in val and "\r" not in val:
                    n = val.lower()
                    if n != val:
                        same_as_exact = False
                else:
                    n = norm_text(val)
                    if n != val:
                        same_as_exact = False
                if n not in normal:
                    normal[n] = i
                if val[0] in "hHwW/" and ("://" in val or val[:2] == "//" or val[:4].lower() == "www."):
                    u = norm_url(val)
                    if u and u not in urls:
                        urls[u] = i
        if same_as_exact:
            # All inputs are already normalized: share one dict to halve Linker memory on 100k inputs
            self.normal = self.exact
        self._rule_cache: dict[tuple[str, str], tuple[int | None, str]] = {}
        self._rule_rx: dict[str, re.Pattern] = {}
        self._by_len: list[tuple[str, int]] | None = None
        self._idx_built = False
        self._by_anchor: dict[str, list[tuple[str, int]]] = {}
        self._by_token: dict[str, list[tuple[str, int]]] = {}
        self._no_token_cands: list[tuple[str, int]] = []

    def _build_token_index(self) -> None:
        """Build inverted token index lazily on first containment lookup (zero cost when exact/url matches)."""
        by_anchor: dict[str, list[tuple[str, int]]] = {}
        by_token: dict[str, list[tuple[str, int]]] = {}
        no_tok: list[tuple[str, int]] = []
        findall = _TOKEN_RE.findall
        for cand, i in self.normal.items():
            lc = len(cand)
            if lc < MIN_CONTAIN:
                continue
            toks = findall(cand)
            if not toks:
                no_tok.append((cand, i))
                continue
            if len(toks) == 1 and toks[0] == cand:
                # Single-token candidate equal to itself: already in self.normal (checked via t in self.normal),
                # and has no strictly shorter token so no shorter n can match inside it.
                continue
            anchor = max(toks, key=len)
            by_anchor.setdefault(anchor, []).append((cand, i))
            for t in set(toks):
                by_token.setdefault(t, []).append((cand, i))
        self._by_anchor = by_anchor
        self._by_token = by_token
        self._no_token_cands = no_tok
        self._idx_built = True

    def find_rule(self, value, rule: str) -> tuple[int | None, str]:
        """Link by a scraper's own `link` rule (`prefix`, `contains`, `regex:<pattern>`); if the rule finds nothing, the normal search runs."""
        if value is None or value == "" or isinstance(value, (dict, list)):
            return None, "no_value"
        key = (rule, value if type(value) is str else str(value))
        hit = self._rule_cache.get(key)
        if hit is None:
            hit = self._find_rule(key[1], rule)
            if len(self._rule_cache) < 200_000:
                self._rule_cache[key] = hit
        if hit[0] is not None:
            return hit
        return self.find(value)

    def find_many(self, values: list, rule: str | None = None) -> list[int]:
        """A list value (one row answers several inputs, e.g. `matchedKeywords`): each element is linked on its own
        (with the `link` rule, if any); the distinct inputs found, in list order."""
        out: list[int] = []
        for v in values:
            if v is None or isinstance(v, (dict, list)):
                continue
            idx = (self.find_rule(v, rule) if rule else self.find(v))[0]
            if idx is not None and idx not in out:
                out.append(idx)
        return out

    def _find_rule(self, s: str, rule: str) -> tuple[int | None, str]:
        if rule.startswith("regex:"):
            rx = self._rule_rx.get(rule)
            if rx is None:
                rx = self._rule_rx[rule] = re.compile(rule[6:])
            m = rx.search(s)
            if not m:
                return None, "none"
            part = m.group(1) if rx.groups else m.group(0)
            if part is None:
                return None, "none"
            idx, how = self.find(part)
            return idx, ("rule" if idx is not None else how)
        if self._by_len is None:
            self._by_len = sorted(self.normal.items(), key=lambda kv: -len(kv[0]))
        n = norm_text(s)
        for cand, i in self._by_len:
            if not cand:
                continue
            if rule == "prefix":
                if n.startswith(cand) and (len(n) == len(cand) or not n[len(cand)].isalnum()):
                    return i, "rule"
            elif cand in n:
                return i, "rule"
        return None, "none"

    def for_run(self, row: dict, input_field: str | None, run_input: int, rule: str | None = None) -> tuple[int | None, str]:
        """A run made for one input: its rows answer that input, unless the row itself names another one.
        (Found 9 Dec 2026: a scraper given one app's page returned a different app; it counted as resolved.)"""
        if not input_field:
            return run_input, "run"
        value = get_path(row, input_field)
        if isinstance(value, list):
            found = self.find_many(value, rule)
            if not found:
                return run_input, "run"
            return (run_input, "run_checked") if run_input in found else (None, "other_input")
        idx, how = self.find_rule(value, rule) if rule else self.find(value)
        if how in ("no_value", "ambiguous"):
            return run_input, "run"
        if idx == run_input:
            return run_input, "run_checked"
        return None, "other_input"

    def find(self, value) -> tuple[int | None, str]:
        if value is None or value == "":
            return None, "no_value"
        tv = type(value)
        if tv is str:
            s = value.strip()
        elif tv is int or tv is float:
            s = str(value)
        elif isinstance(value, (dict, list)):
            return None, "no_value"
        else:
            s = str(value).strip()
        hit = self.exact.get(s)
        if hit is not None:
            return hit, "exact"
        n = norm_text(s)
        hit = self.normal.get(n)
        if hit is not None:
            return hit, "normalized"
        u = norm_url(s)
        if u:
            hit = self.urls.get(u)
            if hit is not None:
                return hit, "url"
        # A whole URL piece equal to an input: ".../quote/SPY/" answers "SPY" (too short for containment).
        if u:
            hits = {self.normal[part] for part in _url_parts(s) if part in self.normal}
            if len(hits) == 1:
                return hits.pop(), "url_part"
            if len(hits) > 1:
                return None, "ambiguous"
        # Unique containment: "284882215" inside ".../id284882215", or "AAPL" inside "AAPL - Apple Inc."
        if not self._idx_built:
            self._build_token_index()
        hits: set[int] = set()
        n_toks = _TOKEN_RE.findall(n)
        if not n_toks:
            # Rare punctuation-only value: fall back to direct scan
            for cand, i in self.normal.items():
                short, long_ = (n, cand) if len(n) <= len(cand) else (cand, n)
                if len(short) >= MIN_CONTAIN and _contains(long_, short):
                    hits.add(i)
                    if len(hits) > 1:
                        return None, "ambiguous"
        else:
            ln = len(n)
            uniq_toks = set(n_toks)
            normal = self.normal
            by_anchor = self._by_anchor
            # 1) Candidate input is shorter than or equal to n: every token of cand is in uniq_toks
            for t in uniq_toks:
                if len(t) >= MIN_CONTAIN:
                    ci = normal.get(t)
                    if ci is not None and ci not in hits and len(t) <= ln and _contains(n, t):
                        hits.add(ci)
                        if len(hits) > 1:
                            return None, "ambiguous"
                cands = by_anchor.get(t)
                if cands:
                    for cand, ci in cands:
                        if ci not in hits and len(cand) <= ln and _contains(n, cand):
                            hits.add(ci)
                            if len(hits) > 1:
                                return None, "ambiguous"
            for cand, ci in self._no_token_cands:
                if ci not in hits and len(cand) <= ln and _contains(n, cand):
                    hits.add(ci)
                    if len(hits) > 1:
                        return None, "ambiguous"
            # 2) n is strictly shorter than candidate input: every token of n is in T(cand)
            if ln >= MIN_CONTAIN and self._by_token:
                by_token = self._by_token
                best_list = None
                for t in uniq_toks:
                    lst = by_token.get(t)
                    if not lst:
                        best_list = None
                        break
                    if best_list is None or len(lst) < len(best_list):
                        best_list = lst
                if best_list:
                    for cand, ci in best_list:
                        if ci not in hits and ln < len(cand) and _contains(cand, n):
                            hits.add(ci)
                            if len(hits) > 1:
                                return None, "ambiguous"
        if hits:
            return hits.pop(), "contains"
        return None, "none"

    def iter_link(self, rows: list, input_field: str | None, run_input: int | None = None, rule: str | None = None):
        for row in rows:
            if not isinstance(row, dict):
                yield Linked({"_value": row}, run_input, "run" if run_input is not None else "not_object")
                continue
            if run_input is not None:
                idx, how = self.for_run(row, input_field, run_input, rule)
                yield Linked(row, idx, how)
                continue
            if not input_field:
                yield Linked(row, None, "no_input_field")
                continue
            value = get_path(row, input_field)
            if isinstance(value, list):
                found = self.find_many(value, rule)
                yield Linked(row, found[0] if found else None, "list" if found else "none")
                continue
            idx, how = self.find_rule(value, rule) if rule else self.find(value)
            yield Linked(row, idx, how)

    def link(self, rows: list, input_field: str | None, run_input: int | None = None, rule: str | None = None) -> list[Linked]:
        return list(self.iter_link(rows, input_field, run_input, rule))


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
