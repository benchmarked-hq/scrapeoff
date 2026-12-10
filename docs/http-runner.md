# Generic HTTP Runner & Streaming Worker Protocol

`scrapeoff` v2 supports calling any HTTP scraping API directly from `scrapeoff.toml` without writing wrapper scripts, and running persistent warm command workers via `protocol = "jsonl-stream"`.

## 1. Generic `runner = "http"`

Zero extra dependencies (built on Python stdlib `urllib.request`). Secrets stay in environment variables (`${ENV_VAR}`), never written to `report.json` or `rows.jsonl.gz`.

### Keys inside `[[scraper]]`

| Key | Type | Description |
|---|---|---|
| `runner` | `"http"` | Selects the built-in HTTP runner. |
| `url` | string | URL template supporting `{input}` and URL-encoded `{input:url}`. |
| `method` | string | HTTP method (`"GET"`, `"POST"`, etc.; default `"GET"`). |
| `headers` | table | HTTP headers; values expand `${ENV_VAR}` at runtime. |
| `json_body` | table/any | JSON request body template supporting `{input}` / `{input:url}`. |
| `body` | string | Raw text request body template. |
| `extract_path` | string | Dotted JSON path to the extracted content or row object (e.g. `"data.markdown"`). |
| `content_field` | string | Field name when `extract_path` or raw response is text (default `"content"`). |
| `format` | string | Optional page-mode format: `"markdown"`, `"html"`, or `"text"`. |
| `concurrency` | int | Concurrent HTTP requests (1..64, default 4). |
| `rate_limit_rps` | float | Optional token-bucket rate limit in requests/second. |
| `cost` | table | Honest cost metering: `per_request`, `per_200`, `per_credit`, `cost_header`, or `declared_per_1k`. |

### Honest Cost Basis

Every cost basis divides total accrued cost by **resolved good inputs** (never raw HTTP 200 count):
- `cost = { per_request = 0.001 }`: charges `$0.001` per HTTP request sent (including 4xx/5xx/fake-200 blocks). If 50% of responses are fake-200 blocks, effective cost is honestly reported as `$2.00 / 1k resolved inputs`.
- `cost = { per_200 = 0.0005 }`: charges per HTTP 2xx response (still catches fake-200s!).
- `cost = { per_credit = 0.001, cost_header = "X-Credits-Used" }`: multiplies the response header credit count by `per_credit`.

### Worked Example 1: POST JSON API (`examples/presets/post-json-api.toml`)

```toml
[[scraper]]
name = "markdown-api"
runner = "http"
url = "https://api.example.com/v1/scrape"
method = "POST"
headers = { Authorization = "Bearer ${API_KEY}", "Content-Type" = "application/json" }
json_body = { url = "{input}", formats = ["markdown"], maxAge = 0 }
extract_path = "data.markdown"
content_field = "content"
input_field = "url"
format = "markdown"
concurrency = 4
rate_limit_rps = 2.0
cost = { per_request = 0.001 }
```

### Worked Example 2: GET URL-Template API (`examples/presets/get-url-api.toml`)

```toml
[[scraper]]
name = "reader-api"
runner = "http"
url = "https://reader.example.com/{input}"
method = "GET"
headers = { Authorization = "Bearer ${READER_API_KEY}", Accept = "text/markdown" }
content_field = "content"
input_field = "url"
format = "markdown"
concurrency = 4
rate_limit_rps = 5.0
cost = { per_200 = 0.0005 }
```

## 2. Persistent Worker (`protocol = "jsonl-stream"`)

Spawn a command scraper **once** per repeat (warm browser/HTTP pool, sub-millisecond dispatch, exact per-input latency):

```toml
[[scraper]]
name = "warm-worker"
command = ["python", "worker.py"]
protocol = "jsonl-stream"
input_field = "url"
```

Protocol:
- `scrapeoff` writes one JSON object per line to stdin: `{"input": "...", "index": 0}\n`
- The worker writes one JSON object per line to stdout: either a flat row dict (`{"url": "...", "title": "...", "status": 200}`) or an envelope (`{"row": {...}, "status": 200, "latency_ms": 12.4, "cost_usd": 0.001}`).
