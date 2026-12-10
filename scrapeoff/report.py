"""report.json, schema 2 (summary only, <= 200 KB; per-input data in inputs.jsonl.gz). Rule: only additions; readers ignore unknown keys."""
from __future__ import annotations

import codecs
import gzip
import hashlib
import json
import os
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path

from .config import BATCH_PLACEHOLDERS, Config, Input, ONE_PLACEHOLDER
from .util import canonical_json, sanitize_json, sha256_of

SCHEMA = 3
ROWS_FILE = "rows.jsonl.gz"
INPUTS_FILE = "inputs.jsonl.gz"
REDACTED = "[redacted]"
_PLACEHOLDERS = BATCH_PLACEHOLDERS | {ONE_PLACEHOLDER}
_ENV_PLACEHOLDER_RE = re.compile(r"^(?:(?:Bearer|Basic|Token)\s+)?\$\{[A-Za-z_][A-Za-z0-9_]*\}$", re.I)
_SECRET_KEY = re.compile(
    r"secret|passw|api[_-]?key|apikey|private[_-]?key|bearer|credential|auth(?!or)"
    r"|(?<!max)(?<!max_)(?<!max-)(?<!num)(?<!num_)(?<!min)(?<!min_)(?<!search)(?<!search_)token(?!s\b)(?!_?(?:limit|count|budget|max|size|iz))"
    r"|cookie(?!_?(?:policy|consent|banner|mode|settings?)\b)(?!s\b)"
    r"|session(?:[_-]?(?:id|key|token|cookie|secret))?$",
    re.I,
)
_SECRET_ENV = re.compile(
    r"(?:^|_)(?:TOKEN|SECRET|PASSW\w*|API_?KEY|APIKEY|AUTH(?!OR)(?!_SOCK$)|COOKIE|BEARER|PRIVATE_KEY)(?:$|_)",
    re.I,
)
_PROXY_ENV = re.compile(r"(?:^|_)PROXY(?:_URL)?$", re.I)
_NON_SECRET_ENV = frozenset(("XAUTHORITY", "SSH_AUTH_SOCK"))


class SecretInOutput(RuntimeError):
    pass


def redact(obj):
    """Copy of a config with the values of secret-looking keys replaced. Returns (copy, how many replaced)."""
    n = 0

    def walk(o):
        nonlocal n
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if k in ("map", "fields"):   # field names and paths, never secrets (9 Dec 2026: `author` was redacted)
                    out[k] = v
                elif (
                    _SECRET_KEY.search(str(k))
                    and isinstance(v, str)
                    and v != ""
                    and v.strip() not in _PLACEHOLDERS
                    and not _ENV_PLACEHOLDER_RE.fullmatch(v.strip())
                ):
                    out[k] = REDACTED
                    n += 1
                else:
                    out[k] = walk(v)
            return out
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o

    return walk(obj), n


def secrets_from_env(env=None) -> list[str]:
    env = os.environ if env is None else env
    out: list[str] = []
    for k, v in env.items():
        if not isinstance(v, str) or len(v) < 12 or k in _NON_SECRET_ENV:
            continue
        if _SECRET_ENV.search(k):
            out.append(v)
        elif _PROXY_ENV.search(k) and "://" in v and "@" in v:
            out.append(v)
    return out


def redact_secrets_in_text(text: str, env=None) -> str:
    """Replace any secret environment variable values in text with REDACTED."""
    for s in secrets_from_env(env):
        if s in text:
            text = text.replace(s, REDACTED)
    return text


def redact_secrets_in_bytes(data: bytes, env=None) -> bytes:
    """Replace any secret environment variable values in raw or gzipped bytes with REDACTED."""
    secrets = secrets_from_env(env)
    if not secrets:
        return data
    is_gz = data[:2] == b"\x1f\x8b"
    raw = gzip.decompress(data) if is_gz else data
    changed = False
    rb = REDACTED.encode("utf-8")
    for s in secrets:
        sb = s.encode("utf-8")
        if sb in raw:
            raw = raw.replace(sb, rb)
            changed = True
    if not changed:
        return data
    return gzip.compress(raw, mtime=0) if is_gz else raw


