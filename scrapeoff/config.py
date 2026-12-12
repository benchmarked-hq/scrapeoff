"""Read and check scrapeoff.toml. Every mistake becomes a ConfigError with a plain message."""
from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import sha256_of

CONFIG_VERSION = 1
FIELD_TYPES = {"text", "document", "number", "money", "url", "date", "bool", "enum", "regex"}
MODES = {"detail", "list", "page"}
SPEED_CLASSES = {"api", "http", "browser", "search", "none"}
SPEED_CLASS_WARNING = ('speed_class not set: there will be no speed letter (SPD shows inputs per minute only); '
                       'set [bench] speed_class = "api", "http", "browser" or "search"')
FIT_PROFILES = ("strict", "realtime", "bulk")
FIELD_WEIGHT_MIN = 0.25
FIELD_WEIGHT_MAX = 4.0
SUPPORTED_FORMULAS = (2, 3)
DEFAULT_FORMULA = 3
MIN_GRADED_INPUTS = 20
MIN_VERIFIED_INPUTS = 100
MIN_GRADED_REPEATS = 2
LINES_MAX_BYTES = 65_536

# Placeholders allowed in a scraper's input template / command.
FILE_PLACEHOLDER = "{inputs:file}"   # command scrapers only: path of a temp file with the inputs, one per line
URLS_PLACEHOLDER = "{inputs:urls}"   # Apify only: [{"url": ...}] for requestListSources fields (startUrls)
BATCH_PLACEHOLDERS = {"{inputs:list}", URLS_PLACEHOLDER, "{inputs:count}", "{inputs:lines}", FILE_PLACEHOLDER}
ONE_PLACEHOLDER = "{input}"
HTTP_PLACEHOLDERS = {"{input}", "{input:url}"}
_PLACEHOLDER_RE = re.compile(r"\{(input(?::url)?|inputs:[a-z]+)\}")


class ConfigError(ValueError):
    pass


@dataclass
class FieldSpec:
    name: str
    type: str = "text"
    required: bool = False
    volatile: bool = False
    nonzero: bool = False
    weight: float = 1.0
    critical: bool = False
    min: float | None = None
    max: float | None = None
    values: list[str] | None = None
    pattern: str | None = None


@dataclass
class Input:
    value: str
    key: str | None = None


@dataclass
class ScraperSpec:
    name: str
    kind: str                      # "apify" | "command" | "http"
    actor: str | None = None
    command: list[str] | None = None
    input: Any = None              # template; placeholders substituted per run
    input_field: str | None = None
    link: str | None = None        # how input_field's value finds its input: "prefix", "contains" or "regex:<pattern>" (default: exact/normalized/unique-containment)
    map: dict[str, str] = field(default_factory=dict)
    rows: str | None = None
    declared_per_1k: float | None = None
    memory_mb: int | None = None
    build: str | None = None
    output_file: str | None = None  # command: read rows from this file (relative to the config) instead of stdout
    per_input: bool = False        # True: one run per input ({input}); False: one run for all inputs
    format: str | None = None      # page mode: "markdown" | "html" | "text"
    protocol: str | None = None    # command: "jsonl-stream"
    url: str | None = None         # runner = "http"
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    json_body: Any = None
    body: str | None = None
    extract_path: str | None = None
    content_field: str | None = None
    concurrency: int = 4
    rate_limit_rps: float | None = None
    http_cost: dict[str, Any] = field(default_factory=dict)

    def field_path(self, our_name: str) -> str:
        return self.map.get(our_name, our_name)


@dataclass
class BenchSpec:
    name: str
    inputs: str
    mode: str = "detail"
    key: str | None = None
    repeats: int = 2
    repeat_delay_s: float = 600
    timeout_s: float = 300
    truth: str | None = None
    parallel: int = 1
    sla_s: float | None = None
    shuffle: bool = False
    seed: int | None = None
    breaker_window: int = 50
    breaker_min_pages: int = 20
    breaker_fail_rate: float = 0.40
    breaker_consecutive_429: int = 10
    speed_class: str = "none"
    gone_when: list[dict[str, Any]] = field(default_factory=list)
    check_inputs: bool = True      # before a run: look at every URL input once; dead ones (404/410/no DNS/timeout twice) leave coverage
    rows_describe_pages: bool = False  # rows say what a page is (a checker): no block-text scan, no hollow rule on them
    error_rows: dict[str, list[Any]] = field(default_factory=dict)  # field -> values that declare an error row
    key_extra: list[str] = field(default_factory=list)  # `key = [a, b, c]`: key is a, these are b, c (read by name if undeclared)


