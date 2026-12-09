"""report.json, schema 1 (docs/report-schema.md). Rule: only additions; readers ignore unknown keys."""
from __future__ import annotations

import gzip
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .util import canonical_json, sha256_of

SCHEMA = 1
ROWS_FILE = "rows.jsonl.gz"
REDACTED = "[redacted]"
_SECRET_KEY = re.compile(r"token|secret|passw|api[_-]?key|apikey|auth|cookie|session|bearer", re.I)
_SECRET_ENV = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|AUTH|COOKIE", re.I)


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
                if _SECRET_KEY.search(str(k)) and isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != "":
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
    return [v for k, v in env.items() if _SECRET_ENV.search(k) and isinstance(v, str) and len(v) >= 12]


def assert_no_secrets(texts: dict[str, str | bytes], env=None) -> None:
    """Refuse to write when any output holds the value of a secret environment variable."""
    secrets = secrets_from_env(env)
    if secrets:   # the rows file is gzip: look inside it, not at the compressed bytes
        texts = {n: gzip.decompress(t) if isinstance(t, bytes) and t[:2] == b"\x1f\x8b" else t for n, t in texts.items()}
    for secret in secrets:
        sb = secret.encode()
        for name, t in texts.items():
            if (sb in t) if isinstance(t, bytes) else (secret in t):
                raise SecretInOutput(f"refusing to write {name}: it contains the value of a secret environment variable")


def rows_bytes(rows: list[dict]) -> bytes:
    return gzip.compress("\n".join(canonical_json(x) for x in rows).encode(), mtime=0)


def read_rows(path: Path) -> tuple[list[dict], str]:
    data = path.read_bytes()
    rows = [json.loads(l) for l in gzip.decompress(data).decode().split("\n") if l]
    return rows, sha256_of(data)


def run_fingerprints(rows: list[dict]) -> dict[int, str]:
    """Per run: sha256 of its rows as the scraper gave them (after `rows` flattening), in order."""
    by_run = defaultdict(list)
    for r in rows:
        by_run[r["run"]].append(r["row"])
    return {i: sha256_of(v) for i, v in by_run.items()}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def build(cfg: Config, doc: dict, rows: list[dict], rows_fp: str, measures: dict | None = None) -> dict:
    """doc = what `run` collected (versions, times, money, runs). measures = evaluate() output (computed if None)."""
    from .measure import evaluate
    m = measures if measures is not None else evaluate(cfg, doc, rows)
    fps = run_fingerprints(rows)
    config, n_red = redact(cfg.raw)
    runs = []
    for i, r in enumerate(doc["runs"]):
        d = dict(r)
        d["index"] = i
        d["rows_fingerprint"] = fps.get(i, sha256_of([]))
        runs.append(d)
    kinds = {s.name: s.kind for s in cfg.scrapers}
    scrapers = {}
    for name, sm in m["scrapers"].items():
        sm = dict(sm)
        sm["label"] = "verifiable" if kinds.get(name) == "apify" else "self-reported"
        scrapers[name] = sm
    truth = None
    if cfg.bench.truth:
        tp = (cfg.path.parent / cfg.bench.truth).resolve()
        truth = {"file": cfg.bench.truth, "fingerprint": sha256_of(tp.read_bytes()) if tp.is_file() else None,
                 "error": m.get("truth_error")}
    b = cfg.bench
    rep = {
        "schema": SCHEMA,
        "tool": "scrapeoff",
        "versions": doc.get("versions", {}),
        "created_at": _now(),
        "started_at": doc.get("started_at"),
        "finished_at": doc.get("finished_at"),
        "bench": {"name": b.name, "mode": b.mode, "key": b.key, "repeats": b.repeats,
                  "repeat_delay_s": b.repeat_delay_s, "timeout_s": b.timeout_s},
        "config": config,
        "config_redacted": n_red,
        "config_fingerprint": cfg.fingerprint,
        "config_changed_since_run": bool(doc.get("config_fingerprint")) and doc.get("config_fingerprint") != cfg.fingerprint,
        "inputs": {"count": len(cfg.inputs), "fingerprint": doc.get("inputs_fingerprint") or cfg.inputs_fingerprint,
                   "values": [{"value": i.value, **({"key": i.key} if i.key is not None else {})} for i in cfg.inputs]},
        "truth": truth,
        "money": {"budget_usd": doc.get("budget_usd"), "spent_usd": doc.get("spent_usd")},
        "complete": m["complete"],
        "interrupted": bool(doc.get("interrupted")),
        "runs_planned": m["runs_planned"],
        "rows_file": {"name": ROWS_FILE, "fingerprint": rows_fp, "rows": len(rows)},
        "falseok": m["falseok"],
        "scrapers": scrapers,
        "disagreement": m["disagreement"],
        "runs": runs,
    }
    return rep


def doc_from_report(rep: dict) -> dict:
    """The part of a report that evaluate() reads, so a report can be measured again."""
    return {"runs": rep.get("runs", []), "interrupted": rep.get("interrupted", False)}


LONG_LIST = 20   # a list longer than this is written one item per line (found 9 Dec 2026: 100k inputs gave a 45 MB file)


def dumps(rep: dict) -> str:
    """Indented JSON; items of long lists stay on one line each. Same keys and values as json.dumps(indent=2)."""
    def w(x, pad: str) -> str:
        nxt = pad + "  "
        if isinstance(x, dict) and x:
            return "{\n" + ",\n".join(f"{nxt}{json.dumps(k, ensure_ascii=False)}: {w(v, nxt)}" for k, v in x.items()) + f"\n{pad}}}"
        if isinstance(x, list) and x:
            if len(x) > LONG_LIST:
                return "[\n" + ",\n".join(nxt + json.dumps(v, ensure_ascii=False, separators=(",", ":")) for v in x) + f"\n{pad}]"
            return "[\n" + ",\n".join(nxt + w(v, nxt) for v in x) + f"\n{pad}]"
        return json.dumps(x, ensure_ascii=False)
    return w(rep, "") + "\n"


def write_all(rep: dict, out: Path, rows_blob: bytes | None = None, env=None) -> list[Path]:
    """report.json, report.html, report.md, one badge (SVG + shields.io JSON) per scraper; rows file if given.
    Nothing is written when any output holds a secret."""
    from .badge import badge_json, badge_stems, badge_svg
    from .html import render_html
    from .markdown import render_markdown
    files: dict[str, str | bytes] = {"report.json": dumps(rep), "report.html": render_html(rep),
                                     "report.md": render_markdown(rep)}
    for name, stem in badge_stems(rep["scrapers"]).items():
        files[f"{stem}.svg"] = badge_svg(rep, name)
        files[f"{stem}.json"] = json.dumps(badge_json(rep, name), ensure_ascii=False) + "\n"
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
