# Changelog

## 3.3.0 (12 Dec 2026)

Fixes from grading 39 real tools at a 5-minute limit: real rows called fake for a phrase in their text, honest rows of a page checker called fake, one item in two lists called a duplicate.

- **Needs falseok 0.8** (`falseok>=0.8,<0.9`, was 0.7): rows are judged with the current rules, and `versions.falseok` in the report says which.
- **The fill-rate cap names the field.** "required field fill rate under 90% over linked rows: at most C (lowest: salary 82%)": the old text is kept as the prefix.
- **Fake rows: a block phrase mentioned by real text no longer makes the row fake.** A long text naming one phrase once past its opening is a mention; a strong phrase outside the title counts only when the row has no other long real text; a weak phrase on a row with other data counts only when it repeats across inputs; a row the scraper declares an error is an error row, not a fake one.
- **A field empty in every row is a note, not a data issue** (`falseok_data`), as in falseok 0.8.1+: with no earlier run there is nothing it was emptied from.
- **`timeout_s` defaults to 300 seconds** (was 900); `scrapeoff init` writes 300. An explicit value still wins.
- **Rows that describe pages.** `[bench] rows_describe_pages = true` turns off the block-text scan and the hollow rule on rows (a page checker that answers "access denied" is right, not fake); `[bench] error_rows = { <field> = [<values>] }` declares error rows by value: they count against coverage, never as fake.
- **Composite key.** `[bench] key = ["product_id", "list", "category"]`: rows are the same only when every part is equal, so one item in two lists is no longer a duplicate. A plain string works as before.
- **Money spent and no rows:** the cost sub-grade says `CST:n/a (no rows)` instead of a figure per 1,000 rows.
- **`speed_class` missing:** `run`, `report` and `measure` print one warning that there will be no speed letter; `measure` and `report` both read `speed_class` from the config.
- **Unlinked error rows:** when every unlinked row is an error row, the warning says to put the input in them instead of suggesting a `link` rule.

## 3.2.0 (10 Dec 2026)

Two gaps found grading our own Apify actors.

### Added