@dataclass
class GradeSpec:
    formula: int = DEFAULT_FORMULA
    profile: str | None = None


@dataclass
class Config:
    path: Path
    bench: BenchSpec
    fields: dict[str, FieldSpec]
    scrapers: list[ScraperSpec]
    inputs: list[Input]
    raw: dict
    warnings: list[str] = field(default_factory=list)
    grade: GradeSpec = field(default_factory=GradeSpec)

    @property
    def fingerprint(self) -> str:
        return sha256_of(self.raw)

    @property
    def inputs_fingerprint(self) -> str:
        return sha256_of([[i.value, i.key] for i in self.inputs])


def _need(d: dict, key: str, where: str, typ):
    if key not in d:
        raise ConfigError(f"{where}: missing `{key}`")
    v = d[key]
    if not isinstance(v, typ) or (typ is int and isinstance(v, bool)):
        raise ConfigError(f"{where}: `{key}` has the wrong type ({type(v).__name__})")
    return v


def _opt(d: dict, key: str, where: str, typ, default=None):
    if key not in d:
        return default
    v = d[key]
    if typ in (int, float) and isinstance(v, bool):
        raise ConfigError(f"{where}: `{key}` must be a number")
    if typ is float and isinstance(v, int):
        try:
            v = float(v)
        except OverflowError:
            raise ConfigError(f"{where}: `{key}` is too large") from None
    if not isinstance(v, typ):
        raise ConfigError(f"{where}: `{key}` has the wrong type ({type(v).__name__})")
    return v


def _no_unknown(d: dict, allowed: set[str], where: str):
    extra = sorted(set(d) - allowed)
    if extra:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(extra)} (typo?)")


