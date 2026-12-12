# Measures (report schema 2, scrapeoff 2.0)

Code: `scrapeoff/measure.py` (the reference), `scrapeoff/engine.py` (the fast path, kept identical to it),
`scrapeoff/fields.py`, `scrapeoff/page.py`, `scrapeoff/stats.py`. Every measure is `{value, numerator, denominator, n}`;
value is a share 0..1. Measures are recomputed from the runs + `rows.jsonl.gz` (`scrapeoff report`), and rows are linked
to inputs again with the current rules.

## What changed in 2.0

The same rows can get other numbers than in 0.1.x. Each change below fixes a case where 0.1.x was wrong, and each has a
test. On 100,000 Hacker News posts the official API went from B 89.41 to A 95.39 and the Algolia API from B 83.54 to
B 88.89, mostly because 236 and 238 real posts were no longer called fake and optional fields stopped capping the score.

| Change | 0.1.x | 2.0 |
|---|---|---|
| `repeated_title` | the same title on >= 3 inputs = fake | only when the other fields of those rows are missing or the same too (a repeated block template). Different posts, jobs or variants that share a title are real |
| weak `block_text` on a title | "Are You a Human?" as a title = fake | a weak hit only in a title-like field (`title`, `name`, `headline`, `*_title`, `*_name`...) of a row with other real data counts only when that title repeats on >= 3 inputs and >= 5% of the run. Strong hits and stub rows are still fake |
| `markup:<field>` | any JSON in a text field = fake | an HTML document always; JSON in a title always; JSON in other text fields (`body`, `description`) only when it hits a block phrase or has error keys (`error`, `status`, `statusCode`, `response`, `blocked`, `captcha`, `code`, `reason`) |
| `input_copied` | could flag every row when `input_field` is not the key | the field named in `input_field` is skipped, like the key |
| `hollow` | usual fields counted over all rows: blind above 50% blocked; minority row types (comments next to stories) flagged | usual fields counted over the rows that are filled, so it keeps working above 50% blocked; a full row that fills a recurring field of its own type is not hollow |
| `fields_filled` | every declared field over every resolved input | required fields as before; an optional field only over the inputs where some scraper (or the truth file) found a value for it. `fields.<f>` still shows the plain fill rate |
| declared cost | `declared_per_1k` x resolved inputs, so coverage cancelled out | `declared_per_1k` x inputs tried: at 50% coverage, $1 per 1k tried is $2.00 per 1k resolved |
| list mode | one good row per query was enough | `yield` multiplies coverage in the grade (below) |
| majority (3+ scrapers) | greedy grouping: result depended on the scraper order in the config | the same for any order (below) |
| money | 0 was filler | 0, "0.00", "$0" are prices; `min = 0.01` refuses them |
| numbers | "1.299 €" = 1.299; "2-pack $19.99" = 2 | "1.299 €" = 1299 (a dot + 3 digits next to a currency is thousands); the number next to the currency wins: 19.99, "2026 Model $499" = 499 |
| stability | finished runs x same values: a failed run was punished twice (coverage already counts it) | same values only; `runs_ok` is still reported |
| dates | equal only < 1 s apart; local timezone | equal within 15 minutes ("3 hours ago" read 10 minutes later); times with a timezone compared in UTC; `20261209T010000Z` has a time |
| URLs | `#...` always dropped | `#/route` and `#!/route` kept (single-page apps); `#top` still dropped. A key of `type = "url"` is matched as a URL |
| `text` | a list refused | a list of plain values (`["news", "tech"]`) is text |

## Field check (`fields.check`)
- `missing` (no value at the scraper's path), `filler` (`FILLER`: "", N/A, null, -, Unknown, TBD, Loading..., Untitled,
  [object Object]...; `PLACEHOLDER_RE`: {{title}}, ${title}, {title}, %TITLE%, lorem ipsum; the field's own name as its
  value, "Title" in `title`), `type` (does not parse as its type or is outside min/max), else `ok`.
  A price of 0 is a value, not filler (changed in 2.0).
- Numbers: "1,299.00", "1.299,00", "1 299", "USD 81,500 - 101,900" (first number). One comma with 3 digits after = thousands
  ("1,299" = 1299); one dot = decimal ("1.299" = 1.299), except next to a currency, where a dot with 3 digits after is
  thousands ("1.299 €", "1.299 lei" = 1299). When a currency sign or code is in the text, the number attached to it is
  taken ("2-pack $19.99" = 19.99).
- Dates: ISO (also the basic form `20261209T010000Z`), epoch seconds or milliseconds, and the formats in `_DATE_FORMATS`.
  A date with a timezone is turned into UTC.
- `text` and `document` accept a string, or a list of plain values with at least one real item.

