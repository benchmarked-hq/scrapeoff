<h1><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/logo-64.svg" width="48" alt="scrapeoff logo"> scrapeoff</h1>

**Put your scrapers in a scrapeoff.** Benchmark scrapers on the same inputs and catch silent breakage in CI.

scrapeoff runs several scrapers on the same inputs and measures them the same way: coverage, filled fields, fake rows
(block pages, captchas, filler), stability between repeats, disagreement, speed and cost.
It writes a report with a fixed schema, an A–F grade per scraper and a README badge, and it fails CI when a scraper gets worse.
A scraper is any command that prints JSON or JSONL, an HTTP endpoint set in the config (`runner = "http"`), or an actor on Apify.
Why: scrapers break quietly (a block page saved as a row, a field that turned empty, a repeat that disagrees with the first run), and a 200 status or a row count hides it. One scraper alone works too: the nightly check compares it with its own last good run.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/hero-dark.svg"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/hero-light.svg" alt="scrapeoff: same inputs, same rules, one scoreboard, with a split-flap scoreboard of real results"></picture>

How a run goes:

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/flow-dark.png"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/flow-light.png" alt="How scrapeoff works in three steps: list your scrapers in one small file, run them side by side on the same inputs twice, then every row is read and graded A to F with a badge and a report"></picture>

## What's new in 3.3

Fixes from grading 39 real tools at a 5-minute limit. The main grade formula does not change.

- **Real rows are no longer fake for a phrase in their text.** An ad that says "members only", a job listing
  "scheduled maintenance" among its skills, a review answer saying "pas disponibles": a row is fake when the block
  text is its content, not when one text field of a full row mentions the phrase. Block pages stored as rows stay fake.
- **`timeout_s` defaults to 300 seconds** (was 900). An explicit value still wins.
- **Rows that describe pages.** For a page checker, `[bench] rows_describe_pages = true` turns off the block-text scan
  and the hollow rule; `error_rows = { verdict = ["fetch_error"] }` declares which rows are error rows.
- **Composite key.** `key = ["product_id", "list", "category"]`: one item in two lists is not a duplicate.
- **The fill-rate cap names the field** ("lowest: salary 82%"), and rows are judged with falseok 0.8.
  See [CHANGELOG.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/CHANGELOG.md).

## What's new in 3.2

Two gaps found grading real Apify actors. The main grade formula does not change.

- **`{inputs:urls}`** passes the inputs as request objects (`[{"url": "..."}]`), for actor fields such as `startUrls`
  that refused a plain list. Same rules as `{inputs:list}`.
- **A row that answers several inputs** (a list in `input_field`, such as `matchedKeywords`) now links to every input
  it names. The row still counts once; only coverage and the per-input row counts credit each input.
  See [docs/config.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/config.md).

## What's new in 3.1.1

Fixes from testing 34 real tools. The main grade formula does not change.

- **Dead inputs are checked first.** URL inputs are looked at once before the run (`[bench] check_inputs`, on by default);
  dead ones, and inputs where two or more scrapers returned nothing, leave coverage and are listed under `inputs.dead`.
- **Rows that find no input are loud.** More than 10% unlinked rows adds a warning to the report, the CLI summary and
  `report.md`, with examples. New per-scraper option `link = "prefix" | "contains" | "regex:<pattern>"`.
- **Declared error rows are not fake.** A row with an `error` field and almost nothing else counts against coverage only.
- **A value constant across inputs** is still fake; one constant inside a single input (a name on all its reviews) is not.
- **Speed is net of the platform start**: measured on the platform's own run time, with the difference reported.
- **A "not tested at scale" line** for tests under 1,000 rows, so a small test is not read as a large one.
- `grade.txt` next to `report.json` (the summary lines, for scripts), and a bare number such as a car model `530`
  is no longer read as an HTTP error.

## What's new in 3.1

- **Grades by what you need.** Next to the main grade, three fixed profiles: `strict` (accuracy first: 2% fake rows is
  an F, a `critical` field under 95% caps it at C), `realtime` (latency per input) and `bulk` (throughput and price).
  CLI: `fit S:B R:C K:A`. Gate CI on one with `scrapeoff check report.json --min-fit B --profile strict`.
- **Fields can matter more**: `weight` and `critical` per field, used by `strict` only.
- **The main grade and the badge do not change**: the same as 3.0.0 on every report.
- Report page: cards fill the row, sub-grade numbers no longer cut off.