def _placeholders(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, str):
        found.update("{" + m + "}" for m in _PLACEHOLDER_RE.findall(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            found |= _placeholders(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= _placeholders(v)
    return found


def _check_placeholders(obj: Any, where: str) -> bool:
    """Return per_input. Batch placeholders must fill a whole string value (typed substitution)."""
    used = _placeholders(obj)
    unknown = used - BATCH_PLACEHOLDERS - {ONE_PLACEHOLDER}
    if unknown:
        raise ConfigError(f"{where}: unknown placeholder(s) {', '.join(sorted(unknown))}")
    batch = used & BATCH_PLACEHOLDERS
    one = ONE_PLACEHOLDER in used
    if batch and one:
        raise ConfigError(f"{where}: mixes {{input}} (one run per input) with {{inputs:...}} (one run for all)")
    if not batch and not one:
        raise ConfigError(f"{where}: no {{input}} or {{inputs:list}} placeholder, so the scraper would never see the inputs")

    def walk(o):
        if isinstance(o, str):
            for p in BATCH_PLACEHOLDERS:
                if p in o and o != p and p != "{inputs:lines}":
                    raise ConfigError(f"{where}: `{p}` must be the whole value, not part of the text \"{o}\"")
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return one


def substitute(template: Any, inputs: list[Input], one: Input | None = None) -> Any:
    """Fill placeholders with typed values: a list stays a list, a count stays an int."""
    if isinstance(template, str):
        if template == "{inputs:list}":
            return [i.value for i in inputs]
        if template == URLS_PLACEHOLDER:
            return [{"url": i.value} for i in inputs]
        if template == "{inputs:count}":
            return len(inputs)
        out = template.replace("{inputs:lines}", "\n".join(i.value for i in inputs))
        if one is not None:
            out = out.replace(ONE_PLACEHOLDER, one.value)
        return out
    if isinstance(template, dict):
        return {k: substitute(v, inputs, one) for k, v in template.items()}
    if isinstance(template, list):
        return [substitute(v, inputs, one) for v in template]
    return template


def _field(name: str, spec: Any) -> FieldSpec:
    where = f"[fields] {name}"
    if not isinstance(spec, dict):
        raise ConfigError(f"{where}: must be a table like {{ type = \"text\" }}")
    _no_unknown(spec, {"type", "required", "volatile", "nonzero", "weight", "critical", "min", "max", "values", "pattern"}, where)
    f = FieldSpec(
        name=name,
        type=_opt(spec, "type", where, str, "text"),
        required=_opt(spec, "required", where, bool, False),
        volatile=_opt(spec, "volatile", where, bool, False),
        nonzero=_opt(spec, "nonzero", where, bool, False),
        weight=_opt(spec, "weight", where, float, 1.0),
        critical=_opt(spec, "critical", where, bool, False),
        min=_opt(spec, "min", where, float),
        max=_opt(spec, "max", where, float),
        values=_opt(spec, "values", where, list),
        pattern=_opt(spec, "pattern", where, str),
    )
    if not (FIELD_WEIGHT_MIN <= f.weight <= FIELD_WEIGHT_MAX):
        raise ConfigError(f"{where}: `weight` must be between {FIELD_WEIGHT_MIN} and {FIELD_WEIGHT_MAX}, not `{f.weight}`")
    if f.type not in FIELD_TYPES:
        raise ConfigError(f"{where}: type `{f.type}` is not one of {', '.join(sorted(FIELD_TYPES))}")
    if f.type == "enum" and not f.values:
        raise ConfigError(f"{where}: enum needs `values = [...]`")
    if f.type == "regex":
        if not f.pattern:
            raise ConfigError(f"{where}: regex needs `pattern = \"...\"`")
        try:
            re.compile(f.pattern)
        except re.error as e:
            raise ConfigError(f"{where}: bad pattern: {e}") from None
    if f.values is not None:
        f.values = [str(v) for v in f.values]
    return f


def _check_link(rule: str, where: str) -> None:
    """A `link` rule is `prefix`, `contains`, or `regex:<pattern>` (the first group, or the whole match, is looked up as the input)."""
    if rule in ("prefix", "contains"):
        return
    if rule.startswith("regex:") and len(rule) > 6:
        try:
            re.compile(rule[6:])
        except re.error as e:
            raise ConfigError(f"{where}: link regex is not valid: {e}")
        return
    raise ConfigError(f"{where}: link must be `prefix`, `contains`, or `regex:<pattern>`, not `{rule}`")


def _scraper(i: int, s: Any) -> ScraperSpec:
    where = f"[[scraper]] #{i + 1}"
    if not isinstance(s, dict):
        raise ConfigError(f"{where}: must be a table")
    _no_unknown(
        s,
        {"name", "runner", "apify", "command", "input", "input_field", "map", "rows", "cost", "memory_mb", "build",
         "output_file", "format", "protocol", "url", "method", "headers", "json_body", "body", "extract_path",
         "content_field", "concurrency", "rate_limit_rps", "link"},
        where,
    )
    name = _need(s, "name", where, str).strip()
    if not name:
        raise ConfigError(f"{where}: empty name")
    where = f"scraper \"{name}\""
    runner = _opt(s, "runner", where, str)
    if runner is not None and runner not in ("apify", "command", "http"):
        raise ConfigError(f"{where}: runner must be `apify`, `command`, or `http`, not `{runner}`")
    has_apify, has_cmd, has_http = "apify" in s, "command" in s, (runner == "http" or "url" in s)
    if runner == "http":
        kind = "http"
        if has_apify or has_cmd:
            raise ConfigError(f"{where}: runner = \"http\" cannot be combined with `apify` or `command`")
    elif has_apify and not has_cmd and not has_http:
        kind = "apify"
    elif has_cmd and not has_apify and not has_http:
        kind = "command"
    else:
        raise ConfigError(f"{where}: give exactly one of `apify = \"user/actor\"`, `command = [...]`, or `runner = \"http\"`")
    m = _opt(s, "map", where, dict, {})
    for k, v in m.items():
        if not isinstance(v, str) or not v:
            raise ConfigError(f"{where}: map.{k} must be a path like \"offer.price\"")
    cost = _opt(s, "cost", where, dict, {})
    if kind == "http":
        _no_unknown(cost, {"declared_per_1k", "per_request", "per_200", "per_credit", "cost_header"}, f"{where} cost")
    else:
        _no_unknown(cost, {"declared_per_1k"}, f"{where} cost")
    declared = _opt(cost, "declared_per_1k", where, float)
    if declared is not None and declared < 0:
        raise ConfigError(f"{where}: declared cost cannot be negative")
    http_cost: dict[str, Any] = {}
    if kind == "http":
        for ck in ("per_request", "per_200", "per_credit"):
            cv = _opt(cost, ck, f"{where} cost", float)
            if cv is not None:
                if cv < 0:
                    raise ConfigError(f"{where}: cost.{ck} cannot be negative")
                http_cost[ck] = cv
        ch = _opt(cost, "cost_header", f"{where} cost", str)
        if ch is not None:
            http_cost["cost_header"] = ch
    fmt = _opt(s, "format", where, str)
    if fmt is not None and fmt.lower() not in ("markdown", "html", "text"):
        raise ConfigError(f"{where}: format must be `markdown`, `html`, or `text`, not `{fmt}`")
    protocol = _opt(s, "protocol", where, str)
    if protocol is not None and protocol != "jsonl-stream":
        raise ConfigError(f"{where}: protocol must be `jsonl-stream`, not `{protocol}`")
    spec = ScraperSpec(
        name=name, kind=kind,
        input_field=_opt(s, "input_field", where, str), link=_opt(s, "link", where, str), map=dict(m), rows=_opt(s, "rows", where, str),
        declared_per_1k=declared, memory_mb=_opt(s, "memory_mb", where, int), build=_opt(s, "build", where, str),
        format=fmt.lower() if fmt is not None else None,
        protocol=protocol,
        http_cost=http_cost,
    )
    if spec.link is not None:
        _check_link(spec.link, where)
        if not spec.input_field:
            raise ConfigError(f"{where}: link needs input_field (the field whose value is matched to an input)")
    if kind == "apify":
        spec.actor = _need(s, "apify", where, str).strip()
        if not spec.actor:
            raise ConfigError(f"{where}: empty actor name")
        if declared is not None:
            raise ConfigError(f"{where}: Apify cost is measured from billing; remove cost.declared_per_1k")
        if "output_file" in s:
            raise ConfigError(f"{where}: output_file is for commands; Apify rows come from the run's dataset")
        spec.input = _need(s, "input", where, dict)
        if FILE_PLACEHOLDER in _placeholders(spec.input):
            raise ConfigError(f"{where}: {FILE_PLACEHOLDER} is for command scrapers; Apify takes {{inputs:list}}")
        spec.per_input = _check_placeholders(spec.input, where)
    elif kind == "http":
        spec.url = _need(s, "url", where, str).strip()
        if not spec.url:
            raise ConfigError(f"{where}: empty url")
        spec.method = _opt(s, "method", where, str, "GET").upper()
        hdrs = _opt(s, "headers", where, dict, {})
        spec.headers = {str(k): str(v) for k, v in hdrs.items()}
        spec.json_body = s.get("json_body")
        spec.body = _opt(s, "body", where, str)
        spec.extract_path = _opt(s, "extract_path", where, str)
        spec.content_field = _opt(s, "content_field", where, str)
        spec.concurrency = _opt(s, "concurrency", where, int, 4)
        if not 1 <= spec.concurrency <= 64:
            raise ConfigError(f"{where}: concurrency must be 1..64")
        spec.rate_limit_rps = _opt(s, "rate_limit_rps", where, float)
        if spec.rate_limit_rps is not None and spec.rate_limit_rps <= 0:
            raise ConfigError(f"{where}: rate_limit_rps must be > 0")
        used = _placeholders([spec.url, spec.json_body, spec.body])
        if not (used & HTTP_PLACEHOLDERS):
            raise ConfigError(f"{where}: runner = \"http\" needs {{input}} or {{input:url}} in url, json_body, or body")
        if not spec.input_field:
            spec.input_field = "url"
        spec.per_input = False
    else:
        cmd = _need(s, "command", where, list)
        if not cmd or not all(isinstance(c, str) for c in cmd):
            raise ConfigError(f"{where}: command must be a list of strings, e.g. [\"python\", \"my.py\", \"{{input}}\"]")
        if "input" in s:
            raise ConfigError(f"{where}: `input` is for Apify actors; pass inputs in the command list")
        if URLS_PLACEHOLDER in _placeholders(cmd):
            raise ConfigError(f"{where}: {URLS_PLACEHOLDER} makes Apify request objects; a command takes {{inputs:list}} or {{inputs:file}}")
        spec.command = cmd
        spec.output_file = _opt(s, "output_file", where, str)
        if spec.output_file is not None and "\0" in spec.output_file:
            raise ConfigError(f"{where}: output_file contains a NUL character")
        if spec.protocol == "jsonl-stream":
            spec.per_input = False
        else:
            spec.per_input = _check_placeholders(cmd, where)
    return spec


def read_inputs(path: Path) -> list[Input]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"inputs file not found: {path}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name}: not UTF-8 text") from None
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read inputs file {path}: {getattr(e, 'strerror', None) or e}") from None
    out: list[Input] = []
    if path.suffix == ".jsonl":
        for n, line in enumerate(text.split("\n"), 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError) as e:   # also: nesting or an integer too big to read
                raise ConfigError(f"{path.name} line {n}: not JSON ({getattr(e, 'msg', None) or e})") from None
            if isinstance(obj, str):
                obj = {"input": obj}
            if not isinstance(obj, dict) or not isinstance(obj.get("input"), (str, int, float)) or isinstance(obj.get("input"), bool):
                raise ConfigError(f"{path.name} line {n}: needs {{\"input\": \"...\"}}")
            key = obj.get("key")
            out.append(Input(str(obj["input"]).strip(), None if key is None else str(key)))
    else:
        for line in text.splitlines():
            if line.strip():
                out.append(Input(line.strip()))
    seen: set[str] = set()
    for i in out:
        if not i.value:
            raise ConfigError(f"{path.name}: empty input")
        if i.value in seen:
            raise ConfigError(f"{path.name}: input \"{i.value[:80]}\" appears twice (coverage would be ambiguous)")
        seen.add(i.value)
    if not out:
        raise ConfigError(f"{path.name}: no inputs")
    return out


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name}: not UTF-8 text") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name}: TOML error: {e}") from None
    except OSError as e:
        raise ConfigError(f"cannot read config {path}: {e.strerror or e}") from None
    except (ValueError, RecursionError) as e:   # NUL in the path, nesting too deep for the parser
        raise ConfigError(f"cannot read config {path!r}: {e}") from None
    return from_raw(raw, path)


