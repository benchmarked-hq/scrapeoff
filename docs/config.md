# scrapeoff.toml reference (config_version 1)

Every key is checked: an unknown key, a wrong type or a missing value stops the run before
any scraper starts, with a message that names the key. Relative paths are relative to the config file.

## Top level

| Key | Required | Meaning |
|---|---|---|
| `config_version` | yes | `1` |
| `[bench]` | yes | the test |
| `[fields]` | yes | the fields you measure, at least one |
| `[[scraper]]` | yes | one block per scraper |

## `[bench]`

| Key | Default | Meaning |
|---|---|---|
| `name` | required | shown on the report |
| `inputs` | required | `inputs.txt` (one input per line) or `inputs.jsonl` (`{"input": "...", "key": "..."}` per line). Empty lines are skipped; a repeated input is an error. 20 or more for a grade |
| `mode` | `detail` | `detail`: one row expected per input (product pages, app pages). `list`: many rows per input (searches, category pages) |
| `key` | none | a declared field that identifies a row; rows are matched across scrapers and repeats by it, and duplicates inside a run are counted |
| `repeats` | `2` | 1 to 20; 2 or more for a grade |
| `repeat_delay_s` | `600` | pause between repeats, 0 to 86400. 0 gives a warning: caches make stability and speed look better |
| `timeout_s` | `900` | per run, 10 to 86400; a run over it is stopped and counted as `timeout` |
| `parallel` | `1` | 1 to 32: how many command scrapers of one repeat run at the same time. Results and report are the same as one by one. Ignored (one by one) when the bench has any Apify scraper, so the money cap is shared run by run |
| `truth` | none | optional `truth.jsonl` of known correct values, one object per line with `"input"` (or the bench key) and our field names: `{"input": "284815942", "title": "Google"}`. Adds the `correctness` measure (not part of the grade) |

## `[fields]`

One line per field: `title = { type = "text", required = true }`.

| Key | Default | Meaning |
|---|---|---|
| `type` | `text` | `text`, `number`, `money`, `url`, `date`, `bool`, `enum`, `regex` |
| `required` | `false` | a row is good only when every required field passes its type |
| `volatile` | `false` | the value may change between repeats for real (prices, ratings); left out of value stability |
| `min`, `max` | none | bounds for `number` and `money` |
| `values` | none | the allowed values, for `enum` (required there) |
| `pattern` | none | a regular expression, for `regex` (required there) |

What counts as missing, filler or a type failure: [measures.md](measures.md). For `money`, 0 counts as filler; use
`number` for a price that can really be 0.

## `[[scraper]]`

Exactly one of `apify` or `command`.

| Key | For | Meaning |
|---|---|---|
| `name` | both | unique; shown on the report and in the badge file name |
| `command` | command | the program as a list of arguments, never a shell string: `["python3", "my.py", "{input}"]`. Runs in the config's folder; reads JSON or JSONL from its standard output |
| `output_file` | command | read the rows from this file instead of standard output |
| `apify` | Apify | the actor, `username/actor-name` or its id. Needs `APIFY_TOKEN` in the environment |
| `input` | Apify | the actor's input, as a table, with placeholders |
| `memory_mb`, `build` | Apify | run memory and build tag, sent to Apify |
| `input_field` | both | the field in each row that says which input it answers (an id, a URL, a search term). Not needed when the scraper runs once per input |
| `map` | both | our field name = the scraper's path, with dots for nested values: `{ title = "software.name" }`. A field not in `map` is read under its own name |
| `rows` | both | path to the rows when they sit deeper in the output, e.g. `data.items` |
| `cost` | command | `{ declared_per_1k = 0.20 }`: your own price per 1,000 resolved inputs. Shown in the report as `declared`, never on the badge. Not allowed on Apify scrapers: their cost is read from billing |

### Placeholders

| Placeholder | Becomes | Runs |
|---|---|---|
| `{input}` | one input, inside any text | one run per input |
| `{inputs:list}` | the inputs as a list (an Apify input value, or one argument each in a command) | one run for all inputs |
| `{inputs:count}` | the number of inputs, as a number | one run for all inputs |
| `{inputs:lines}` | the inputs joined by newlines, inside any text | one run for all inputs |
| `{inputs:file}` | the path of a temp file with the inputs, one per line (command only; removed after the run) | one run for all inputs |

`{inputs:list}`, `{inputs:count}` and `{inputs:file}` must be a whole value, not part of a text. `{input}` cannot be mixed with the
`{inputs:...}` ones, and every scraper needs at least one placeholder.

`{inputs:lines}` is one argument, and Linux caps one argument at 128 KB (about 15,000 ids): for more inputs use `{inputs:file}`.

## Starting a config

`scrapeoff init --from sample.json` reads one scraper's output (JSON or JSONL) and writes a starting `scrapeoff.toml`:
fields, types, a key and `required` guesses. Check the types, write `inputs.txt`, then add the second scraper.
