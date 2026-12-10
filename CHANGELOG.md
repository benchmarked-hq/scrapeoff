# Changelog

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