def _gone_when(raw_rules: Any) -> list[dict[str, Any]]:
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise ConfigError("[bench] gone_when must be a list of { field = \"...\", equals = ... } tables")
    out: list[dict[str, Any]] = []
    for idx, rule in enumerate(raw_rules):
        where = f"[bench] gone_when[{idx}]"
        if not isinstance(rule, dict):
            raise ConfigError(f"{where}: must be a table with `field` and `equals`")
        _no_unknown(rule, {"field", "equals"}, where)
        fld = _need(rule, "field", where, str).strip()
        if not fld:
            raise ConfigError(f"{where}: `field` must be a non-empty string")
        if "equals" not in rule:
            raise ConfigError(f"{where}: missing `equals`")
        eq = rule["equals"]
        if not isinstance(eq, (bool, int, float, str)):
            raise ConfigError(f"{where}: `equals` must be a bool, number, or string")
        out.append({"field": fld, "equals": eq})
    return out


def _key_parts(raw_key: Any) -> list[str | None]:
    """Read `key = "id"` or `key = ["product_id", "list"]` (a composite key: rows are the same only when all parts are)."""
    if raw_key is None or isinstance(raw_key, str):
        return [raw_key]
    if (not isinstance(raw_key, list) or not raw_key or not all(isinstance(k, str) and k.strip() for k in raw_key)
            or len(set(raw_key)) != len(raw_key)):
        raise ConfigError('[bench] key must be a field name or a list of distinct field names, e.g. ["product_id", "list"]')
    return list(raw_key)