## What's new in 3.0

- **Much harsher grades (formula 3).** The score is now multiplied, not added: `coverage^2.5 × integrity × fields × stability`.
  1 input missed in 10 was an A, now it is a C. 2% fake rows was an A, now a C; 5% is an F. One field in six left
  half empty was an A, now a D. Hard caps on top, each written in the report with its reason.
- **Six sub-grades next to every grade**: `COV INT FLD STB | SPD CST`, so you see where a scraper wins and loses.
  Speed is graded per kind of scraper (`speed_class = "api" | "http" | "browser" | "search"`), price stays outside the grade.
- **Gone inputs**: `gone_when = [{field = "deleted", equals = true}]` leaves out what no source can return (deleted
  posts, 404 pages) instead of failing everyone on it. A scraper tested alone cannot use it to hide its misses.
- **Honest small samples**: under 100 inputs the letter is provisional (`A?`), and a grade band from the 95% interval
  sits next to the score.
- **Old numbers on demand**: `[grade] formula = 2` or `--formula 2` gives the 2.x grade byte for byte. The GitHub
  Action `@v2` installs 3.1; `@v1` stays on 2.0.0.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/judge-dark.png"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/judge-light.png" alt="One weak round sinks the whole score: 2% fake rows turn a perfect A into a C; next to it the six sub-grades and the strict, realtime and bulk fit grades of the official Hacker News API on 100,000 posts"></picture>

## What's new in 2.0

- **Faster and smaller.** On 100,000 Hacker News posts (377,788 rows): `scrapeoff report` 54.8 s -> 6.9 s, peak memory
  1.33 GB -> 0.14 GB; `verify --offline` 54.4 s -> 8.3 s; `report.json` 23.6 MB -> 25 KB (the per-input data moved to
  `inputs.jsonl.gz`).
