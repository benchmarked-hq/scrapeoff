"""`scrapeoff init`: write a starting scrapeoff.toml from the output of one scraper (fields, types, key, map)."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .config import FieldSpec
from .fields import check, is_filler

MAX_ROWS = 5000          # rows read from the sample
MAX_DEPTH = 3            # dotted path segments inside a row
MAX_FIELDS = 25
MIN_PRESENCE = 0.20      # a path must have a value in this share of rows to become a field
SURE = 0.95              # share needed for a type, a key, "required"

_MONEY_HINT = re.compile(r"price|cost|amount|fee", re.I)
_REQUIRED_HINT = re.compile(r"^(title|name|headline)$|_(title|name)$")
_NUM_STR = re.compile(r"^[-+]?\d[\d.,\s']*$")
_MONEY_STR = re.compile(r"^[^\d\-+]{0,6}[-+]?\d[\d.,\s']*[^\d]{0,6}$")


def _words(s: str) -> str:
    """Keep only characters that are safe inside TOML text and not lone surrogates."""
    return s.encode("utf-8", "replace").decode("utf-8", "replace")


def _q(s: str) -> str:
    """A correctly quoted TOML basic string (quotes, backslashes, control characters, unicode)."""
    return json.dumps(_words(s), ensure_ascii=False).replace("\x7f", "\\u007f")


def _snake(seg: str) -> str:
    """Last path segment as a safe field name: [a-z0-9_] only, accents dropped, camelCase split."""
    s = unicodedata.normalize("NFKD", seg)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", s)
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    return s or "field"


def _usable_key(k) -> bool:
    """A dict key we can address with a dotted path."""
    return isinstance(k, str) and k != "" and "." not in k


def _list_of_dicts(v) -> bool:
    return isinstance(v, list) and any(isinstance(x, dict) for x in v)


def _find_rows(data) -> tuple[list[dict], str | None]:
    """Rows from a list, or from the first list of objects at depth 1 or 2 (with its dotted path)."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)], None
    if isinstance(data, dict):
        for k, v in data.items():
            if _usable_key(k) and _list_of_dicts(v):
                return [x for x in v if isinstance(x, dict)], k
        for k, v in data.items():
            if _usable_key(k) and isinstance(v, dict):
                for k2, v2 in v.items():
                    if _usable_key(k2) and _list_of_dicts(v2):
                        return [x for x in v2 if isinstance(x, dict)], f"{k}.{k2}"
    return [], None