def _error_rows(raw_rule: Any) -> dict[str, list[Any]]:
    """Read `error_rows = { field = [values] }`: a row whose field holds one of the values is a declared error row."""
    if raw_rule is None:
        return {}
    if not isinstance(raw_rule, dict):
        raise ConfigError('[bench] error_rows must be a table of field = ["value", ...]')
    out: dict[str, list[Any]] = {}
    for fld, vals in raw_rule.items():
        if not isinstance(vals, list) or not vals:
            raise ConfigError(f"[bench] error_rows.{fld}: must be a non-empty list of values")
        for v in vals:
            if not isinstance(v, (bool, int, float, str)):
                raise ConfigError(f"[bench] error_rows.{fld}: each value must be a bool, number, or string")
        out[fld] = list(vals)
    return out


def _grade(raw_grade: Any) -> GradeSpec:
    if raw_grade is None:
        return GradeSpec()
    if not isinstance(raw_grade, dict):
        raise ConfigError("[grade]: must be a table")
    _no_unknown(raw_grade, {"formula", "profile"}, "[grade]")
    formula = _opt(raw_grade, "formula", "[grade]", int, DEFAULT_FORMULA)
    if formula not in SUPPORTED_FORMULAS:
        raise ConfigError(f"[grade] formula must be 2 or 3, not `{formula}`")
    profile = _opt(raw_grade, "profile", "[grade]", str)
    if profile is not None and profile not in FIT_PROFILES:
        raise ConfigError(f"[grade] profile must be one of {', '.join(FIT_PROFILES)}, not `{profile}`")
    return GradeSpec(formula=formula, profile=profile)


