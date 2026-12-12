# scrapeoff.toml reference (config_version 1)

Every key is checked: an unknown key, a wrong type or a missing value stops the run before
any scraper starts, with a message that names the key. Relative paths are relative to the config file.
scrapeoff 2.0 reads the same `config_version = 1` as 0.1.x; every key added in 2.0 is optional.

## Top level

| Key | Required | Meaning |
|---|---|---|
| `config_version` | yes | `1` |
| `[bench]` | yes | the test |
| `[fields]` | yes | the fields you measure, at least one |
| `[[scraper]]` | yes | one block per scraper |
| `[grade]` | no | grading options (`formula = 3` default, or `formula = 2` for legacy 2.x grades; optional `profile = "strict" \| "realtime" \| "bulk"`) |

## `[bench]`

| Key | Default | Meaning |
|---|---|---|
| `name` | required | shown on the report |
| `inputs` | required | `inputs.txt` (one input per line) or `inputs.jsonl` (`{"input": "...", "key": "..."}` per line). Empty lines are skipped; a repeated input is an error. 20 or more for a grade |
| `mode` | `detail` | `detail`: one row expected per input (product pages, app pages). `list`: many rows per input (searches, category pages). `page`: one whole page per input (markdown, HTML or text), judged as a document, see [Page mode](#page-mode) |
| `key` | none | a declared field that identifies a row; rows are matched across scrapers and repeats by it, and duplicates inside a run are counted. A list makes a composite key, `key = ["product_id", "list", "category"]`: two rows are the same only when every part is equal (one product in two lists is two rows). The first part must be declared in `[fields]` and is the one checked like a key; the others are read from the row by name (or through `map`) and may be undeclared |
| `repeats` | `2` | 1 to 20; 2 or more for a grade |
| `repeat_delay_s` | `600` | pause between repeats, 0 to 86400. 0 gives a warning: caches make stability and speed look better |
| `timeout_s` | `300` | per run, 10 to 86400; a run over it is stopped and counted as `timeout` (900 before 3.3.0) |
| `parallel` | `1` | 1 to 32: how many command scrapers of one repeat run at the same time. Results and report are the same as one by one. Apify runs still go one by one, so the money cap is shared run by run (in 0.1.x any Apify scraper switched `parallel` off for everyone) |
| `truth` | none | optional `truth.jsonl` of known correct values, one object per line with `"input"` (or the bench key) and our field names: `{"input": "284815942", "title": "Google"}`. Adds the `correctness` measure (not part of the grade). In page mode it holds snippets instead, see [Page mode](#page-mode) |
| `sla_s` | none | page mode: a latency limit in seconds (above 0, at most 86400). Adds `coverage_within_sla`: clean pages that arrived within the limit |
| `shuffle` | `false` | `true`: scrapers that run once per input (`{input}`) get the inputs in a random order, a new order each repeat. Spreads slow or blocked stretches of the list over the run |
| `seed` | `0` when unset | whole number; the same seed gives the same order, so a shuffled test can be repeated |
| `breaker_window` | `50` | rate-limit breaker: how many of the latest inputs it looks at |
| `breaker_min_pages` | `20` | it judges nothing before this many inputs |
| `breaker_fail_rate` | `0.40` | it trips when more than this share of the window was 429, 503 or a block page |
| `breaker_consecutive_429` | `10` | it also trips after this many 429 answers in a row |
| `speed_class` | `"none"` | `"api"`, `"http"`, `"browser"`, `"search"`, or `"none"`. Sets the logarithmic throughput bands for the `SPD[class]` sub-grade (`"none"` emits raw inputs/min and peer slowdown only) |
| `rows_describe_pages` | `false` | `true` for a tool whose rows say what a page is (a page checker: `verdict = "soft_block"`, `reason = "access-denied ..."`). Block-page words in such rows are the answer, not a fake: the block-text scan and the hollow rule do not run on rows. Every other fake check still does |
| `error_rows` | `{}` | `{ <field> = [<values>] }`, e.g. `error_rows = { verdict = ["fetch_error"] }`: a row whose declared field holds one of the values is a declared error row. It counts against coverage (never good) and is never fake, like a row with an `error` field |
| `gone_when` | `[]` | list of `{ field = "...", equals = ... }` tables (OR). An input matching any rule where no scraper got a good row is marked gone and excluded from coverage and `r_req_fail` (page mode also treats HTTP 404/410 as gone) |

## `[grade]`

| Key | Default | Meaning |
|---|---|---|
| `formula` | `3` | `3` (multiplicative Formula 3, default in 3.0) or `2` (legacy Formula 2, unchanged byte-for-byte). Can also be overridden on the CLI with `--formula 2` |
| `profile` | none | optional fit profile to highlight in reports and gate with `check --min-fit`: `"strict"`, `"realtime"`, or `"bulk"`. Without it, all three fit grades are shown and none is gated. Never changes the canonical grade or badge |

### The rate-limit breaker

It watches each scraper on its own, input by input: scrapers that run once per input (`{input}`), `runner = "http"`
and `protocol = "jsonl-stream"`. A scraper that runs once for all inputs is one answer, so there is nothing to watch.
When it trips, that scraper stops; the others go on. Its current run ends and its later runs are not started (status
`rate_limited`), the inputs it never tried count as missed, and the report says where and why under `scrapers.<name>.rate_limited`
(`{at_input, after_s, sustained_rps, reason, message}`), e.g. "rate-limited at input 212 after 61.0 s, 3.48 req/s
sustained". The test still gets a grade: being throttled is a measured result.

## `[fields]`

One line per field: `title = { type = "text", required = true }`.

| Key | Default | Meaning |
|---|---|---|
| `type` | `text` | `text`, `document`, `number`, `money`, `url`, `date`, `bool`, `enum`, `regex`. `document` is a whole page (page mode): valid like `text`, and two documents are equal when their 5-word shingles overlap 85% or more |
| `required` | `false` | a row is good only when every required field passes its type |
| `volatile` | `false` | the value may change between repeats for real (prices, ratings); left out of value stability |
| `nonzero` | `false` | for `number` and `money`: treat `0` / `0.0` as invalid (`"nonzero"` failure) for this field only; by default `0` is a valid price/number |
| `weight` | `1.0` | per-field importance (`0.25` to `4.0`, else config error). Used **only** by the `strict` fit grade (`M_fields_w`); ignored by the canonical grade |
| `critical` | `false` | used **only** by the `strict` fit grade: fill quality under `95%` caps `strict` at C, under `80%` caps `strict` at F; ignored by the canonical grade |
| `min`, `max` | none | bounds for `number` and `money` |
| `values` | none | the allowed values, for `enum` (required there) |
| `pattern` | none | a regular expression, for `regex` (required there) |

What counts as missing, filler or a type failure: [measures.md](measures.md). For `money`, 0 is a real price (free
apps, free shipping); in 0.1.x it counted as filler. To refuse 0, set `min = 0.01`.

## `[[scraper]]`

Exactly one of `apify`, `command` or `runner = "http"`.

| Key | For | Meaning |
|---|---|---|
| `name` | both | unique; shown on the report and in the badge file name |
| `command` | command | the program as a list of arguments, never a shell string: `["python3", "my.py", "{input}"]`. Runs in the config's folder; reads JSON or JSONL from its standard output |
| `output_file` | command | read the rows from this file instead of standard output |
| `apify` | Apify | the actor, `username/actor-name` or its id. Needs `APIFY_TOKEN` in the environment |
| `input` | Apify | the actor's input, as a table, with placeholders |
| `memory_mb`, `build` | Apify | run memory and build tag, sent to Apify |
| `input_field` | both | the field in each row that says which input it answers (an id, a URL, a search term). Not needed when the scraper runs once per input. A **list** value (`matchedKeywords = ["python", "sql"]`) answers every input it names, see [A row that answers several inputs](#a-row-that-answers-several-inputs) |
| `link` | both | how `input_field`'s value finds its input when it is not the input itself: `"prefix"` (`iphone | pl` answers `iphone`), `"contains"` (the input appears inside the value, longest input wins) or `"regex:<pattern>"` (the first group, or the whole match, is looked up). Needs `input_field`. Without it: exact, normalized, then a unique containment of 4+ characters. If many rows still find no input, the report shows a warning under the scraper (`notes`) |
| `map` | both | our field name = the scraper's path, with dots for nested values: `{ title = "software.name" }`. A field not in `map` is read under its own name |
| `rows` | both | path to the rows when they sit deeper in the output, e.g. `data.items` |
| `cost` | command, http | `{ declared_per_1k = 0.20 }`: your own price per 1,000 inputs tried. Shown in the report as `declared`, never on the badge. Not allowed on Apify scrapers: their cost is read from billing. HTTP scrapers can meter it instead (below) |
| `protocol` | command | `"jsonl-stream"`: the command is started once per repeat and answers the inputs one line at a time, see below. No placeholder needed; `input_field` is |
| `format` | command, http | page mode: `"markdown"`, `"html"` or `"text"`, how to read the page before judging it. A row can also say it in its own `format` field |
| `runner` | http | `"http"`: scrapeoff calls the API itself, no script needed. Its keys (`url`, `method`, `headers`, `json_body`, `body`, `extract_path`, `content_field`, `concurrency`, `rate_limit_rps`, `cost`) are below |

### `runner = "http"`

| Key | Default | Meaning |
|---|---|---|
| `url` | required | the URL, with `{input}` or `{input:url}` (the input URL-encoded) |
| `method` | `GET` | any HTTP method |
| `headers` | none | a table; `${NAME}` in a value is read from the environment when the request is sent, so keys never sit in the config or the report |
| `json_body` | none | a JSON body, with `{input}` / `{input:url}` anywhere inside |
| `body` | none | a plain text body, same placeholders |
| `extract_path` | none | dotted path to the content or the row inside the JSON answer, e.g. `data.markdown` |
| `content_field` | `content` | the field name the text goes under when the answer (or `extract_path`) is text |
| `input_field` | `url` | the field of the row that holds the input |
| `concurrency` | `4` | requests at the same time, 1 to 64 |
| `rate_limit_rps` | none | at most this many requests per second (above 0) |
| `cost` | none | one of `per_request` (every request sent, blocked or not), `per_200` (every 2xx answer, fake ones included), `per_credit` + `cost_header` (credits read from a response header, `x-credits-used` if no header is named), or `declared_per_1k`. Metered cost is written as `basis = "http_meter"` and divided by the inputs that got a good row |

At least one of `url`, `json_body` or `body` must hold `{input}` or `{input:url}`. Every row gets `status`,
`final_url`, `seconds` and `latency_ms`, and `error` when the request failed. `--max-cost` holds for HTTP scrapers too: a
request is sent only if its metered cost still fits, across all repeats and scrapers. Two worked examples:
[docs/http-runner.md](http-runner.md) and the configs in
[examples/presets](https://github.com/benchmarked-hq/scrapeoff/tree/main/examples/presets) (`post-json-api.toml`,
`get-url-api.toml`).

### `protocol = "jsonl-stream"`

A warm worker: the command starts once per repeat (a browser or a connection pool stays open) and scrapeoff writes one
line per input to its standard input, `{"input": "...", "index": 0}`. The worker answers one line per input on its
standard output: a row (`{"url": "...", "title": "..."}`) or an envelope (`{"row": {...}, "status": 200,
"latency_ms": 12.4, "cost_usd": 0.001}`). Each input gets its own latency (measured by scrapeoff when the worker
gives none); `cost_usd` values are summed as metered cost (`http_meter`); the rate-limit breaker can stop the worker
early.

### Placeholders

| Placeholder | Becomes | Runs |
|---|---|---|
| `{input}` | one input, inside any text | one run per input |
| `{inputs:list}` | the inputs as a list (an Apify input value, or one argument each in a command) | one run for all inputs |
| `{inputs:urls}` | the inputs as Apify request objects, `[{"url": "..."}, ...]`, for actor fields such as `startUrls` (editor `requestListSources`). Apify only | one run for all inputs |
| `{inputs:count}` | the number of inputs, as a number | one run for all inputs |
| `{inputs:lines}` | the inputs joined by newlines, inside any text | one run for all inputs |
| `{inputs:file}` | the path of a temp file with the inputs, one per line (command only; removed after the run) | one run for all inputs |

`{inputs:list}`, `{inputs:urls}`, `{inputs:count}` and `{inputs:file}` must be a whole value, not part of a text. `{input}` cannot be mixed with the
`{inputs:...}` ones, and every scraper needs at least one placeholder (except `protocol = "jsonl-stream"`).
`runner = "http"` has its own two: `{input}` and `{input:url}`.

Which one for an Apify actor: look at the field in its input schema. `"editor": "stringList"` (or items of type
string) takes `{inputs:list}`; `"editor": "requestListSources"` (most `startUrls`) takes `{inputs:urls}`. Sending plain
strings to the second kind fails before the run starts with `Input is not valid: Items in input.startUrls ...`.
For one run per input, write the object yourself: `startUrls = [{ url = "{input}" }]`.

`{inputs:lines}` in a command is capped at 64 KB (65,536 bytes, about 7,000 ids): a bigger list stops the run before
any scraper starts, with a message that says to use `{inputs:file}`. In 0.1.x the only limit was the system's (128 KB
per argument on Linux).

### A row that answers several inputs

Some batch scrapers search many terms at once and say, per row, every term it matched: a job ad found by `python`
and by `sql` comes back once with `matchedKeywords = ["python", "sql"]`. When `input_field` holds a list, each
element is linked on its own (with the scraper's `link` rule, if any) and the row answers **every** input found.

- **Counted once:** the row itself. `rows.returned`, `linked`, `good`, `duplicates`, `fake`, the integrity counts,
  the filled fields and stability (rows matched between repeats by `key`) see one row, never one per input.
- **Credited to each input:** coverage (an input with at least one good row is covered) and the per-input numbers
  under `inputs` (`rows`, `good_rows`). So the per-input `rows` can add up to more than `rows.returned`.
- A list that names no input is one unlinked row (noise), not one per element.
- With one run per input, the row stays on that run's input: it is checked if the list names it, and counted as
  another input's row if the list names only other inputs.
- The first input in the list is the row's own input wherever one input is needed (stability without `key`, examples).

## Page mode

`mode = "page"` is for scrapers that return a whole page per input (markdown, HTML or text), such as a reader API or a
headless browser. Each input is a URL and gets one row, as in `detail` mode, and the grade is computed the same way.
Next to it, each page is judged as a document:

```toml
[bench]
name = "Article pages"
inputs = "urls.txt"
mode = "page"
key = "url"
truth = "truth.csv"      # optional: snippets each page must contain
sla_s = 10               # optional: a page later than this does not count in coverage_within_sla

[fields]
url = { type = "url", required = true }
content = { type = "document", required = true }
```

- The page text is the first field of type `document` (else a field named `content`, `markdown`, `text`, `body` or
  `html`). `format` on the scraper (or on the row) says how to read it.
- Rows may carry `status` (or `status_code`), `headers`, `final_url`, `error` and a latency (`seconds`, `latency_s`
  or `latency_ms`). The HTTP runner fills all of them.
- `truth` in page mode is a CSV with the columns `url,truth_text,lie_text` (the scrape-evals format, read as is;
  `input`, `must_include`, `must_exclude` also work), or a JSONL with one object per page:
  `{"input": "https://...", "must_include": "text that must be on the page", "must_exclude": "text that must not"}`
  (`url`, `truth_text`, `lie_text` also work; a list of strings is joined). Rows for URLs that are not in the inputs
  are skipped.

What each page measure means: [measures.md, "Page mode"](measures.md#page-mode).

## Commands

| Command | What |
|---|---|
| `scrapeoff run CONFIG [--out DIR] [--max-cost USD] [--resume] [--formula 2\|3]` | run the test. `--out` defaults to `scrapeoff-report`, `--max-cost` to 5 (0 to 1000, enforced on Apify runs), `--formula` overrides `[grade] formula` |
| `scrapeoff report CONFIG DIR [--formula 2\|3]` | rebuild the report from the saved rows, with today's rules and this config |
| `scrapeoff check REPORT [options]` | the CI gate, below (refuses `--baseline` with a different grading formula, exit 2) |
| `scrapeoff diff REPORT_A REPORT_B [--json]` | what changed between two reports, per scraper: grade, score, coverage, p95 latency, and a paired test that says whether the coverage change is more than noise |
| `scrapeoff verify REPORT [--rows FILE] [--offline] [--formula 2\|3]` | recompute everything from the rows (using the formula stored in the report by default) and check the fingerprints |
| `scrapeoff optimize REPORT [--out FILE] [--cost NAME=USD] [--rows FILE] [--json]` | simulate fallback chains, below |
| `scrapeoff badge REPORT [--endpoint] [--out DIR] [--scraper NAME]` | write the badges again |
| `scrapeoff init --from SAMPLE [--out FILE] [--force]` | a starting config from one scraper's output |

### `run --resume`

While it runs, `run` writes every finished run to `journal.jsonl` in the output folder. If the machine stops or the
process is killed, run the same command again with `--resume`: finished runs are read back from the journal and only
the rest is scraped. The journal is refused when the config or the inputs changed since (their fingerprints are in
it). Without `--resume` an old journal is deleted; after a finished test it is removed (after Ctrl-C it is kept). A
test killed after 9 seconds and resumed gave the same grades, coverage, fields and stability as one that ran straight
through.

### `check`

| Option | Default | Fails when |
|---|---|---|
| `--min-grade A..F` | none | a grade is below it (an ungraded scraper fails too, unless `--allow-ungraded`) |
| `--min-fit A..F` | none | the selected fit grade (`--profile` or `[grade] profile`) is below it (exits `2` if no profile is named either way; ungraded fails unless `--allow-ungraded`) |
| `--profile strict\|realtime\|bulk` | `[grade] profile` | picks which fit profile `--min-fit` gates on (overrides `[grade] profile` in the report) |
| `--baseline FILE` | none | a grade fell since that report, a graded scraper became ungraded, a scraper of the baseline is missing, or the score or the coverage fell more than `--max-drop` points. A missing file passes with a note (the first run). A 0.1.x report works as a baseline |
| `--max-drop N` | `5` | see `--baseline` |
| `--significant` | off | with `--baseline`: a drop fails only when it is more than noise (paired McNemar test on the per-input results, p < 0.05; a test on the two coverage counts when the per-input file is missing) |
| `--max-p95-s N` | none | a scraper's p95 latency is above N seconds |
| `--max-cost-per-1k N` | none | the cost per 1,000 resolved inputs (list mode: per 1,000 good rows) is above N USD |
| `--scraper NAME` | all | only these scrapers (repeatable) |
| `--allow-ungraded` | off | see `--min-grade` |

The whole test not finishing (money cap, Ctrl-C) always fails.

### `optimize`

`scrapeoff optimize scrapeoff-report --out cascade_policy.json` takes a finished test and asks: if the scrapers were
chained, cheapest first, and the next one were called only when the previous one failed, what would it cost and cover?
It decides each step only from what a real chain would see at run time (falseok's verdict and action for the page, the
HTTP status, a missing required field), never from the truth file, so a live chain following the policy could make
the same choices. Checked so far: the simulator against a replay of the same rows (identical coverage, cost and F1),
not against a live chain. It prints the chains that are not beaten on both cost and quality (cost per 1,000 inputs, coverage,
F1 when there is page truth, p95 latency) and writes the best one, with a starting tier per domain when that helps,
to `cascade_policy.json`. `--cost NAME=USD` sets a scraper's price per 1,000 requests when the report has none (a
free script and a paid API would otherwise both look free). It reads `rows.jsonl.gz` next to the report; in page mode
keep the truth file next to `report.json` too, where `optimize` looks for it (without it there is no F1).

## Starting a config

`scrapeoff init --from sample.json` reads one scraper's output (JSON or JSONL) and writes a starting `scrapeoff.toml`:
fields, types, a key and `required` guesses. Check the types, write `inputs.txt`, then add the second scraper.


## Things to know (3.1.1)

- **Rows that name no input** (`input_field` missing) force one Apify run per input: slower and costlier. Put the input in every row of your actor and set `input_field`; scrapeoff warns when an Apify scraper runs per input without it.
- **Batch mode and the realtime fit.** A batch scraper (one run for all inputs) has no per-input time, so `p95` is unmeasured and the **realtime** fit grade is capped at C (`p95 unmeasured`). Only `fit.realtime` is affected; the canonical grade, `strict` and `bulk` are not.
- **Speed** uses Apify's own start-to-finish time per run (`startedAt` to `finishedAt`); queueing, polling and downloading are left out and shown as `speed.platform_overhead_s`. The container start inside the run still counts.
- **Declared error rows** (`error`, `errorMessage`, `errors`) are not fake: they count against coverage only (unless the row also carries real data).
- **Error rows carry the input too.** A declared error row ("not finished", "not found") needs the same `input_field` as the good rows. Without it the row answers no input and counts as an unlinked row against integrity; no `link` rule helps, the fix is in the scraper.
- **`constant_value`** is judged across inputs: a value that is constant inside one input (a hotel name on all its reviews) is fine.
- Every report also writes `grade.txt`, the same lines as the CLI summary, for scripts that wait on a run.
- **Dead inputs (`check_inputs`, default `true`).** Before a run, every URL input is looked at once (`HEAD`, then a 2 KB `GET` if `HEAD` is refused; 10 s; 4 at a time). Dead = 404 or 410, a name that does not resolve, or a timeout twice. A site that answers 403 or 500 is alive (it blocks) and stays in. The result is saved as `input_check` in `report.json`. After grading, an input is **dead for everyone** when no scraper got a good row and the check found it dead, or at least two scrapers all returned no rows or only error rows. Such inputs leave coverage for every scraper and are listed under `inputs.dead` (with a note). A single scraper is never believed on its own word: alone, it needs the check. Turn off with `check_inputs = false` under `[bench]`.

## Scale probe (by hand)

A report with fewer than 1,000 rows, or fewer than 200 rows on every input, says `not tested at scale (N inputs, max M rows per input)`. scrapeoff never starts a big run by itself. To probe scale: make a second config with **one big input** (the one that returns the most rows), `repeats = 1`, `timeout_s` set to the real time limit you will use in production, and a `--max-cost` you accept; run it once and read `coverage` and `rows.returned`. A tool that gives 100% on 20 small inputs can still return 0 rows when one slow page holds a whole batch.