- **25 bugs fixed, each with a test.** Real rows are no longer called fake (posts that share a title, a real title such
  as "Are You a Human?"), optional fields no longer cap a perfect source at B, a price of 0 is a price, "1.299 €" is 1299.
  Grades can move: [what changed and why](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/measures.md#what-changed-in-20).
- **Page mode** for scrapers that return whole pages: snippet recall and F1 against a truth file, a site that changed
  told apart from a scraper that missed, and 429 throttling kept apart from the quality of what was delivered.
- **`runner = "http"`**: test any HTTP API straight from the config, keys from the environment, cost counted per
  input that got a good row, not per "200 OK".
- **Honest statistics**: 95% intervals, p50/p95/p99 latency, a paired test that says whether a gap is more than
  noise, `check --significant` and `scrapeoff diff`.
- **Long runs**: a rate-limit breaker per scraper, `run --resume` after a crash, and `scrapeoff optimize` to find the
  cheapest fallback chain.
- **Evidence**: for every failed, fake or disagreeing input, the rule that fired and the start of the page, with
  filters in `report.html`.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/v1v2-dark.svg"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/v1v2-light.svg" alt="scrapeoff 2.0 vs 0.1.1 on the same 100,000 Hacker News posts: report 7.9x faster, 9.5x less memory, report.json 975x smaller"></picture>

Coming from 0.1.x: [Upgrading](https://github.com/benchmarked-hq/scrapeoff/blob/main/README.md#upgrading-from-01x). All changes: [CHANGELOG.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/CHANGELOG.md).

## Install

```bash
pip install scrapeoff
```

Python 3.11 or newer (in a virtual environment, activate it first so the `scrapeoff` command is found). The only dependency is [falseok](https://github.com/benchmarked-hq/falseok), which spots block
pages and fake "200 OK" content.

## Quick start: no account, no key, no money

The example in [examples/app-store](https://github.com/benchmarked-hq/scrapeoff/tree/main/examples/app-store) compares two free ways to read the same 20 App Store apps: Apple's
public lookup API (one request for all apps) and the public app page (one request per app). Both are short Python scripts
that print JSON.

```bash
git clone https://github.com/benchmarked-hq/scrapeoff
cd scrapeoff/examples/app-store
scrapeoff run scrapeoff.toml
```

It runs each scraper twice, 30 seconds apart. When we ran it (9 Dec 2026, home connection) it took 48 seconds and
ended with:

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/quickstart-dark.svg"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/quickstart-light.svg" alt="scrapeoff run on the App Store example: lookup-api A? and app-page B? (20 inputs, provisional) with six sub-grades and three fit grades each, then scrapeoff check prints ok"></picture>

Open `scrapeoff-report/report.html` in a browser. Then try the CI gate:

```bash
scrapeoff check scrapeoff-report/report.json --min-grade B
```

It prints `ok` with each scraper's grade and exits 0 (a `?` after a grade means provisional: under 100 inputs); a scraper below B would print `FAIL ...` and exit 1.

Your own scrapers: `scrapeoff init --from sample.json` reads the output of one of them (JSON or JSONL) and writes a
starting `scrapeoff.toml` with the fields, their types and a key. Add your inputs and a second scraper, then run.

## At scale

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/scale-dark.svg"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/scale-light.svg" alt="scrapeoff at scale: 100,000 Hacker News posts from two free APIs, run twice: 377,788 rows compared; graded by scrapeoff 3.0 with 3,209 deleted posts left out: official API A 99.98, 100.0% covered; Algolia B 80.83, 91.8% covered; 0 fake rows each"></picture>

A real run on 9 Dec 2026: the official Hacker News API against the Algolia search API, the same 100,000 post ids,
twice. Each scraper got its 100,000 ids through `{inputs:file}` and the two ran one after the other;
`parallel = 2` in `[bench]` starts them at the same time.

With the 3.0 rules and the 3,209 posts deleted since left out (`gone_when`): official API **A 99.98** (100.0% covered), Algolia **B 80.83** (91.8% covered), 0 fake rows each. The 2.0 rules, counting those posts, gave A 95.39 and B 88.89.
0.1.1 flagged 236 and 238 real posts as fake (different posts with the same title, and a real story called "Are You a
Human?") and gave B 89.41 and B 83.54. The search API missed 11,106 posts in both repeats; of the 177,786 rows both
returned for the same post and repeat, 64 have a different author and 2 a different title. Rebuilding this report
(`scrapeoff report`) takes 6.9 s with 0.14 GB of memory, against 54.8 s and 1.33 GB in 0.1.1.

## The config file

```toml
config_version = 1

[bench]
name = "App Store app details"
inputs = "apps.txt"        # one input per line (or inputs.jsonl); 20 or more for a grade
mode = "detail"            # detail: one row per input; list: many rows per input (searches); page: whole pages
key = "app_id"             # matches rows across scrapers and repeats
repeats = 2                # 2 or more for a grade
repeat_delay_s = 600       # pause between repeats; 0 warns (caches flatter the numbers)
timeout_s = 300            # per run
# truth = "truth.jsonl"    # optional known values: adds a correctness measure

[fields]
app_id = { type = "text", required = true }
title  = { type = "text", required = true }
rating = { type = "number", min = 0, max = 5, volatile = true }
# types: text, document, number, money, url, date, bool, enum (values = [...]), regex (pattern = "...")

[[scraper]]
name = "lookup-api"
command = ["python3", "api.py", "{inputs:lines}"]   # a list of arguments, never a shell string
input_field = "id"                                  # which field of a row names its input (required when one run gets all inputs)
map = { app_id = "id", title = "name", rating = "stars" }
cost = { declared_per_1k = 0 }                      # optional, shown as "declared", never on the badge

[[scraper]]
name = "my-actor"
apify = "username/actor-name"
input = { ids = "{inputs:list}" }                   # typed: the list stays a list
input_field = "appId"
map = { app_id = "appId", title = "title", rating = "rating.value" }
```

| Section | Keys |
|---|---|
| `[bench]` | `name`, `inputs`, `mode`, `key`, `repeats`, `repeat_delay_s`, `timeout_s`, `truth`, `parallel`; new in 2.0: `sla_s`, `shuffle`, `seed`, `breaker_window`, `breaker_min_pages`, `breaker_fail_rate`, `breaker_consecutive_429` |
| `[fields]` | per field: `type`, `required`, `volatile`, `min`, `max`, `values`, `pattern` |
| `[[scraper]]` | `name`, then `command` (+ `output_file`, `protocol`) or `apify` (+ `input`, `memory_mb`, `build`) or `runner = "http"` (+ `url`, `method`, `headers`, `json_body`, `body`, `extract_path`, `content_field`, `concurrency`, `rate_limit_rps`); `input_field`, `map`, `rows`, `cost`, `format` |

Placeholders: `{input}` (one run per input), `{inputs:list}` (a real list in an Apify input), `{inputs:urls}` (`[{"url": ...}]` for an actor's `startUrls`), `{inputs:count}`,
`{inputs:lines}` (one argument, the inputs joined by newlines, at most 64 KB), `{inputs:file}` (path of a temp file, one input per line, for command scrapers with thousands of inputs): the `{inputs:...}` ones mean one run for all inputs, which then
needs `input_field`. A field you leave out of `map` is read under its own name. A wrong key, type or placeholder stops the run before any scraper starts. Every key, its default and its
limits: [docs/config.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/config.md).

## What the report holds

`scrapeoff run` writes a folder (`scrapeoff-report/` unless you give `--out`), and `report.html` in it looks like this (a real run: our App Store actor against two plain scripts):

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/report-dark.png"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/report-light.png" alt="report.html: one card per scraper with its grade tile (A?, A?, B?), score and grade band, six sub-grade tiles, bars for coverage, good rows, fields filled, stability and fake rows, and the cost per 1k inputs"></picture>

The whole folder:

| File | What |
|---|---|
| `report.json` | the summary, schema 2: versions, the config (secret-looking values redacted), every run, every measure with its numerator, denominator and 95% interval, the grade with its reason, disagreements with examples, paired tests. Keys are only ever added, never renamed (2.0 moved two keys out, once): [docs/report-schema.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/report-schema.md) |
| `inputs.jsonl.gz` | one line per input: its value and, per scraper, resolved / partial / missed. Its sha256 is in `report.json`; keep it next to it |
| `evidence.jsonl.gz` | for each failed, fake or disagreeing input (at most 200): the rule that fired and the start of the body |
| `report.html` | one page, nothing loaded from outside and no JavaScript, with differing values side by side and an inspector that filters failed, fake and disagreeing inputs |
| `report.md` | the summary table and the inputs that failed, for a README or a CI job summary |
| `badge-<scraper>.svg`, `badge-<scraper>.json` | the badge as an image and as a shields.io endpoint |
| `rows.jsonl.gz` | every row every scraper returned, linked to its input; its sha256 is in `report.json` |

The inspector, here on a small demo (a cheap HTTP scraper against a browser scraper): two "Just a moment..." pages
that came back as 200 OK, one product it never returned, and a price read as $21.90 instead of $219.00, each with the
rule that fired and the start of the body.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/inspector-dark.png"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/inspector-light.png" width="720" alt="The report inspector: tabs for all, failed, fake and disagreeing inputs; a block page caught as fake with its evidence, and a price disagreement $219.00 vs $21.90 shown as a word diff"></picture>

`scrapeoff report scrapeoff.toml scrapeoff-report` rebuilds the report from the saved rows (for example after fixing a
`map`) without scraping again.

## The grade and the measures

The grade is about quality only (Formula 3, default in 3.0; keep Formula 2 with `[grade] formula = 2` or `--formula 2`).
Speed and price sit next to it as sub-grades, never inside the main score.

```
score   = 100 × M_cov × M_int × M_fields × M_stab              (A ≥ 90, B ≥ 80, C ≥ 70, D ≥ 60, else F)
M_cov   = c ^ 2.5                                              c = coverage (× yield in list mode), gone inputs out
M_int   = (1 − f_eff)^12 × (1 − r_noise)^3 × (1 − r_req_fail)  mutually exclusive over max(rows.returned, 1)
M_fields = (0.80 × mean(F_i) + 0.20 × min(F_i)) ^ 2            F_i = max(0, 1 − e_i − 1.5 × φ_i) on resolvable inputs
M_stab  = S_runs × (S_rows × S_vals) ^ 2                       ok runs × (row overlap × value agreement)^2;
                                                               list mode: S_rows = 1 (a search may find new rows later)
```

No grade under 20 graded inputs, under 2 repeats, or when the test did not finish. Under 100 graded inputs the letter
is marked **provisional** (`A?` in reports, CLI and badge), and a 95% **grade band** (input-level Wilson interval, e.g.
`B–A`) sits next to the score.

**Hard caps** (every firing cap is recorded in `grade.caps`; percentage fake caps require `fake >= 2`):

| Trigger | Cap | Trigger | Cap |
|---|---|---|---|
| Effective fake rate `f_eff >= 5%` | **F** | Any required field `< 75%` (linked rows) | **F** |
| Effective fake rate `f_eff >= 2%` | **max C** | Any required field `< 90%` (linked rows) | **max C** |
| Effective fake rate `f_eff >= 1%` | **max B** | Good rows `< 75%` | **F** |
| Effective coverage `c < 60%` | **F** | Dead optional field `F_i < 10%` | **max D** |
| Effective coverage `c < 75%` | **max D** | Run reliability `runs_ok < 75%` / `< 95%` | **F** / **max C** |
| Effective coverage `c < 90%` | **max C** | Repeat stability `S_rows × S_vals < 0.85` | **max D** |

**Six dimension sub-grades** (`grade.axes`, shown in `report.html`, `report.md`, CLI and `report.json`):

- **`COV`**, **`INT`**, **`FLD`**, **`STB`**: `100 × M_axis` on the `A/B/C/D/F` scale.
- **`SPD[class]`**: good inputs/min on logarithmic `speed_class` bands (`api`, `http`, `browser`, `search`) times speed
  health (timeouts, 429s, `p95/p50` jitter). With `speed_class = "none"` (default): `SPD:—` plus raw inputs/min and
  `N.Nx slower than the fastest` against scrapers with `COV >= 50` and `fake < 5%`.
- **`CST`**: USD per 1k good rows (`A <= $0.25`, `B <= $1`, `C <= $5`, `D <= $20`, else `F`). Declared costs print `*`;
  unknown or small-sample costs print `?`.

**Fit grades by profile** (`grade.fit`, new in 3.1): three built-in use-case grades sit alongside the main grade in
`report.json`, `report.html`, `report.md` and the CLI (`fit S:B R:C K:A`), with the same `A–F` scale and provisional
`?`. The main (canonical) grade and README badge never change — fit grades never replace them.
- **`strict`** (accuracy-critical): tighter exponents on coverage, fakes, noise, fields, stability and timeouts, plus
  per-field `weight` (`0.25..4.0`) and `critical` (`< 95%` -> max C, `< 80%` -> F); ignores speed and cost.
- **`realtime`** (live UI / API enrichment): canonical score × `p95` latency and timeout/429 health; caps at C over 10 s
  or 2% timeouts (F over 30 s or 5%), and caps batch scrapers with unmeasured `p95` at C.
- **`bulk`** (ETL / backfill): balances quality (`canonical^0.85`), throughput (`SPD`, or peer slowdown when unset) and
  cost (`CST`, with caps over `$5/1k` -> max C and `$20/1k` -> F); inherits all canonical caps.
- Set `[grade] profile = "strict" | "realtime" | "bulk"` to highlight one in reports and gate CI with
  `scrapeoff check report.json --min-fit B [--profile ...]`.

Key measure rules:
- **Gone inputs**: `[bench] gone_when = [{field = "deleted", equals = true}, ...]` (and HTTP 404/410 in page mode)
  excludes inputs that no scraper resolved from coverage denominators and `r_req_fail` (warning above 20%). A scraper
  tested alone that marks over 20% of inputs gone is capped at C: nobody can confirm them.
- **Fields & filler**: `e_i` counts missing, wrong type, and `nonzero = true` zero failures; `φ_i` counts filler
  (`"N/A"`, `"null"`, `"Loading..."`, `{{title}}`) at 1.5× weight. Optional fields count only where some source found a
  value; `0` stays a valid price unless `nonzero = true`. `min(F_i)` requires support `>= max(10, 2% of good rows)`.
- **Integrity & fakes**: `f_eff = (fake_high + 0.5 × fake_medium) / rows` when `falseok` gives row confidence, else 1
  per fake row; `r_noise` counts duplicates + error rows + unlinked non-fake rows; `r_req_fail` counts linked non-fake
  non-noise rows failing a required field.
- **Disagreement & statistics**: pair/majority disagreement is never part of the grade; Wilson 95% CIs are computed at
  input level (`n = graded inputs`) alongside paired McNemar A/B tests (`paired_ab`).

Fake rows, caught as they stream past (224 of 225 on a set built after the rules were frozen, 1 false alarm in 4,145 real rows):

<picture><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/stream-dark.png" alt="99.6% of fake rows caught: the row Just a moment... is called FAKE, caught by its block phrase"></picture>

The exact rules: [docs/measures.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/measures.md). How two values are compared (number tolerance, currencies,
tracking parameters in URLs, dates): [docs/agreement.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/agreement.md).

## Badges

Each scraper gets a badge like `scrapeoff · app-page | B? · 98% covered · n=49` (`?` = under 100 inputs). The cost appears on it only when it was
billed by a platform (Apify), never when it was declared.

<img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/badge-ours.svg" alt="scrapeoff badge for ours"> <img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/badge-lookup-api.svg" alt="scrapeoff badge for lookup-api"> <img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/badge-app-page.svg" alt="scrapeoff badge for app-page">

- `badge-<scraper>.svg`: a plain image. Commit it next to your README when the result will not change.
- `badge-<scraper>.json`: a [shields.io endpoint](https://shields.io/badges/endpoint-badge). Commit this one when
  you rerun the test on a schedule: the job recommits the file and the badge follows.

```markdown
![scrapeoff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/OWNER/REPO/main/badges/badge-my-scraper.json)
```

`scrapeoff badge report.json [--endpoint] [--out folder]` writes them again from a report.

## In CI

An example week with the GitHub Action: on Saturday the site adds a login wall, the rows come back as login pages, the grade falls to D and the job fails until someone fixes it.

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/rematch-dark.png"><img src="https://raw.githubusercontent.com/benchmarked-hq/scrapeoff/main/docs/poze/rematch-light.png" alt="An example week of nightly runs: A from Monday to Friday, D on Saturday and Sunday after a login wall, A again on Monday; the CI log of Saturday ends in FAIL my-scraper: grade D, needs B or better, and the README badge shows D"></picture>

```bash
scrapeoff check scrapeoff-report/report.json --min-grade B --baseline last/report.json
```

Exit 0 passes, 1 fails. It fails when a grade is below `--min-grade`, when a grade fell since the baseline report,
when the score or the coverage fell more than `--max-drop` points (default 5), or when the test did not finish. A
missing baseline file passes with a note (the first run). `--scraper NAME` checks one scraper; `--allow-ungraded` lets
an ungraded scraper pass `--min-grade` (and a baseline grade that became ungraded).

New in 2.0:

- `--significant`: a drop against the baseline fails only when it is more than noise (paired test on the same inputs,
  p < 0.05). With 25 inputs, a scraper that lost 2 inputs by bad luck no longer breaks the build.
- `--max-p95-s 10`: fails when a scraper's p95 latency is over 10 seconds.
- `--max-cost-per-1k 2`: fails when it costs more than 2 USD per 1,000 resolved inputs (list mode: per 1,000 good rows).
- A graded scraper that became ungraded, or a scraper of the baseline missing from the report, now fails too.

`scrapeoff diff old/report.json new/report.json` prints, per scraper, the grade, score, coverage and p95 changes and
whether the coverage change is more than noise.

On GitHub, the [scrapeoff action](https://github.com/benchmarked-hq/scrapeoff-action) does the run, the check against the last good report, the job
summary, the report artifact and the badge commit on a schedule.

## verify

```bash
scrapeoff verify scrapeoff-report/report.json
```

Recomputes every measure, the grade and the disagreement from the embedded config and the rows, and checks the rows
file and `inputs.jsonl.gz` against their fingerprints (the per-input states are recomputed too, so editing them is
caught). For Apify runs it also downloads each dataset again by its id and compares the rows, and
reads each run's cost again (that needs the run owner's `APIFY_TOKEN`; without it the cost is "unchecked", not failed).
`--offline` skips Apify. Command scrapers are marked `self-reported`: their rows cannot be fetched again by anyone
else, so only the arithmetic can be verified.

## Apify actors

```bash
export APIFY_TOKEN=...          # from your Apify account settings; read only from the environment
scrapeoff run scrapeoff.toml --max-cost 1
```

- `--max-cost` is the money cap for the whole test in USD (default 5, at most 1000). scrapeoff shares it out between
  the runs and sends each share to Apify as the run's `maxTotalChargeUsd`, so Apify enforces it. A run that hit its cap
  is marked `budget_stopped` and the test gets no grade.
- The cost is what Apify billed for the run (`basis: billed`), read again at least 60 seconds after the last run ended,
  because the first figures are provisional. Every raw figure is kept, so the sum can be redone:
  [docs/cost.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/cost.md).
- When you run your own actor, Apify bills you platform usage, not the event prices a buyer would pay. Since 2.0 such
  runs are labelled `owner_wholesale` (with a `buyer_estimate_usd` next to them), and monthly-rental actors
  `rental_plus_usage`; neither goes on a badge. Compare your actor's price with others' by running theirs.
- Ctrl-C stops the running Apify run and writes a partial report with no grade.

## Page mode

For scrapers that return a whole page per URL (markdown, HTML or text): reader APIs, headless browsers, plain GET.

```toml
[bench]
mode = "page"
truth = "truth.csv"     # url,truth_text,lie_text: a snippet each page must hold, and one it must not
sla_s = 10              # optional latency limit

[fields]
url     = { type = "url", required = true }
content = { type = "document", required = true }
```

Next to the usual grade, each scraper gets snippet recall, precision and F1 (the scorer of scrape-evals (MIT),
rewritten to run in linear time and checked page by page against the original), how many pages falseok judged clean,
blocked or empty, the words per page, and:

- **target drifted vs scraper miss**: when no scraper finds the truth snippet but two or more return the same clean
  page, the site changed, and the page is set apart instead of blamed on the scrapers;
- **delivery**: pages lost to 429 or a used-up quota are counted apart from the quality of the pages that arrived
  (on 150 pages, one API delivered 113 and was throttled on 37);
- **coverage within the SLA**: clean pages that came back within `sla_s` seconds.

Details: [docs/config.md, "Page mode"](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/config.md#page-mode),
[docs/measures.md, "Page mode"](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/measures.md#page-mode).

## HTTP APIs without a script

```toml
[[scraper]]
name = "markdown-api"
runner = "http"
url = "https://api.example.com/v1/scrape"
method = "POST"
headers = { Authorization = "Bearer ${EXAMPLE_API_KEY}" }   # read from the environment, never written
json_body = { url = "{input}", formats = ["markdown"] }
extract_path = "data.markdown"
concurrency = 4
cost = { per_request = 0.001 }                              # or per_200, or per_credit + cost_header
```

The cost is divided by the inputs that got a good row, not by the "200 OK" answers: an API that charges $0.001 a
request and sends a block page on half of them costs $2.00 per 1,000 resolved inputs, and the report says so. A
command can also stay running and answer one input per line (`protocol = "jsonl-stream"`), so a browser starts once
per repeat instead of once per input. Two worked examples:
[docs/http-runner.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/http-runner.md) and
[examples/presets](https://github.com/benchmarked-hq/scrapeoff/tree/main/examples/presets) (`post-json-api.toml`,
`get-url-api.toml`).

## Long runs: breaker, resume, optimize

- **Rate-limit breaker**: when more than 40% of a scraper's last 50 inputs were 429, 503 or a block page, or after 10
  429s in a row, that scraper stops and the others go on. The report says where and at what speed, e.g.
  "rate-limited at input 212 after 61.0 s, 3.48 req/s sustained". The limits are `[bench]` keys.
- **`scrapeoff run scrapeoff.toml --resume`**: every finished run is written to `journal.jsonl` as it ends; after a
  crash or a kill, `--resume` scrapes only what is left. A test killed after 9 seconds and resumed gave the same grades
  as one that ran straight through.
- **`scrapeoff optimize scrapeoff-report --out cascade_policy.json`**: from a finished test, simulates chains such as
  "plain GET, then a browser only when the page needs JavaScript, then a paid API only when that fails", using only
  what a live chain would see (falseok's verdict, the HTTP status), never the truth file. It prints the chains that are
  not beaten on both cost and quality and writes the best one as a policy.

All options: [docs/config.md, "Commands"](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/config.md#commands).

## Privacy and secrets

- `rows.jsonl.gz` holds every row the scrapers returned. If they scrape people (names, profiles, contacts), so does
  this file: publish it only when you own the data. `report.json` holds a few example values too.
- Keys are read only from environment variables, never from files. Config values whose name looks secret (token,
  secret, password, api key, auth, cookie, session) are written as `[redacted]`.
- Before writing anything, scrapeoff searches every output (report, HTML, Markdown, badges, rows) for the value of every
  environment variable whose name looks secret (`TOKEN`, `SECRET`, `PASSW`, `API_KEY`, `AUTH`, `COOKIE`; values of
12 characters or more). If one is found, it refuses to write `report.json` and exits with code 3. Since 2.0 a finished
  (maybe paid) test is not thrown away: `rows.jsonl.gz` and a raw `runs.json` are kept, with the secret replaced by
  `[redacted]`.
- Header values for `runner = "http"` are written as `${NAME}` in the config and read from the environment when the
  request is sent, so the key is never in the report.

## Honest limits

- scrapeoff measures, it never gets around blocks. A blocked scraper is a measured result.
- A scraper that fills most fields from a list page and only one field from a detail page hides a blocked detail page:
  the row still looks full, and only the block phrases can catch it.
- Fake-row detection is rules, not magic: a block page in a language or wording it does not know can pass as a real row.
  How it was measured: [docs/measures.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/measures.md).
- A short `repeat_delay_s` lets caches make stability and speed look better than they are. The example uses 30 seconds
  to be quick; a real test should wait 10 minutes or more.
- A majority is not the truth: two copies of one source agree with each other.
- Commands run without a shell, with a timeout that stops the whole process group and a cap on output. A child process
  that leaves the group (`setsid`) survives the timeout; scrapeoff itself still stops on time.
  On Windows only the command itself is stopped, not its children (not tested on Windows).
- Command scrapers are self-reported, and their cost is whatever you declare.
- The billed cost is checked against each run's final figure on Apify, not against your monthly invoice
  ([docs/cost.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/cost.md)).
- The small `report.json` holds for scrapers that run once for all inputs. With a scraper run once per input
  (`{input}`), `report.json` still lists every run, as in 0.1.x, so it grows with inputs x repeats.
- `--max-cost` stops Apify and `runner = "http"` scrapers. A command scraper spends whatever its own script spends:
  scrapeoff only counts what you declare.
- `scrapeoff optimize` has been checked against a replay of the same rows, not against a live chain yet.
- Page truth goes stale: sites change. `target_drifted` catches the case where the scrapers agree on new content, not
  every case.

## Upgrading from 0.1.x

```bash
pip install -U scrapeoff
```

- **Configs**: unchanged (`config_version = 1`), with one exception: `{inputs:lines}` in a command now stops above
  64 KB; use `{inputs:file}` for long lists.
- **Report schema 1 -> 2**: `report.json` no longer holds `inputs.values` and `scrapers.<name>.inputs`; the same data
  is in `inputs.jsonl.gz` next to it. Keep the two files together when you copy, archive or publish a report. If
  your own code read those keys, read `inputs.jsonl.gz` instead
  ([docs/report-schema.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/report-schema.md)).
- **Grades can move on the same rows**, because 0.1.x was wrong in these cases: real rows called fake (repeated titles,
  a block word in a real title, JSON in a description, minority row types); optional fields capping a perfect source;
  stability punishing a failed run twice; a price of 0 counted as filler; "1.299 €" read as 1.299; list mode without
  yield; a declared cost that ignored coverage; dates more than 1 second apart counted as different. On the
  Hacker News test the official API went from B 89.41 to A 95.39.
- **CI**: `scrapeoff check --baseline` accepts a report written by 0.1.x. Because the rules changed, the first
  comparison may show a jump; if a grade fell for rule reasons, rebuild the baseline with 2.0 from its folder
  (`scrapeoff report scrapeoff.toml old-folder`, which needs its `rows.jsonl.gz`) or start a fresh baseline. `check`
  now also fails when a graded scraper becomes ungraded or a baseline scraper is missing.
- **verify**: 2.0 grades with formula 2 (`grade.identity.formula`). Given a 0.1.x report (schema 1, formula 1),
  `verify` still checks the files and fingerprints, then stops with one clear line instead of recomputing: verify old
  reports with the version that wrote them (`pip install 'scrapeoff<2'`), or rebuild them with `scrapeoff report`.
- **Apify cost**: runs of your own pay-per-event actor are `owner_wholesale` and rentals `rental_plus_usage` instead
  of `billed`, so their cost no longer appears on badges.

## License

MIT, see [LICENSE](https://github.com/benchmarked-hq/scrapeoff/blob/main/LICENSE). Made by [Benchmarked](https://benchmarked.website).