def _load_rows(sample: Path) -> tuple[list[dict], str | None]:
    """Read the sample (JSON list, JSON object holding a list, or JSONL); at most MAX_ROWS rows."""
    try:
        text = sample.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ValueError(f"sample file not found: {sample}") from None
    except UnicodeDecodeError:
        raise ValueError(f"{sample.name} is not UTF-8 text") from None
    if not text.strip():
        raise ValueError(f"{sample.name} is empty")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        rows = []
        for n, line in enumerate(text.split("\n"), 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                raise ValueError(f"{sample.name} is not JSON (line {n} cannot be read)") from None
            if not isinstance(obj, dict):
                raise ValueError(f"{sample.name} line {n}: each line must be an object like {{...}}")
            rows.append(obj)
            if len(rows) >= MAX_ROWS:
                break
        return rows, None
    rows, path = _find_rows(data)
    if not rows:
        raise ValueError(f"{sample.name}: found no list of objects (rows) to learn fields from")
    return rows[:MAX_ROWS], path


def _flatten(obj: dict, prefix: tuple = ()) -> dict[str, object]:
    """Dotted path -> value. Dicts are walked (depth <= MAX_DEPTH); a list of scalars is one value; lists of dicts are skipped."""
    out: dict[str, object] = {}
    for k, v in obj.items():
        if not _usable_key(k):
            continue
        parts = prefix + (k,)
        if isinstance(v, dict):
            if len(parts) < MAX_DEPTH:
                out.update(_flatten(v, parts))
        elif isinstance(v, list):
            if not v:
                out[".".join(parts)] = None
            elif all(not isinstance(x, (dict, list)) for x in v):
                out[".".join(parts)] = ", ".join(str(x) for x in v)
        else:
            out[".".join(parts)] = v
    return out


def _is_number_like(v) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    return isinstance(v, str) and bool(_NUM_STR.match(v.strip()))


def _passes(kind: str, v) -> bool:
    """Does one value look like this type? Uses fields.check, plus a strictness test so "Level 2 nurse" is not a number."""
    ok, _ = check(v, FieldSpec("x", kind))
    if not ok:
        return False
    if kind == "bool":
        return isinstance(v, bool) or str(v).strip().casefold() in {"true", "false"}
    if kind == "number":
        return _is_number_like(v)
    if kind == "money":
        return isinstance(v, (int, float)) and not isinstance(v, bool) or (isinstance(v, str) and bool(_MONEY_STR.match(v.strip())))
    return True


def _infer_type(last: str, values: list) -> str:
    """bool, money (only if the name says price/cost/amount/fee), number, url, date, else text; needs 95% of values."""
    kinds = ["bool"] + (["money"] if _MONEY_HINT.search(last) else []) + ["number", "url", "date"]
    for kind in kinds:
        good = sum(1 for v in values if _passes(kind, v))
        if values and good / len(values) >= SURE:
            return kind
    return "text"


def _key_tier(name: str) -> int | None:
    """How much a field name looks like a row key: 0 best (id), 1 (..._id), 2 (url/link); None = not key-like."""
    if name in {"id", "key", "asin", "sku", "slug", "uuid", "guid"}:
        return 0
    if name.endswith(("_id", "_key", "_sku", "_slug")) or name in {"jobkey", "itemid", "productid"}:
        return 1
    if name in {"url", "link", "permalink", "href"}:
        return 2
    return None


def init_config(sample: Path, out: Path, force: bool = False) -> str:
    """Write a starting scrapeoff.toml learned from one scraper's output and return its text."""
    sample, out = Path(sample), Path(out)
    if out.exists() and not force:
        raise FileExistsError(f"{out} already exists (use --force to overwrite)")
    rows, rows_path = _load_rows(sample)
    total = len(rows)

    # path -> non-empty values seen, in first-seen order
    seen: dict[str, list] = {}
    for r in rows:
        for p, v in _flatten(r).items():
            seen.setdefault(p, [])
            if not is_filler(v):
                seen[p].append(v)
    ranked = sorted(((p, vs) for p, vs in seen.items() if vs and len(vs) / total >= MIN_PRESENCE),
                    key=lambda t: (-len(t[1]), t[0].count(".")))[:MAX_FIELDS]
    if not ranked:
        raise ValueError(f"{sample.name}: no field has a value in at least {int(MIN_PRESENCE * 100)}% of the rows")

    # our names: last segment in snake_case, a numeric suffix on clashes
    fields: list[dict] = []
    used: set[str] = set()
    for path, vs in ranked:
        base = _snake(path.rsplit(".", 1)[-1])
        name, n = base, 2
        while name in used:
            name, n = f"{base}_{n}", n + 1
        used.add(name)
        fields.append({"name": name, "path": path, "n": len(vs), "values": vs,
                       "type": _infer_type(path.rsplit(".", 1)[-1], vs)})

    # key: a key-like name, present in >= 95% of rows, unique across rows
    key = None
    repeats = None
    cands = sorted((f for f in fields if _key_tier(f["name"]) is not None and f["n"] / total >= SURE),
                   key=lambda f: _key_tier(f["name"]))
    for f in cands:
        if len({str(v) for v in f["values"]}) == len(f["values"]):
            key = f
            break
    if key is None and cands:
        repeats = cands[0]["name"]
    mode = "detail" if key else "list"
    if key:
        if key["type"] in ("number", "date", "bool"):
            key["type"] = "text"
        mode_note = f"# detail: `{key['name']}` is different on every row, so one row per input is expected"
        key_line = f'key = {_q(key["name"])}'
    else:
        if repeats:
            why = f"`{repeats}` repeats between rows"
        elif cands:
            why = "no id-like field is filled in nearly every row"
        else:
            why = "no id-like field (id, key, asin, sku, slug, url) found"
        mode_note = f"# list: {why}, so several rows per input are assumed"
        key_line = f"# key = \"...\"   # no key found: add one to compare rows between scrapers"

    lines = ["# Written by `scrapeoff init`: a starting point. Check the types, then edit the lines marked below.",
             "config_version = 1", "",
             "[bench]",
             f'name = {_q(re.sub(r"[_-]+", " ", sample.stem).strip() or "my benchmark")}',
             '# inputs.txt: one input per line (a url, a search term...). Create it next to this file; use 20 or more.',
             'inputs = "inputs.txt"',
             f'mode = "{mode}"',
             mode_note,
             key_line,
             "repeats = 2",
             "repeat_delay_s = 600",
             "timeout_s = 900", "",
             "[fields]"]
    for f in fields:
        attrs = [f'type = "{f["type"]}"']
        is_key = key is not None and f is key
        title_like = bool(_REQUIRED_HINT.search(f["name"])) and f["n"] / total >= SURE
        if is_key or title_like:
            attrs.append("required = true")
        lines.append(f'{f["name"]} = {{ {", ".join(attrs)} }}')
    mapped = [f for f in fields if f["path"] != f["name"]]
    lines += ["", "[[scraper]]", 'name = "mine"',
              '# Edit: the command that runs your scraper; {input} is replaced by one line of inputs.txt.',
              'command = ["python3", "my_scraper.py", "{input}"]',
              '# input_field = "query"   # edit: which field of a row says which input it answers']
    if rows_path:
        lines.append(f"rows = {_q(rows_path)}")
    if mapped:
        lines.append("map = { " + ", ".join(f'{f["name"]} = {_q(f["path"])}' for f in mapped) + " }")
    lines += ["", "# Edit: add a second [[scraper]] block here (the one you compare against), with its own",
              "# command or apify = \"user/actor\", and a map for its field paths.", ""]
    text = "\n".join(lines)
    out.write_text(text, encoding="utf-8")
    return text
