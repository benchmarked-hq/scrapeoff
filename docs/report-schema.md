# report.json, schema 1 (frozen)

Code: `scrapeoff/report.py`. **Rule: only additions.** A later scrapeoff may add keys anywhere; readers (including `check`
and `verify` of 0.1) ignore keys they do not know. A key is never renamed, removed or given another meaning; a new meaning
gets a new key. Units are in the names (`_usd`, `_s`); times are ISO 8601 in UTC.

A measure is always `{value, numerator, denominator, n}`: `value` is a share 0..1 (or `null` when `denominator` is 0),
so any later formula can be recomputed from the same report.

## Top level

| Key | Meaning |
|---|---|
| `schema` | `1` |
| `tool` | `"scrapeoff"` |
| `versions` | `{scrapeoff, falseok, python}` that ran the test |
| `created_at`, `started_at`, `finished_at` | report written; first run started; last run ended |
| `bench` | `{name, mode, key, repeats, repeat_delay_s, timeout_s}` |
| `config` | the parsed `scrapeoff.toml`, values of secret-looking keys (token, secret, password, api key, auth, cookie, session) replaced by `"[redacted]"` |
| `config_redacted` | how many values were replaced |
| `config_fingerprint` | sha256 of the embedded config before redaction |
| `config_changed_since_run` | `true` when the report was rebuilt (`scrapeoff report`) with a config that differs from the one the runs used (e.g. a fixed `map`) |
| `inputs` | `{count, fingerprint, values: [{value, key?}]}` |
| `truth` | `null`, or `{file, fingerprint, error}` |
| `money` | `{budget_usd, spent_usd}`: the cap given and the billed total |
| `complete` | every planned run ran, no Ctrl-C, nothing stopped by the money cap |
| `interrupted` | Ctrl-C |
| `runs_planned` | runs the config asks for |
| `rows_file` | `{name: "rows.jsonl.gz", fingerprint, rows}`: sha256 of the gzip file's bytes |
| `falseok` | `{version, rules_fingerprint, ...}`: part of the grade's identity |
| `scrapers` | object, scraper name -> measures (below), in config order |
| `disagreement` | see below |
| `runs` | list, see below |

## `scrapers.<name>`

| Key | Meaning |
|---|---|
| `scraper`, `kind` | name; `apify` or `command` |
| `label` | `verifiable` (Apify: anyone can re-download the datasets) or `self-reported` (command) |
| `runs` | `{planned, by_status: {ok, failed, timeout, budget_stopped, aborted}}` |
| `rows` | `{returned, linked, good, duplicates, fake, error_rows}` |
| `coverage`, `good_rows`, `fields_filled` | measures (`docs/measures.md`) |
| `fake_rows` | measure + `by_reason`, `examples` (≤ 5) |
| `fields.<field>` | measure + `required`, `failures: {missing, filler, type}` |
| `required_min` | lowest share among required fields |
| `inputs` | list per input: `{index, state: resolved/partial/missed, resolved (repeats), good_rows, rows, errors (≤ 3), duration_s}` |
| `speed` | `{duration_s, inputs_per_min}` |
| `cost` | `{basis: billed/declared/null, usd, per_1k_inputs_usd, per_1k_good_rows_usd, resolved_inputs, small_sample}` |
| `falseok_data` | falseok's whole-dataset issues per run |
| `stability` | `{runs_ok, values_same}` measures, `value`, `same_rows_between_repeats`, `examples` |
| `correctness` | only with `truth` |
| `grade` | `{letter: A-F or null, score, quality, parts, caps, reason, identity: {formula, falseok, falseok_rules}}` |

## `disagreement`

Two scrapers (`mode: "pair"`): `{scrapers: [a, b], matched_rows, only_<a>, only_<b>, fields: {<field>: {compared,
differ, share, not_comparable, one_missing, volatile, examples: [{match, <a>: value, <b>: value}]}}}`.
Three or more (`mode: "majority"`): `{scrapers, fields: {<scraper>: {<field>: {compared, deviates, share, examples:
[{match, value, majority}]}}}}`: "left the majority", never "wrong". Fewer than two: `{mode: null, reason}`.

## `runs[]`

`{index, scraper, repeat, input_index, status, error, run_id, dataset_id, actor_id, build, started_at, finished_at,
duration_s, cap_usd, rows_truncated, row_count, link, cost: {basis, usd, source, pricing_model, raw, ...},
rows_fingerprint}`. `rows_fingerprint` = sha256 of the canonical JSON list of the run's rows (after `rows` flattening),
in dataset order: `verify` re-downloads the Apify dataset and compares it.

## Files next to it

`rows.jsonl.gz`: one JSON per line `{run, scraper, repeat, input_index, link, row}`, gzip with mtime 0. Rows can hold
personal data: publish it only when you own the data. `report.html`, `report.md`, `badge-<name>.svg` and
`badge-<name>.json` (shields.io endpoint) are views of report.json; nothing in them is not in report.json.