## Good row
Linked to an input, has the key (if `bench.key`), every `required` field `ok`, not fake, not a duplicate key inside its run.

## Fake row (any of)
- `block_text` (`scrapeoff/blocks.py`): every string in the row (depth <= 4; JSON or HTML inside a value is unwrapped
  first) is searched, whole if <= 1,000 chars, else only its first 400 (a block page starts with its message; a real
  description may mention "you have been blocked" in its middle). Two kinds of hit:
  - strong: a phrase from `PHRASES` (block, captcha, rate limit, login wall, not-found, geo block; English + 20
    languages) or from falseok's in-data rules, inside a longer text (>= 10 other letters in the same title piece) or
    >= 5 words long. Counts alone.
  - weak: a whole value, or one piece of a title split on " | ", " - ", ": ", in `WHOLE` ("Access Denied",
    "Blocked - Indeed.com", "Not Found", "HTTP 429") or a phrase with nothing around it. Counts only when the row has no
    other string >= 200 chars without a hit: real apps, films and jobs carry these names ("Access Denied: Escape Room").
    A weak hit only in a title-like field, on a row with other real data (one more real text field or two more real
    fields), counts only when the same title repeats on >= 3 inputs and >= 5% of the run.
- `markup:<field>`: a text field holds an HTML document, or a title field holds a whole JSON object/array, or another
  text field holds JSON that hits a block phrase or carries error keys (`{"response":"block"}`, `{"error": ...}`).
- `hollow:<filled>/<usual>`: the row lacks more than half of the fields this scraper fills on >= 50% of its filled rows
  (from 20 rows and 3 such fields on, per scraper; "filled rows" are the rows with >= 3 real fields, once there are
  at least max(3, 10% of rows) of them). What a block, login or error page looks like once parsed, in any language.
  50%, not 90%: with 90% the rule went quiet as soon as > 10% of the rows were blocked (found in the proof). A full row
  that fills a field found on >= max(3, 5% of rows) but outside the usual ones is a minority type, not hollow.
- detail mode only: `input_copied` (a non-key text field equals the input; the key and the `input_field` field are
  skipped), `repeated_title` (the same title answers >= 3 different inputs in one run, and the other fields of those
  rows are missing or the same as well).