def from_raw(raw: dict, path: Path, inputs: list[Input] | None = None) -> Config:
    """Build a Config from parsed TOML. `inputs` given (e.g. from a report): the inputs file is not read."""
    if not isinstance(raw, dict):
        raise ConfigError("config: not a table")
    _no_unknown(raw, {"config_version", "bench", "fields", "scraper", "grade"}, path.name)
    ver = _need(raw, "config_version", path.name, int)
    if ver != CONFIG_VERSION:
        raise ConfigError(f"config_version {ver} is not supported by this scrapeoff (it reads {CONFIG_VERSION})")
    b = _need(raw, "bench", path.name, dict)
    _no_unknown(
        b,
        {"name", "inputs", "mode", "key", "repeats", "repeat_delay_s", "timeout_s", "truth", "parallel",
         "sla_s", "shuffle", "seed", "breaker_window", "breaker_min_pages", "breaker_fail_rate",
         "breaker_consecutive_429", "speed_class", "gone_when", "check_inputs", "rows_describe_pages", "error_rows"},
        "[bench]",
    )
    speed_class = _opt(b, "speed_class", "[bench]", str, "none")
    if speed_class not in SPEED_CLASSES:
        raise ConfigError(f"[bench] speed_class must be one of {', '.join(sorted(SPEED_CLASSES))}, not `{speed_class}`")
    bench = BenchSpec(
        name=_need(b, "name", "[bench]", str),
        inputs=_need(b, "inputs", "[bench]", str),
        mode=_opt(b, "mode", "[bench]", str, "detail"),
        key=_key_parts(b.get("key"))[0],
        key_extra=_key_parts(b.get("key"))[1:],
        repeats=_opt(b, "repeats", "[bench]", int, 2),
        repeat_delay_s=_opt(b, "repeat_delay_s", "[bench]", float, 600.0),
        timeout_s=_opt(b, "timeout_s", "[bench]", float, 300.0),
        truth=_opt(b, "truth", "[bench]", str),
        parallel=_opt(b, "parallel", "[bench]", int, 1),
        sla_s=_opt(b, "sla_s", "[bench]", float),
        shuffle=_opt(b, "shuffle", "[bench]", bool, False),
        seed=_opt(b, "seed", "[bench]", int),
        breaker_window=_opt(b, "breaker_window", "[bench]", int, 50),
        breaker_min_pages=_opt(b, "breaker_min_pages", "[bench]", int, 20),
        breaker_fail_rate=_opt(b, "breaker_fail_rate", "[bench]", float, 0.40),
        breaker_consecutive_429=_opt(b, "breaker_consecutive_429", "[bench]", int, 10),
        speed_class=speed_class,
        gone_when=_gone_when(b.get("gone_when")),
        check_inputs=_opt(b, "check_inputs", "[bench]", bool, True),
        rows_describe_pages=_opt(b, "rows_describe_pages", "[bench]", bool, False),
        error_rows=_error_rows(b.get("error_rows")),
    )
    if bench.mode not in MODES:
        raise ConfigError(f"[bench] mode must be `detail`, `list`, or `page`, not `{bench.mode}`")
    if bench.sla_s is not None and not (0 < bench.sla_s <= 86400):
        raise ConfigError("[bench] sla_s must be > 0 and <= 86400")
    if not 1 <= bench.parallel <= 32:
        raise ConfigError("[bench] parallel must be 1..32")
    if not 1 <= bench.repeats <= 20:
        raise ConfigError("[bench] repeats must be 1..20")
    if not 0 <= bench.repeat_delay_s <= 86400 or not 10 <= bench.timeout_s <= 86400:   # also refuses nan and inf
        raise ConfigError("[bench] repeat_delay_s must be 0..86400 and timeout_s 10..86400")
    for k in ("inputs", "truth"):
        if "\0" in (getattr(bench, k) or ""):
            raise ConfigError(f"[bench] {k}: the path contains a NUL character")
    fields_raw = _need(raw, "fields", path.name, dict)
    if not fields_raw:
        raise ConfigError("[fields]: declare at least one field")
    fields = {n: _field(n, s) for n, s in fields_raw.items()}
    if bench.key and bench.key not in fields:
        raise ConfigError(f"[bench] key `{bench.key}` is not declared in [fields]")
    for f in bench.error_rows:
        if f not in fields:
            raise ConfigError(f"[bench] error_rows: `{f}` is not declared in [fields]")
    scr_raw = _need(raw, "scraper", path.name, list)
    scrapers = [_scraper(i, s) for i, s in enumerate(scr_raw)]
    names = [s.name for s in scrapers]
    if len(set(names)) != len(names):
        raise ConfigError("two scrapers share a name")
    for s in scrapers:
        for k in s.map:
            if k not in fields:
                raise ConfigError(f"scraper \"{s.name}\": map.{k} is not a declared field")
    grade_spec = _grade(raw.get("grade"))
    if inputs is None:
        inputs = read_inputs((path.parent / bench.inputs).resolve())
    cfg = Config(path=path, bench=bench, fields=fields, scrapers=scrapers, inputs=inputs, raw=raw, grade=grade_spec)
    if bench.repeats < MIN_GRADED_REPEATS:
        cfg.warnings.append(f"repeats = {bench.repeats}: no grade (needs {MIN_GRADED_REPEATS})")
    if len(inputs) < MIN_GRADED_INPUTS:
        cfg.warnings.append(f"{len(inputs)} inputs: no grade (needs {MIN_GRADED_INPUTS})")
    if "speed_class" not in b:
        cfg.warnings.append(SPEED_CLASS_WARNING)
    if bench.repeats > 1 and bench.repeat_delay_s == 0:
        cfg.warnings.append("repeat_delay_s = 0: caches can make stability and speed look better than they are")
    for s in scrapers:
        if s.kind == "apify" and s.per_input and not s.input_field:
            cfg.warnings.append(f"scraper \"{s.name}\": one Apify run per input and no input_field, so it cannot be tested in "
                                f"one batch (slower and costlier); if its rows name their input, set input_field")
        if not s.input_field and not s.per_input:   # 9 Dec outsider test: this was a warning and gave a silent F
            raise ConfigError(f"scraper \"{s.name}\": runs once for all inputs, so set input_field = \"<the field of a row "
                              f"that names its input>\" (e.g. the id or URL you passed in); without it no row can be "
                              f"linked to an input")
        if s.kind == "command" and s.command and "{inputs:lines}" in _placeholders(s.command):
            lines_bytes = len("\n".join(i.value for i in inputs).encode("utf-8"))
            if lines_bytes > LINES_MAX_BYTES:
                raise ConfigError(
                    f"scraper \"{s.name}\": {{inputs:lines}} expands to {lines_bytes} bytes "
                    f"(limit {LINES_MAX_BYTES} bytes / 64 KB); switch to {{inputs:file}} instead"
                )
    return cfg
