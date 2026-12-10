# report.json, schema 2 (scrapeoff 2.0)

Code: `scrapeoff/report.py`. **Rule: only additions.** A later scrapeoff may add keys anywhere; readers ignore keys they
do not know. A key is never renamed or given another meaning; a new meaning gets a new key. Units are in the names
(`_usd`, `_s`); times are ISO 8601 in UTC.

**The one exception, schema 1 -> 2.** Two keys of schema 1 were removed, because on 100,000 inputs they made
`report.json` 23.6 MB: `inputs.values` and `scrapers.<name>.inputs`. Their data moved, unchanged, to
`inputs.jsonl.gz` next to `report.json` (below). Everything else is schema 1 plus new keys. Some values mean what
they meant but are computed by fixed rules (fake rows, `fields_filled`, `stability.value`, declared cost):
[measures.md, "What changed in 2.0"](measures.md#what-changed-in-20). `check` and `diff` of 2.0 read schema 1
reports; `verify` of 2.0 recomputes with the 2.0 rules, so on a schema 1 report it shows the measures as different.

A measure is always `{value, numerator, denominator, n}`: `value` is a share 0..1 (or `null` when `denominator` is 0),
so any later formula can be recomputed from the same report. `coverage`, `good_rows` and `coverage_within_sla` also
carry `wilson_95`.

## Top level

| Key | Meaning |
|---|---|
| `schema` | `2` |
| `tool` | `"scrapeoff"` |
| `versions` | `{scrapeoff, falseok, python}` that ran the test |
| `created_at`, `started_at`, `finished_at` | report written; first run started; last run ended |
| `bench` | `{name, mode, key, repeats, repeat_delay_s, timeout_s}` |
| `config` | the parsed `scrapeoff.toml`, values of secret-looking keys (token, secret, password, api key, auth, cookie, session) replaced by `"[redacted]"` |
| `config_redacted` | how many values were replaced |
| `config_fingerprint` | sha256 of the embedded config before redaction |
| `config_changed_since_run` | `true` when the report was rebuilt (`scrapeoff report`) with a config that differs from the one the runs used (e.g. a fixed `map`) |
| `inputs` | `{count, fingerprint, file: "inputs.jsonl.gz", file_fingerprint}`. `fingerprint` = sha256 of the inputs; `file_fingerprint` = sha256 of the gzip file's bytes. (Schema 1: `{count, fingerprint, values: [{value, key?}]}`) |
| `truth` | `null`, or `{file, fingerprint, error}` |
| `money` | `{budget_usd, spent_usd}`: the cap given and the metered total (Apify and `http_meter` cost) |
| `complete` | every planned run ran, no Ctrl-C, nothing stopped by the money cap |
| `interrupted` | Ctrl-C |
| `runs_planned` | runs the config asks for |
| `rows_file` | `{name: "rows.jsonl.gz", fingerprint, rows}`: sha256 of the gzip file's bytes |
| `falseok` | `{version, rules_fingerprint, ...}`: part of the grade's identity |
| `scrapers` | object, scraper name -> measures (below), in config order |
| `disagreement` | see below |
| `runs` | list, see below |
| `paired_ab` | two or more scrapers: a list, one item per pair, `{scrapers: [a, b], n_paired, a_ok, b_ok, both_ok, both_fail, a_only, b_only, rate_a, rate_b, diff, p_value, alpha, significant, verdict}`. An input is "ok" when it was resolved in every repeat; `p_value` is the exact McNemar test |
| `drift` | page mode with truth: `{total_with_truth, matched, target_drifted, scraper_miss, drifted_indices}` |
| `evidence` | when some input failed, was fake or disagreed: `{count, by_category: {failed, fake, disagree}, file: "evidence.jsonl.gz", file_fingerprint, items}`; `items` = the first 30, each body cut to 512 characters |
| `ci_attestation` | only when run inside GitHub Actions: `{provider: "github-actions", repository, run_id, sha, workflow, rows_fingerprint, inputs_file_fingerprint}` |

## `scrapers.<name>`

| Key | Meaning |
|---|---|
| `scraper`, `kind` | name; `apify`, `command` or `http` |
| `verifiable` | `true` for Apify scrapers |
| `label` | `verifiable` (Apify: anyone can re-download the datasets), `ci-attested` (run inside GitHub Actions; the report names the repository and the run, see `ci_attestation`) or `self-reported` |
| `runs` | `{planned, by_status: {ok, failed, timeout, budget_stopped, aborted, rate_limited}}` |
| `rows` | `{returned, linked, good, duplicates, fake, error_rows}` |
| `coverage`, `good_rows`, `fields_filled` | measures (`docs/measures.md`); the first two with `wilson_95: {low, high, center, n, level}` |
| `yield` | list mode only: measure, good rows against the best scraper's on the same queries |
| `fake_rows` | measure + `by_reason`, `examples` (≤ 5) |
| `fields.<field>` | measure + `required`, `failures: {missing, filler, type}` |
| `required_min` | lowest share among required fields |
| `speed` | `{duration_s, inputs_per_min, latency_s?: {p50, p90, p95, p99, n}}` |
| `cost` | `{basis, usd, per_1k_inputs_usd, per_1k_good_rows_usd, resolved_inputs, small_sample}`; `basis` is `billed`, `owner_wholesale`, `rental_plus_usage` (Apify, [cost.md](cost.md)), `http_meter`, `declared` or `null` |
| `falseok_data` | falseok's whole-dataset issues per run |
| `stability` | `{runs_ok, values_same}` measures, `value` (= `values_same.value`, 1.0 when nothing was compared; schema 1: `runs_ok × values_same`), `same_rows_between_repeats`, `examples` |
| `correctness` | only with `truth` (detail and list mode) |
| `rate_limited` | only when the breaker stopped this scraper: `{at_input, after_s, sustained_rps, reason, message}` |
| `page` | page mode: `{f1, f1_delivered, recall, precision, live_adjusted_f1}` (each `{value, n}`; `null` without truth), `excluded_hit_rate`, `tokens_per_page: {p50, p95, total_clean, n}`, `clean_token_ratio`, `cost_per_1m_clean_tokens_usd`, `verdicts` (each page's judgement is in `inputs.jsonl.gz`, key `page`) |
| `delivery` | page mode: `{attempted, delivered, throttled_429, delivered_rate, good_on_delivered, f1_delivered}` |
| `coverage_within_sla` | page mode with `sla_s`: measure + `sla_s`, `wilson_95` |
| `grade` | `{letter: A-F or null, score, quality, parts, caps, reason, identity: {formula, falseok, falseok_rules}}`; in list mode `parts.yield` too |
| ~~`inputs`~~ | schema 1 only; now a line per input in `inputs.jsonl.gz` |

## `disagreement`

Two scrapers (`mode: "pair"`): `{scrapers: [a, b], matched_rows, only_<a>, only_<b>, fields: {<field>: {compared,
differ, share, not_comparable, one_missing, volatile, examples: [{match, <a>: value, <b>: value}]}}}`.
Three or more (`mode: "majority"`): `{scrapers, fields: {<scraper>: {<field>: {compared, deviates, share, examples:
[{match, value, majority}]}}}}`: "left the majority", never "wrong". Fewer than two: `{mode: null, reason}`.

## `runs[]`

`{index, scraper, repeat, input_index, status, error, run_id, dataset_id, actor_id, build, started_at, finished_at,
duration_s, cap_usd, rows_truncated, row_count, link, cost: {basis, usd, source, pricing_model, raw, ...},
rows_fingerprint}`. `rows_fingerprint` = sha256 of the canonical JSON list of the run's rows (after `rows` flattening),
in dataset order: `verify` re-downloads the Apify dataset and compares it. `status` can now also be `rate_limited`.
Apify owner runs add `buyer_estimate_usd` to `cost`, rentals `monthly_rental_usd` ([cost.md](cost.md)).

One run per input (`{input}`) means one item per input per repeat, so `runs` grows with the inputs: the "small
report" holds for scrapers that run once for all inputs.

## Files next to it

| File | Line format |
|---|---|
| `inputs.jsonl.gz` | one line per input, in input order: `{"index": 0, "value": "49300026", "key"?: "...", "scrapers": {"<name>": {"state": "resolved", "resolved": 2, "good_rows": 2, "rows": 2, "errors": [], "duration_s": null}}}`. `state` is `resolved` (a good row in every repeat), `partial` or `missed`; `resolved` counts the repeats; `errors` holds ≤ 3. Its sha256 is `inputs.file_fingerprint` |
| `evidence.jsonl.gz` | one line per failed, fake or disagreeing (scraper, input), at most 200: `{category, scraper, input_index, input, status, headers, rule, context, body_preview, body_sha256}`; `disagree` lines add `left_label`, `left_value`, `right_label`, `right_value`, `diff` (word by word). `body_preview` ≤ 64 KB, `body_sha256` of the whole body; headers whose name looks secret are written as `[redacted]`. Its sha256 is `evidence.file_fingerprint` |
| `rows.jsonl.gz` | one JSON per line `{run, scraper, repeat, input_index, link, row}`, gzip with mtime 0. Its sha256 is `rows_file.fingerprint` |

Keep `inputs.jsonl.gz` next to `report.json` when you copy or publish a report: `verify` checks it against its
fingerprint and recomputes it from the rows, and `check --significant` and `diff` read the per-input results from it. Rows can hold personal data: publish `rows.jsonl.gz` only when you own the data; the same goes for
`evidence.jsonl.gz`, which holds the start of failed bodies. `report.html`, `report.md`, `badge-<name>.svg` and
`badge-<name>.json` (shields.io endpoint) are views of these files.

## Reading it

```python
import gzip, json
rep = json.load(open("scrapeoff-report/report.json"))
for line in gzip.open("scrapeoff-report/" + rep["inputs"]["file"], "rt"):
    item = json.loads(line)
    if item["scrapers"]["my-scraper"]["state"] == "missed":
        print(item["value"])
```