- both modes: `constant_value` (one value on > 30% of a run's rows, from 10 rows, text fields) only on values >= 40
  characters. Short values repeat for real: in a search ("Registered Nurse", "New York"; decided 9 Dec 2026 for list
  mode) and in detail pages too ("1,000,000,000+" installs on the 20 biggest apps of the Google Play probe, 9 Dec 2026:
  20 real rows were marked fake before this). A block page is caught by `block_text` and `repeated_title` instead.
- falseok's whole-dataset check (`check_rows`) runs per run on the mapped fields and is reported, not counted.

Proof (launch condition 3, 9 Dec 2026, rules of 0.1.0): big set 224/225 caught, 1 false alarm in 4,145 real rows; two
batches of real block pages never seen while writing the rules: 63/63 and 60/62 (phrases alone: 82-86%). The 2.0
changes remove false alarms on real rows and keep `hollow` working above 50% blocked; on the 100,000 Hacker News posts
they took the fake count from 236 and 238 to 0.

## Per scraper
- `coverage` = sum over repeats of inputs with >= 1 good row / (inputs x repeats). Failed runs count as 0. Has a
  `wilson_95` interval (below).
- The time limit is part of coverage: an input a run did not reach before `timeout_s` stopped it is a missed input, the same as one the scraper failed on. The same scraper can grade lower with more inputs per run when the limit, not the data, decides how many it answers.
- `good_rows` = good rows / (returned rows - error rows). An error row has a non-empty `error`, `errorMessage`,
  `error_message`, `#error` or `errors` and is not good: the scraper said plainly the input failed. It still loses
  coverage, like a scraper that says nothing; it just does not also count as a bad row. Has a `wilson_95` interval.
- `fields.<f>`: detail mode = resolved inputs whose chosen good row (first one) passes `f` / resolved (repeat, input)
  pairs; list mode = good rows passing `f` / good rows. In both, coverage alone punishes dropped inputs: the grade
  multiplies by coverage, so dividing fields by all inputs too punished a missed input twice (84% coverage with perfect
  rows gave C). Changed 9 Dec 2026 after the grade-ladder proof, before any release.
- `fields_filled` = sum of numerators / sum of denominators. Required fields count over all resolved inputs (detail) or
  matched rows (list), as in `fields.<f>`. An optional field counts only where some scraper or the truth file found a
  real value for it: on Hacker News a comment has no title and a story no parent, so an API that returns exactly what
  exists scored 82.8% in 0.1.x and 100% now. `required_min` = the lowest required field.
- `yield` (list mode only): good rows / the good rows of the best scraper on the same (repeat, input) pairs. The grade
  multiplies coverage by it, so a paginator that stops after one row per query no longer beats one that returns 50.
- `speed`: total run time, resolved inputs per minute, and `latency_s` (below) when there is per-input timing.
- `cost`: `billed`, `owner_wholesale` or `rental_plus_usage` (Apify, see cost.md), `http_meter` (`runner = "http"` or a
  worker's `cost_usd`) or `declared` (`declared_per_1k` x inputs tried); per 1,000 resolved inputs and per 1,000 good
  rows; `small_sample` under 20 resolved inputs. Badge (only `billed`): detail mode uses per inputs, list mode per good
  rows (in a search the rows are the product).

## Disagreement and stability

How two values are compared, the majority rule and stability: [agreement.md](agreement.md). In short, for 2.0:
stability is the share of values that stayed the same between repeats (`runs_ok` is still shown, not multiplied in);
timestamps are equal within 15 minutes; with three or more scrapers the majority no longer depends on their order.

## Page mode

With `mode = "page"` every scraper also gets `page`, `delivery` and (with `sla_s`) `coverage_within_sla`. None of them
is in the grade. Setup: [config.md, "Page mode"](config.md#page-mode).

- Each page is read as text (markdown syntax or HTML tags removed) and cut into words, then judged by falseok's page
  check: a verdict (`ok`, `challenge`, `soft_block`, `empty_shell`, `soft_404`, `http_error`, `not_html`,
  `rate_limited`, ...) and the action a crawler should take. `verdicts` counts them.
- With a truth file, each page gets snippet `recall`, `precision` and `f1`: the best window of the page, as long as the
  truth snippet, scored on the words they share. This is the scorer of scrape-evals (MIT), re-implemented in linear
  time and checked page by page against the original: identical. `f1` etc. are means over the pages a
  scraper returned. `excluded_hit_rate` is the same recall against `lie_text` / `must_exclude`: text that should not
  be there (menus, other articles).
- `target_drifted` vs `scraper_miss` (top level `drift`): a page whose truth snippet no scraper found (recall >= 0.5)
  is `target_drifted` when at least two scrapers returned a clean page and all of them agree with each other (5-word
  shingles overlap >= 85%): the site changed, not the scrapers. Otherwise it is a `scraper_miss`. `live_adjusted_f1`
  is the mean F1 without the drifted pages.
- `delivery` splits what was lost to throttling from what was delivered: a page is `throttled_429` when its status is
  429, falseok says `rate_limited`, or its error says 429 / rate limit / too many requests / quota exceeded.
  `delivered_rate`, `good_on_delivered` (clean pages over delivered) and `f1_delivered` judge only what arrived, so
  a scraper that was rate-limited is not mixed up with one that returns bad pages.
- `coverage_within_sla`: clean (`ok`, non-empty, not throttled) pages whose latency is known and at most `sla_s`
  seconds, over all inputs, with a `wilson_95` interval. A page without a latency never counts.
- `tokens_per_page` (p50, p95, total clean words), `clean_token_ratio` (the share of words left after dropping link
  targets, lines repeated on the same page and, once a site has 5 or more pages in the test, 5-word runs found on at
  least half of its pages), `cost_per_1m_clean_tokens_usd`.
- `per_input`: the judgement of each page. It lives in `inputs.jsonl.gz` (key `page`), never in `report.json`, and
  `verify` recomputes it.

## Statistics

- `wilson_95` on `coverage`, `good_rows` and `coverage_within_sla`: the 95% Wilson score interval
  `{low, high, center, n, level}`. 18 of 20 (90%) means "somewhere between 70% and 97%"; 45 of 50, between 79% and
  96%. The interval says how much a gap between two scrapers can be chance.
- `speed.latency_s` = `{p50, p90, p95, p99, n}` in seconds, nearest-rank percentiles. The samples are, in order of
  preference: the run time of each input for scrapers that run once per input (summed over its repeats), else the
  latency each row carries (`seconds`, `latency_s` or `latency_ms`). Absent when there is neither.
- `paired_ab` (top level, two or more scrapers): for every pair, on the same inputs, how many inputs only A resolved,
  only B, both, neither (an input counts as resolved when it was resolved in every repeat), and the exact McNemar
  test on the inputs where they differ. `significant` is p < 0.05; `verdict` says it in words, e.g. "official leads
  by 6.3 pp (p=0.0000, significant at n=2000)" or "this gap is noise at n=25 (...)". `check --significant` and
  `scrapeoff diff` use the same test between two reports of one scraper.