def assert_no_secrets(texts: dict[str, str | bytes], env=None) -> None:
    """Refuse to write when any output holds the value of a secret environment variable."""
    secrets = secrets_from_env(env)
    if not secrets:
        return
    # the rows file is gzip: look inside it, not at the compressed bytes
    texts = {n: gzip.decompress(t) if isinstance(t, bytes) and t[:2] == b"\x1f\x8b" else t for n, t in texts.items()}
    for secret in secrets:
        sb = secret.encode()
        for name, t in texts.items():
            if (sb in t) if isinstance(t, bytes) else (secret in t):
                raise SecretInOutput(f"refusing to write {name}: it contains the value of a secret environment variable")


def rows_bytes(rows: list[dict]) -> bytes:
    return gzip.compress("\n".join(canonical_json(x) for x in rows).encode(), mtime=0)


class StreamingRowsWriter:
    """Stream linked rows directly to a gzipped JSONL file on disk while hashing file + per-run fingerprints and scanning secrets."""

    def __init__(self, path: Path, env=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("wb")
        self._comp = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=16 + zlib.MAX_WBITS)
        self._file_hash = hashlib.sha256()
        self._secrets = [s.encode("utf-8") for s in secrets_from_env(env)]
        self.secret_found = False
        self.total_rows = 0
        self.run_fps: dict[int, str] = {}
        self.run_counts: dict[int, int] = {}
        self._closed = False

    def _emit_chunk(self, raw_b: bytes) -> None:
        if self._secrets and not self.secret_found:
            for sb in self._secrets:
                if sb in raw_b:
                    self.secret_found = True
                    break
        c = self._comp.compress(raw_b)
        if c:
            self._file_hash.update(c)
            self._fh.write(c)

    def write_run(self, run_idx: int, scraper: str, repeat: int, linked_iter) -> dict:
        """Stream one run's linked rows to disk and return link_stats dict."""
        from collections import Counter
        canon = canonical_json
        compact = _safe_compact
        scraper_j = compact(scraper)
        run_hash = hashlib.sha256()
        run_hash.update(b"[")
        by_method: Counter = Counter()
        inputs_hit: set[int] = set()
        n_rows = 0
        n_linked = 0
        buf: list[str] = []
        append = buf.append
        first_global = self.total_rows == 0
        for item in linked_iter:
            row_j = canon(item.row)
            if n_rows:
                run_hash.update(b",")
            run_hash.update(row_j.encode("utf-8"))
            inp_idx = item.input_index
            by_method[item.method] += 1
            if inp_idx is not None:
                n_linked += 1
                inputs_hit.add(inp_idx)
            prefix = "" if first_global else "\n"
            first_global = False
            append(
                f'{prefix}{{"input_index":{"null" if inp_idx is None else inp_idx},'
                f'"link":{compact(item.method)},"repeat":{repeat},"row":{row_j},'
                f'"run":{run_idx},"scraper":{scraper_j}}}'
            )
            n_rows += 1
            self.total_rows += 1
            if len(buf) >= 1024:
                self._emit_chunk("".join(buf).encode("utf-8"))
                buf.clear()
        if buf:
            self._emit_chunk("".join(buf).encode("utf-8"))
            buf.clear()
        run_hash.update(b"]")
        self.run_fps[run_idx] = "sha256:" + run_hash.hexdigest()
        self.run_counts[run_idx] = n_rows
        return {
            "rows": n_rows,
            "linked": n_linked,
            "inputs_with_rows": len(inputs_hit),
            "by_method": dict(sorted(by_method.items())),
        }

    def close(self) -> tuple[str, int, dict[int, str], bool]:
        if not self._closed:
            self._closed = True
            tail = self._comp.flush()
            if tail:
                self._file_hash.update(tail)
                self._fh.write(tail)
            self._fh.close()
        return "sha256:" + self._file_hash.hexdigest(), self.total_rows, self.run_fps, self.secret_found

    def abort(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._fh.close()
            except OSError:
                pass
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def redact_gz_file(src: Path, dst: Path, env=None) -> None:
    """Stream-redact any secret environment variable values from gzipped `src` into gzipped `dst` in O(1) RAM."""
    secrets = [s.encode("utf-8") for s in secrets_from_env(env)]
    if not secrets:
        if src.resolve() != dst.resolve():
            dst.write_bytes(src.read_bytes())
        return
    rb = REDACTED.encode("utf-8")
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    comp = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=16 + zlib.MAX_WBITS)
    tmp_dst = dst.parent / f".{dst.name}.red.tmp"
    buf = b""
    with src.open("rb") as fin, tmp_dst.open("wb") as fout:
        while True:
            chunk = fin.read(65536)
            if not chunk:
                break
            buf += dec.decompress(chunk)
            if b"\n" not in buf:
                continue
            head, buf = buf.rsplit(b"\n", 1)
            head += b"\n"
            for sb in secrets:
                if sb in head:
                    head = head.replace(sb, rb)
            c = comp.compress(head)
            if c:
                fout.write(c)
        buf += dec.flush()
        if buf:
            for sb in secrets:
                if sb in buf:
                    buf = buf.replace(sb, rb)
            c = comp.compress(buf)
            if c:
                fout.write(c)
        tail = comp.flush()
        if tail:
            fout.write(tail)
    tmp_dst.replace(dst)