- **`{inputs:urls}`** placeholder: the inputs as Apify request objects, `[{"url": "..."}]`, for actor fields with the `requestListSources` editor (most `startUrls`). Same rules as `{inputs:list}` (a whole value, one run for all inputs); Apify scrapers only. Before, such actors refused the run: `Input is not valid: Items in input.startUrls ...`.
- **A list in `input_field` answers every input it names.** `matchedKeywords = ["python", "sql"]` now links the row to both inputs (each element through the scraper's `link` rule). The row is still counted once (rows, duplicates, fake, integrity, fields, stability); only coverage and the per-input `rows`/`good_rows` credit each input. Before, every such row was unlinked and a scraper with 4,000 good rows graded F. See `docs/config.md`, "A row that answers several inputs".

## 3.1.1 (10 Dec 2026)

Fixes from testing 34 real tools alone.

### Fixed

- **Rows that find no input are loud.** More than 10% of rows unlinked now adds a warning to `scrapers.<name>.notes`, to the CLI summary and to `report.md`, with example values. New scraper option **`link = "prefix" | "contains" | "regex:<pattern>"`** ties a value like `iphone | pl` to the input `iphone`.
- **Declared error rows are not fake.** A row with an `error` field and fewer than 3 valid fields is no longer marked hollow, constant or block text; it counts against coverage only.
- **`constant_value` across inputs.** A value constant inside one input (a name on all its reviews) is no longer fake; the same value across two or more inputs still is.
- **Speed is measured on Apify's own run time** (`startedAt` to `finishedAt`) instead of the client's wall clock; the difference is reported as `speed.platform_overhead_s`. Per-input Apify runs get a note.
- **A bare number is data, not an error page.** Car models `530`, `520`, `508` were read as HTTP 5xx; now a number alone is never a block (`HTTP 503`, `503 Service Unavailable` still are).

### Added (round 2)

- **Dead inputs.** `[bench] check_inputs = true` (default): URL inputs are looked at once before the run; dead ones (404/410/no DNS/timeout twice), and inputs where at least two scrapers returned nothing or only error rows, leave coverage and are listed under `inputs.dead`. New `scrapeoff/inputcheck.py`.
- **"Not tested at scale"** line (`scale` per scraper, CLI, `report.md`) for tests under 1,000 rows or under 200 rows on every input; docs for a hand-made scale probe.

### Added

- `grade.txt` next to `report.json`: the summary lines, for scripts that wait on a run.
- Config warning for an Apify scraper that runs once per input and has no `input_field`.
- Docs: batch mode and the realtime fit, `link`, speed, error rows (`docs/config.md`).

## 3.1.0 (10 Dec 2026)

Adds **fit grades by profile** (`strict`, `realtime`, `bulk`) alongside the canonical Formula 3 grade. The main
(canonical) grade, its caps, its score and README badges stay **identical** to 3.0.0.

### Added

- **Fit grades** (`grade.fit = {strict, realtime, bulk}` in `report.json`, Formula 3 only): each entry holds
  `{score, letter, caps}` (and `note` when cost is unknown in `bulk`), using the same `A–F` boundaries and provisional
  `?` under 100 inputs:
  - **`strict`** (accuracy-critical): `100 × c^3.0 × (1 − f_eff)^20 × (1 − r_noise)^4 × (1 − r_req_fail)^1.5 × M_fields_w^2.5 × M_stab_strict × (1 − t_timeout)^4`; caps `fake >= 2%` -> F, `fake >= 0.5%` -> max B, any `critical` field `< 95%` -> max C (`< 80%` -> F), plus all canonical caps. Ignores speed and cost.
  - **`realtime`** (live UI / API enrichment): `canonical_score × M_speed_rt^0.6` from per-input `p95` latency (`<= 1 s` = 100, `2 s` = 90, `5 s` = 75, `10 s` = 60, log in between) times timeout/429 health; caps `p95 > 10 s` or timeouts `> 2%` -> max C, `p95 > 30 s` or timeouts `> 5%` -> F, batch scrapers without per-input timing -> max C (`p95 unmeasured`).
  - **`bulk`** (ETL / backfill): `100 × (canonical/100)^0.85 × M_tput^0.25 × M_cost^0.35`, where `M_tput` uses `SPD/100` when `speed_class` is set or log-scale peer ratio (10x slower = 0.5) otherwise, and `M_cost` uses `CST/100` (unknown cost -> 1.0 with a note). Inherits every canonical cap plus `cost > $5/1k` -> max C and `> $20/1k` -> F.
- **Per-field importance** in `[fields]`: `weight` (default `1.0`, bounded `0.25..4.0`) and `critical` (default `false`),
  used only by `strict`; ignored by the canonical grade.
- **`[grade] profile = "strict" | "realtime" | "bulk"`** (optional) and **`scrapeoff check --min-fit A..F [--profile ...]`**:
  exits `1` when the selected fit grade is below the floor, or `2` if no profile is named in either config or CLI.
- **Views**: CLI summary appends `fit S:B R:C K:A` after the sub-grades; `report.md` adds a `Fit` column; `report.html`
  adds a 3-chip row under the 6 sub-grade tiles (hover shows score and caps/notes; configured `profile` is highlighted).
  Badges stay canonical-only.

### Fixed

- `report.html`: two scrapers no longer leave an empty third column (cards fill the row), and the sub-grade tiles
  show short numbers that fit (`65/m`, `6.0k`, `$.015`; the full value on hover).

## 3.0.0 (10 Dec 2026)

Default grading switches from Formula 2 to **Formula 3** (multiplicative, harsher, multi-axis) and the report schema
advances to **schema 3** (additive keys only; every schema-2 key is preserved). Old configs (`config_version = 1`) run
unchanged.

### Why grades changed

Formula 2's additive average (`0.45 × good_rows + 0.35 × fields_filled + 0.20 × stability`) handed out ~55 free points
from saturated stability and field averages. A scraper returning 10% fake block pages scored **95.5 (A)** — higher than
the spotless official Hacker News API (**95.39 A**) — and one dead field out of six dropped the score by only 5.8 points.

Formula 3 replaces the additive average with four multiplicative survival factors (`score = 100 × M_cov × M_int × M_fields × M_stab`):
10% fake rows drops from 95.5 (A) to **28.2 (F)**, 10% missing inputs drops from 90.0 (A) to **76.8 (C)**, and one dead
field in six drops from 94.2 (A) to **44.4 (F)**.

### How to keep Formula 2

Formula 2 stays selectable unchanged byte-for-byte for users who need historical numbers:
- in `scrapeoff.toml`: add `[grade]` with `formula = 2`;
- on the command line: pass `--formula 2` to `scrapeoff run`, `scrapeoff report`, or `scrapeoff verify`.

`scrapeoff verify` automatically recomputes with the formula stored in `report.json` (both formula 2 and formula 3).
`scrapeoff check --baseline` refuses to compare reports graded with different formulas (exits `2` with a clear message).

### Calibrated on real runs

Formula 3 was re-run on every real test we had (jobs, Google Play, App Store, Hacker News 100k) before release, and
three rules changed because of what that showed:
- **List mode does not grade row turnover.** A search returns new rows hours later (new job postings); the row-set
  overlap between repeats is reported, not graded. Without this, a fresh scraper lost to one serving cached results.
- **The failed-run cap starts under 95% of runs ok**, not at the first failure: one network error in 50 per-input runs
  is already counted in coverage.
- **A scraper tested alone that marks over 20% of its inputs gone is capped at C**: nobody can confirm them, and
  `gone_when` must not become a way to hide misses.

### Added

- **Formula 3** (`grade.identity.formula = 3`, default): multiplicative score across coverage (`c^2.5`), split mutually
  exclusive integrity (`(1 - f_eff)^12 × (1 - r_noise)^3 × (1 - r_req_fail)`), worst-field + 1.5× filler penalty
  (`(0.80 × mean(F_i) + 0.20 × min(F_i))^2`), and stability (`S_runs × (S_rows × S_vals)^2`), plus 13 hard caps
  (percentage fake caps require `fake >= 2`).
- **6 dimension sub-grades** (`grade.axes = {cov, int, fld, stb, spd, cst}`): shown in `report.json`, `report.md`,
  `report.html` (6-tile strip), and the CLI summary line. Never change the main score.
  - `[bench] speed_class = "api" | "http" | "browser" | "search" | "none"` (default `"none"`): logarithmic throughput
    bands times speed health (timeouts, 429s, p95/p50 jitter); with `"none"`, emits raw inputs/min and peer slowdown
    against scrapers passing `COV >= 50` and `fake < 5%`.
  - `CST`: cost per 1k good rows (`A <= $0.25`, `B <= $1`, `C <= $5`, `D <= $20`, else `F`); declared costs print `*`,
    unknown or small-sample costs print `?`.
- **Gone inputs** (`[bench] gone_when = [{field = "deleted", equals = true}, ...]`): OR list of `field`/`equals` pairs;
  in page mode, HTTP 404/410 also counts as gone when no scraper got a good row. Gone inputs leave coverage denominators
  and `r_req_fail`, are reported under `inputs.gone` (top-level and per scraper), and trigger a visible warning above 20%.
- **Field option `nonzero = true`** (default `false`): treats `0` / `0.0` as invalid for that field only while keeping
  `price = 0` valid by default.
- **Input-level Wilson 95% intervals and grade band** (`grade.grade_band`): Wilson `n` uses graded inputs rather than
  `inputs × repeats`; low..high letter band is shown next to the score.
- **Provisional grades** (`grade.provisional`): fewer than 100 graded inputs marks the letter as `A?` in reports, CLI,
  and badges (20 inputs remains the minimum to earn any grade).
- **Schema 3**: additive keys `grade.axes`, `grade.provisional`, `grade.grade_band`, `inputs.gone`, and
  `scrapers.<name>.inputs_gone`.

## 2.0.0 (10 Dec 2026)

The report schema changed (1 -> 2), so this is a major version. Old configs (`config_version = 1`) run unchanged,
except for the `{inputs:lines}` cap below. How to move over:
[README, "Upgrading from 0.1.x"](https://github.com/benchmarked-hq/scrapeoff/blob/main/README.md#upgrading-from-01x).

### Breaking

- `report.json` is schema 2. Two keys left it: `inputs.values` and `scrapers.<name>.inputs`. The same data now sits in
  `inputs.jsonl.gz` next to `report.json`, pointed to by `inputs.file` and `inputs.file_fingerprint`. Keep the two
  files together. `check` (also as `--baseline`) and `diff` accept schema 1 reports, and `scrapeoff report` rebuilds
  a 0.1.x folder as schema 2. The grade formula is now 2 (`grade.identity.formula`): `verify` checks a 0.1.x report's
  files and fingerprints, then says in one line to verify it with `scrapeoff<2` instead of recomputing it.
- Grades and measures can move on the same rows. Every change is listed in
  [docs/measures.md](https://github.com/benchmarked-hq/scrapeoff/blob/main/docs/measures.md#what-changed-in-20):
  fewer false fake rows, optional fields judged only where some source has a value, stability no longer multiplied by
  finished runs, a price of 0 is a real price, currency-aware number reading, list-mode yield, declared cost spread over
  the inputs tried, 15-minute date tolerance.
- `{inputs:lines}` in a command is capped at 64 KB; a bigger list stops the run before it starts. Use `{inputs:file}`.
- Apify runs of your own pay-per-event actor are labelled `owner_wholesale`, and monthly-rental actors
  `rental_plus_usage`, instead of `billed`. Only `billed` cost goes on a badge.
- `check --baseline` also fails when a graded scraper becomes ungraded, or when a scraper of the baseline is missing
  from the new report.

### Added

- Page mode (`mode = "page"`, field type `document`): snippet recall, precision and F1 against a truth file (the
  scrape-evals CSV format is read as is), pages that changed on the site (`target_drifted`) told apart from pages a
  scraper missed (`scraper_miss`), 429 and quota losses split from the quality of what was delivered, coverage within
  a latency limit (`sla_s`).
- `runner = "http"`: call any HTTP API from the config, keys from environment variables, cost metered per request,
  per 2xx or per credit (`cost.basis = "http_meter"`).
- `protocol = "jsonl-stream"`: a command started once per repeat that answers one input per line.
- Statistics: Wilson 95% intervals on coverage and good rows, latency p50/p90/p95/p99, a paired A/B test for every
  pair of scrapers (`paired_ab`).
- `check --significant`, `--max-p95-s`, `--max-cost-per-1k`; `scrapeoff diff A B`.
- A rate-limit breaker per scraper (`rate_limited` in the report) and `scrapeoff run --resume`.
- `scrapeoff optimize`: simulates fallback chains (cheap scraper first, the next one only when needed) and writes
  `cascade_policy.json`.
- `evidence` + `evidence.jsonl.gz`: what failed, was fake or disagreed, with the rule that fired and the start of the
  body; an inspector with filters in `report.html` (still no JavaScript).
- `[bench]` keys `shuffle` and `seed` (input order per repeat) and the breaker limits.
- Label `ci-attested` for command scrapers run in a public GitHub Actions job.

### Fixed

25 bugs, each with a test written first. Among them:

- real rows flagged fake: different posts with the same title, a real title such as "Are You a Human?", a JSON
  snippet inside a description, the input id copied into a field that has to hold it, a minority row type (comments
  next to stories) taken for a hollow row; and the hollow rule going blind once more than half of a run was blocked;
- a perfect source capped at B by optional fields it cannot fill;
- declared cost that ignored coverage; Apify owner runs and rentals shown as buyer prices;
- `0` rejected as a price; "1.299 €" read as 1.299; "2-pack $19.99" read as 2;
- the majority depending on the order of scrapers in the config;
- stability punishing a failed run twice; relative times ("3 hours ago") failing after a repeat delay; dates with a
  timezone compared in local time; `#/route` URLs of single-page apps merged into one;
- normal settings (`max_tokens = 4096`) redacted as secrets, `XAUTHORITY` taken for a secret, proxy passwords missed,
  and a finished paid run thrown away on exit 3 (now `runs.json` and the redacted rows are kept);
- `NaN` written into JSON; a list of tags refused as `text`; `parallel` switched off when any Apify scraper was in the
  bench (now only the Apify runs go one by one); the output cap not noticed on a command that exits fast.

### Faster

Measured on 100,000 Hacker News posts (377,788 rows), same machine, 0.1.1 against 2.0.0:

| | 0.1.1 | 2.0.0 |
|---|---|---|
| `scrapeoff report` | 54.8 s, 1.33 GB | 6.9 s, 0.14 GB |
| `scrapeoff verify --offline` | 54.4 s, 1.43 GB | 8.3 s, 0.14 GB |
| `scrapeoff run`, scrapers replaying the saved rows | 59.9 s, 1.32 GB | 11.8 s, 0.30 GB |
| `report.json` | 23.6 MB | 25 KB |

`run` streams rows to disk instead of holding them, a command scraper no longer waits 50 ms per run, and linking a row
that matches no input no longer scans every input.

## 0.1.1 (9 Dec 2026)

New report page, `parallel` runs, `{inputs:file}` for command scrapers with thousands of inputs, a smaller `report.json`.

## 0.1.0 (9 Dec 2026)

First release: coverage, good rows, filled fields, fake rows, stability, disagreement, speed and cost; A–F grade, badge, `check`, `verify`.