def read_rows(path: Path) -> tuple[list[dict], str]:
    data = path.read_bytes()
    rows = [json.loads(l) for l in gzip.decompress(data).decode().split("\n") if l]
    return rows, sha256_of(data)


def run_fingerprints(rows: list[dict]) -> dict[int, str]:
    """Per run: sha256 of its rows as the scraper gave them (after `rows` flattening), in order."""
    hashes: dict[int, hashlib._Hash] = {}
    for r in rows:
        rn = r["run"]
        h = hashes.get(rn)
        if h is None:
            h = hashlib.sha256()
            h.update(b"[")
            hashes[rn] = h
        else:
            h.update(b",")
        h.update(canonical_json(r["row"]).encode("utf-8"))
    out = {}
    for rn, h in hashes.items():
        h.update(b"]")
        out[rn] = "sha256:" + h.hexdigest()
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class InputsView:
    """Lightweight in-memory view of per-input data for rendering HTML/Markdown without inflating report.json."""

    __slots__ = ("values", "unresolved")

    def __init__(self, values: list[str] | dict[int, str], unresolved: dict[str, tuple[int, list[dict]]]):
        self.values = values
        self.unresolved = unresolved

    def get_value(self, index: int) -> str | None:
        v = self.values
        if isinstance(v, list):
            return v[index] if 0 <= index < len(v) else None
        return v.get(index)


class ReportDoc(dict):
    """Schema-2 report dict carrying transient sidecar bytes/view for write_all/render_html without serializing them."""

    __slots__ = ("_inputs_blob", "_inputs_view", "_evidence_blob")

    def __init__(self, *args, inputs_blob: bytes | None = None, inputs_view: InputsView | None = None,
                 evidence_blob: bytes | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._inputs_blob = inputs_blob
        self._inputs_view = inputs_view
        self._evidence_blob = evidence_blob


def build_inputs_blob(cfg_inputs: list[Input], scraper_inputs: dict[str, object],
                      page_inputs: dict[str, list] | None = None) -> tuple[bytes, str]:
    """Stream-encode per-input values and per-scraper statuses (and page-mode per-page data) into gzipped JSONL + its sha256."""
    page_inputs = page_inputs or {}
    comp = zlib.compressobj(level=1, method=zlib.DEFLATED, wbits=16 + zlib.MAX_WBITS)
    file_hash = hashlib.sha256()
    chunks: list[bytes] = []
    compact = _safe_compact
    snames = list(scraper_inputs)
    # Pre-unpack CompactInputs arrays or plain lists for fast inner loop
    s_fast = []
    for name in snames:
        si = scraper_inputs[name]
        key_prefix = f"{compact(name)}:"
        if hasattr(si, "resolved") and hasattr(si, "good_rows"):
            s_fast.append((True, key_prefix, si.resolved, si.good_rows, si.rows, si.errors, si.duration_s, si.repeats, bool(si.errors), bool(si.duration_s), getattr(si, "gone", None)))
        else:
            s_fast.append((False, key_prefix, si))

    lines: list[str] = []
    append = lines.append
    n_inputs = len(cfg_inputs)
    for i in range(n_inputs):
        inp = cfg_inputs[i]
        val_s = compact(inp.value)
        key_part = f',"key":{compact(inp.key)}' if inp.key is not None else ""
        sparts: list[str] = []
        for entry in s_fast:
            if entry[0]:
                _, kp, res, good, rows, errs, durs, rep_n, has_e, has_d, gone_ba = entry
                r = res[i]
                if gone_ba is not None and gone_ba[i]:
                    st = "gone"
                else:
                    st = "resolved" if r == rep_n else ("partial" if r else "missed")
                es = compact(errs[i]) if (has_e and i in errs) else "[]"
                ds = compact(durs[i]) if (has_d and i in durs) else "null"
                sparts.append(f'{kp}{{"duration_s":{ds},"errors":{es},"good_rows":{good[i]},"resolved":{r},"rows":{rows[i]},"state":"{st}"}}')
            else:
                _, kp, lst = entry
                item = lst[i] if i < len(lst) else {}
                es = compact(item.get("errors", []))
                ds = compact(item.get("duration_s"))
                r = item.get("resolved", 0)
                g = item.get("good_rows", 0)
                rw = item.get("rows", 0)
                st = compact(item.get("state", "missed"))
                sparts.append(f'{kp}{{"duration_s":{ds},"errors":{es},"good_rows":{g},"resolved":{r},"rows":{rw},"state":{st}}}')
        if page_inputs:
            pg = {n: lst[i] for n, lst in page_inputs.items() if i < len(lst) and lst[i] is not None}
            if pg:
                key_part += f',"page":{compact(pg)}'
        append(f'{{"index":{i}{key_part},"scrapers":{{{",".join(sparts)}}},"value":{val_s}}}\n')
        if len(lines) >= 2048:
            raw_b = "".join(lines).encode("utf-8")
            lines.clear()
            c = comp.compress(raw_b)
            if c:
                file_hash.update(c)
                chunks.append(c)
    if lines:
        raw_b = "".join(lines).encode("utf-8")
        lines.clear()
        c = comp.compress(raw_b)
        if c:
            file_hash.update(c)
            chunks.append(c)
    tail = comp.flush()
    if tail:
        file_hash.update(tail)
        chunks.append(tail)
    return b"".join(chunks), "sha256:" + file_hash.hexdigest()


_JSON_DECODER = json.JSONDecoder()
_RAW_DECODE = _JSON_DECODER.raw_decode
_SCAN_ONCE = _JSON_DECODER.scan_once


def _iter_gz_jsonl(path: Path, *, hash_file: bool = False):
    """Stream-parse a gzipped JSONL file line by line; returns file sha256 if hash_file=True."""
    file_hash = hashlib.sha256() if hash_file else None
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    utf8_dec = codecs.getincrementaldecoder("utf-8")()
    scan_once = _SCAN_ONCE
    raw_decode = _RAW_DECODE
    buf = ""
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            if file_hash is not None:
                file_hash.update(chunk)
            text = utf8_dec.decode(dec.decompress(chunk), False)
            if not text:
                continue
            buf += text
            if "\n" not in buf:
                continue
            lines = buf.split("\n")
            buf = lines.pop()
            for line in lines:
                if line:
                    try:
                        yield scan_once(line, 0)[0]
                    except StopIteration:
                        yield raw_decode(line, 0)[0]
        tail = utf8_dec.decode(dec.flush(), True)
        if tail:
            buf += tail
        if buf:
            for line in buf.split("\n"):
                if line:
                    try:
                        yield scan_once(line, 0)[0]
                    except StopIteration:
                        yield raw_decode(line, 0)[0]
    return ("sha256:" + file_hash.hexdigest()) if file_hash is not None else ""


def read_inputs_for_verify(path: Path, scraper_names: list[str]) -> tuple[str, list[Input], dict[str, str], int, bool]:
    """Stream inputs.jsonl.gz once: returns (file_fp, inputs, per_scraper_hashes, count, valid_structure)."""
    inputs: list[Input] = []
    inputs_app = inputs.append
    n_scrapers = len(scraper_names)
    hash_objs = [hashlib.sha256() for _ in range(n_scrapers)]
    bufs: list[list[str]] = [[] for _ in range(n_scrapers)]
    buf_apps = [b.append for b in bufs]
    valid = True
    canon = canonical_json
    file_hash = hashlib.sha256()
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    utf8_dec = codecs.getincrementaldecoder("utf-8")()
    scan_once = _SCAN_ONCE
    raw_decode = _RAW_DECODE
    s_range = tuple(range(n_scrapers))
    buf = ""
    idx = 0

    def _process_lines(lines: list[str]) -> None:
        nonlocal idx, valid
        for line in lines:
            if not line:
                continue
            try:
                obj = scan_once(line, 0)[0]
            except StopIteration:
                obj = raw_decode(line, 0)[0]
            if type(obj) is not dict or obj.get("index") != idx or "value" not in obj:
                valid = False
                idx += 1
                continue
            val = obj["value"]
            if type(val) is not str:
                valid = False
                val = str(val)
            key = obj.get("key")
            inputs_app(Input(val, None if key is None else str(key)))
            if n_scrapers:
                sc = obj.get("scrapers")
                if type(sc) is not dict:
                    valid = False
                else:
                    for si in s_range:
                        sd = sc.get(scraper_names[si])
                        if type(sd) is not dict:
                            valid = False
                            continue
                        try:
                            r = sd["resolved"]
                            g = sd["good_rows"]
                            rw = sd["rows"]
                            st = sd["state"]
                            errs = sd["errors"]
                            dur = sd["duration_s"]
                        except KeyError:
                            valid = False
                            continue
                        if (
                            type(r) is not int or type(g) is not int or type(rw) is not int
                            or type(st) is not str or type(errs) is not list
                        ):
                            valid = False
                            continue
                        if not errs and dur is None:
                            buf_apps[si](f"{idx}\t{r}\t{g}\t{rw}\t{st}\t[]\tnull\n")
                        else:
                            buf_apps[si](f"{idx}\t{r}\t{g}\t{rw}\t{st}\t{canon(errs)}\t{canon(dur)}\n")
            idx += 1
        for si in s_range:
            if bufs[si]:
                hash_objs[si].update("".join(bufs[si]).encode("utf-8"))
                bufs[si].clear()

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
            _process_lines(lines)
        tail = utf8_dec.decode(dec.flush(), True)
        if tail:
            buf += tail
        if buf:
            _process_lines(buf.split("\n"))
    for si in s_range:
        if bufs[si]:
            hash_objs[si].update("".join(bufs[si]).encode("utf-8"))
            bufs[si].clear()
    return (
        "sha256:" + file_hash.hexdigest(),
        inputs,
        {scraper_names[si]: "sha256:" + hash_objs[si].hexdigest() for si in s_range},
        idx,
        valid,
    )


def read_inputs_for_views(path: Path, scraper_names: list[str], cap: int = 50,
                          need_indices: set[int] | None = None) -> InputsView:
    """Stream inputs.jsonl.gz once, keeping only unresolved summaries (capped) + needed input strings."""
    values: dict[int, str] = {}
    totals: dict[str, int] = {n: 0 for n in scraper_names}
    tops: dict[str, list[dict]] = {n: [] for n in scraper_names}
    need = need_indices or set()
    gen = _iter_gz_jsonl(path, hash_file=False)
    for obj in gen:
        if not isinstance(obj, dict):
            continue
        idx = obj.get("index")
        if not isinstance(idx, int) or isinstance(idx, bool):
            continue
        val = obj.get("value")
        val_s = str(val) if val is not None else None
        if idx in need and val_s is not None:
            values[idx] = val_s
        sc = obj.get("scrapers")
        if isinstance(sc, dict):
            for n in scraper_names:
                sd = sc.get(n)
                if isinstance(sd, dict) and sd.get("state") not in ("resolved", "gone"):
                    totals[n] += 1
                    if len(tops[n]) < cap:
                        item = dict(sd)
                        item["index"] = idx
                        tops[n].append(item)
                        if val_s is not None:
                            values[idx] = val_s
    return InputsView(values, {n: (totals[n], tops[n]) for n in scraper_names})


def _make_inputs_view(cfg_inputs: list[Input], scraper_inputs: dict[str, object], cap: int = 50) -> InputsView:
    """Build lightweight in-memory InputsView from CompactInputs or list[dict] (only keeps <= cap unresolved items)."""
    unresolved: dict[str, tuple[int, list[dict]]] = {}
    for name, si in scraper_inputs.items():
        if hasattr(si, "unresolved_summary"):
            unresolved[name] = si.unresolved_summary(cap)
        elif isinstance(si, list):
            bad = [x for x in si if isinstance(x, dict) and x.get("state") not in ("resolved", "gone")]
            unresolved[name] = (len(bad), bad[:cap])
        else:
            unresolved[name] = (0, [])
    return InputsView([i.value for i in cfg_inputs], unresolved)


def _ci_attestation(rows_fp: str, inputs_file_fp: str, env=None) -> dict | None:
    """Detect public GitHub Actions CI and record verifiable attestation metadata."""
    e = os.environ if env is None else env
    if str(e.get("GITHUB_ACTIONS", "")).lower() != "true":
        return None
    repo = e.get("GITHUB_REPOSITORY")
    run_id = e.get("GITHUB_RUN_ID")
    if not repo or not run_id:
        return None
    out = {
        "provider": "github-actions",
        "repository": str(repo),
        "run_id": str(run_id),
        "rows_fingerprint": rows_fp,
        "inputs_file_fingerprint": inputs_file_fp,
    }
    if e.get("GITHUB_SHA"):
        out["sha"] = str(e["GITHUB_SHA"])
    if e.get("GITHUB_WORKFLOW"):
        out["workflow"] = str(e["GITHUB_WORKFLOW"])
    return out


def build_from_eval(cfg: Config, doc: dict, rows_fp: str, row_count: int, run_fps: dict[int, str], m: dict,
                    *, env=None, evidence_items: list[dict] | None = None) -> ReportDoc:
    """Assemble Schema-2 summary report.json dict (<= 200 KB) + sidecar inputs.jsonl.gz blob."""
    empty_fp = sha256_of([])
    config, n_red = redact(cfg.raw)
    runs = []
    for i, r in enumerate(doc["runs"]):
        d = dict(r)
        d["index"] = i
        d["rows_fingerprint"] = run_fps.get(i, empty_fp)
        runs.append(d)
    kinds = {s.name: s.kind for s in cfg.scrapers}
    scrapers = {}
    scraper_inputs: dict[str, object] = {}
    page_per_input: dict[str, list] = {}
    for name, sm in m["scrapers"].items():
        sm = dict(sm)
        if "inputs" in sm:
            scraper_inputs[name] = sm.pop("inputs")
        if isinstance(sm.get("page"), dict) and isinstance(sm["page"].get("per_input"), list):
            # per-page data lives in inputs.jsonl.gz, so report.json stays small whatever the page count
            pm = dict(sm["page"])
            page_per_input[name] = pm.pop("per_input")
            sm["page"] = pm
        scrapers[name] = sm
    inputs_blob, inputs_file_fp = build_inputs_blob(cfg.inputs, scraper_inputs, page_per_input)
    inputs_view = _make_inputs_view(cfg.inputs, scraper_inputs)
    ci_att = _ci_attestation(rows_fp, inputs_file_fp, env=env)
    for name, sm in scrapers.items():
        if kinds.get(name) == "apify":
            sm["label"] = "verifiable"
        elif ci_att is not None:
            sm["label"] = "ci-attested"
        else:
            sm["label"] = "self-reported"
    truth = None
    if cfg.bench.truth:
        tp = (cfg.path.parent / cfg.bench.truth).resolve()
        truth = {"file": cfg.bench.truth, "fingerprint": sha256_of(tp.read_bytes()) if tp.is_file() else None,
                 "error": m.get("truth_error")}
    b = cfg.bench
    inputs_block = {"count": len(cfg.inputs), "fingerprint": doc.get("inputs_fingerprint") or cfg.inputs_fingerprint,
                    "file": INPUTS_FILE, "file_fingerprint": inputs_file_fp}
    if m.get("inputs_gone") is not None:
        inputs_block["gone"] = m["inputs_gone"]
    if m.get("inputs_dead"):
        inputs_block["dead"] = m["inputs_dead"]
    bench_block = {"name": b.name, "mode": b.mode, "key": b.key, "repeats": b.repeats,
                   "repeat_delay_s": b.repeat_delay_s, "timeout_s": b.timeout_s}
    if b.speed_class != "none":
        bench_block["speed_class"] = b.speed_class
    body = {
        "schema": SCHEMA,
        "tool": "scrapeoff",
        "versions": doc.get("versions", {}),
        "created_at": _now(),
        "started_at": doc.get("started_at"),
        "finished_at": doc.get("finished_at"),
        "bench": bench_block,
        "config": config,
        "config_redacted": n_red,
        "config_fingerprint": cfg.fingerprint,
        "config_changed_since_run": bool(doc.get("config_fingerprint")) and doc.get("config_fingerprint") != cfg.fingerprint,
        "inputs": inputs_block,
        "truth": truth,
        "money": {"budget_usd": doc.get("budget_usd"), "spent_usd": doc.get("spent_usd")},
        "complete": m["complete"],
        "interrupted": bool(doc.get("interrupted")),
        "runs_planned": m["runs_planned"],
        "rows_file": {"name": ROWS_FILE, "fingerprint": rows_fp, "rows": row_count},
        "falseok": m["falseok"],
        "scrapers": scrapers,
        "disagreement": m["disagreement"],
        "runs": runs,
    }
    if cfg.grade.profile is not None:
        body["grade"] = {"profile": cfg.grade.profile}
    if ci_att is not None:
        body["ci_attestation"] = ci_att
    if m.get("paired_ab"):
        body["paired_ab"] = m["paired_ab"]
    if m.get("drift"):
        body["drift"] = m["drift"]
    if m.get("page"):
        body["page"] = m["page"]
    if doc.get("input_check"):
        body["input_check"] = doc["input_check"]
    ev_blob = None
    if evidence_items:
        from .evidence import build_evidence_blob, summarize_evidence_for_report
        ev_blob, ev_fp = build_evidence_blob(evidence_items)
        body["evidence"] = summarize_evidence_for_report(evidence_items, ev_fp)
    return ReportDoc(body, inputs_blob=inputs_blob, inputs_view=inputs_view, evidence_blob=ev_blob)


def build(cfg: Config, doc: dict, rows: list[dict] | None, rows_fp: str, measures: dict | None = None, *,
          row_count: int | None = None, run_fps: dict[int, str] | None = None,
          evidence_items: list[dict] | None = None) -> ReportDoc:
    """doc = what `run` collected (versions, times, money, runs). measures = evaluate() output (computed if None)."""
    from .measure import evaluate
    m = measures if measures is not None else evaluate(cfg, doc, rows or [])
    fps = run_fps if run_fps is not None else run_fingerprints(rows or [])
    rc = row_count if row_count is not None else len(rows or [])
    return build_from_eval(cfg, doc, rows_fp, rc, fps, m, evidence_items=evidence_items)


def doc_from_report(rep: dict) -> dict:
    """The part of a report that evaluate() reads, so a report can be measured again."""
    rl = {n: s["rate_limited"] for n, s in (rep.get("scrapers") or {}).items()
          if isinstance(s, dict) and s.get("rate_limited")}
    out = {"runs": rep.get("runs", []), "interrupted": rep.get("interrupted", False)}
    if rl:
        out["rate_limited"] = rl
    if rep.get("input_check"):
        out["input_check"] = rep["input_check"]
    return out


LONG_LIST = 20   # a list longer than this is written one item per line (found 9 Dec 2026: 100k inputs gave a 45 MB file)
_COMPACT_ENCODE = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode
_PLAIN_ENCODE = json.JSONEncoder(ensure_ascii=False, allow_nan=False).encode


def _safe_compact(v) -> str:
    try:
        return _COMPACT_ENCODE(v)
    except ValueError:
        return _COMPACT_ENCODE(sanitize_json(v))


def _safe_plain(v) -> str:
    try:
        return _PLAIN_ENCODE(v)
    except ValueError:
        return _PLAIN_ENCODE(sanitize_json(v))


def dumps(rep: dict) -> str:
    """Indented JSON; items of long lists stay on one line each. Same keys and values as json.dumps(indent=2)."""
    compact = _safe_compact
    plain = _safe_plain

    def w(x, pad: str) -> str:
        nxt = pad + "  "
        if hasattr(x, "format_json"):
            if len(x) == 0:
                return "[]"
            if len(x) > LONG_LIST:
                return x.format_json(pad, compact)
            x = x.to_list()
        if isinstance(x, dict) and x:
            return "{\n" + ",\n".join(f"{nxt}{plain(k)}: {w(v, nxt)}" for k, v in x.items()) + f"\n{pad}}}"
        if isinstance(x, list) and x:
            if len(x) > LONG_LIST:
                return "[\n" + ",\n".join(nxt + compact(v) for v in x) + f"\n{pad}]"
            return "[\n" + ",\n".join(nxt + w(v, nxt) for v in x) + f"\n{pad}]"
        return plain(x)
    return w(rep, "") + "\n"


def write_all(rep: dict, out: Path, rows_blob: bytes | None = None, env=None,
              inputs_blob: bytes | None = None) -> list[Path]:
    """report.json, inputs.jsonl.gz, report.html, report.md, one badge (SVG + shields.io JSON) per scraper; rows file if given.
    Nothing is written when any output holds a secret."""
    from .badge import badge_json, badge_stems, badge_svg
    from .html import render_html
    from .markdown import render_markdown
    inp_blob = inputs_blob if inputs_blob is not None else getattr(rep, "_inputs_blob", None)
    ev_blob = getattr(rep, "_evidence_blob", None)
    from .cli import _summary
    files: dict[str, str | bytes] = {"report.json": dumps(rep), "report.html": render_html(rep),
                                     "report.md": render_markdown(rep),
                                     "grade.txt": _summary(rep) + "\n"}   # the grade in plain lines, for scripts that wait on a run
    for name, stem in badge_stems(rep["scrapers"]).items():
        files[f"{stem}.svg"] = badge_svg(rep, name)
        files[f"{stem}.json"] = json.dumps(badge_json(rep, name), ensure_ascii=False) + "\n"
    if inp_blob is not None:
        files[INPUTS_FILE] = inp_blob
    if ev_blob is not None:
        from .evidence import EVIDENCE_FILE
        files[EVIDENCE_FILE] = ev_blob
    if rows_blob is not None:
        files[ROWS_FILE] = rows_blob
    assert_no_secrets(files, env)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, data in files.items():
        p = out / name
        if isinstance(data, bytes):
            p.write_bytes(data)
        else:
            p.write_text(data, encoding="utf-8")
        written.append(p)
    return written
