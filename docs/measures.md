# Measures (frozen for report schema 1)

Code: `scrapeoff/measure.py`, `scrapeoff/fields.py`. Every measure is `{value, numerator, denominator, n}`; value is a share 0..1.
Measures are recomputed from `runs.json` + `rows.jsonl.gz` (`scrapeoff measure`), and rows are linked to inputs again with
the current rules.

## Field check (`fields.check`)
- `missing` (no value at the scraper's path), `filler` (`FILLER`: "", N/A, null, -, Unknown, TBD, Loading..., Untitled,
  [object Object]...; `PLACEHOLDER_RE`: {{title}}, ${title}, {title}, %TITLE%, lorem ipsum; the field's own name as its
  value, "Title" in `title`; for money also 0),
  `type` (does not parse as its type or is outside min/max), else `ok`.
- Numbers: "1,299.00", "1.299,00", "1 299", "USD 81,500 - 101,900" (first number). One comma with 3 digits after = thousands
  ("1,299" = 1299); one dot = decimal ("1.299" = 1.299).
- Dates: ISO, epoch seconds or milliseconds, and the formats in `_DATE_FORMATS`.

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
- `markup:<field>`: a text field holds a whole JSON object/array or an HTML document (`{"response":"block"}`).
- `hollow:<filled>/<usual>`: the row lacks more than half of the fields this scraper fills on >= 50% of its rows (from
  20 rows and 3 such fields on, per scraper). What a block, login or error page looks like once parsed, in any language.
  50%, not 90%: with 90% the rule went quiet as soon as > 10% of the rows were blocked (found in the proof).
- detail mode only: `input_copied` (a non-key text field equals the input), `repeated_title` (the same title answers >= 3
  different inputs in one run).
- both modes: `constant_value` (one value on > 30% of a run's rows, from 10 rows, text fields) only on values >= 40
  characters. Short values repeat for real: in a search ("Registered Nurse", "New York"; decided 9 Dec 2026 for list
  mode) and in detail pages too ("1,000,000,000+" installs on the 20 biggest apps of the Google Play probe, 9 Dec 2026:
  20 real rows were marked fake before this). A block page is caught by `block_text` and `repeated_title` instead.
- falseok's whole-dataset check (`check_rows`) runs per run on the mapped fields and is reported, not counted.

Proof (launch condition 3, 9 Dec 2026): `.tmp/fals/REZULTAT.md`. Big set 224/225 caught, 1 false alarm in 4,145 real
rows; two batches of real block pages never seen while writing the rules: 63/63 and 60/62 (phrases alone: 82-86%).

## Per scraper
- `coverage` = sum over repeats of inputs with >= 1 good row / (inputs x repeats). Failed runs count as 0.
- `good_rows` = good rows / (returned rows - error rows). An error row has a non-empty `error`, `errorMessage`,
  `error_message`, `#error` or `errors` and is not good: the scraper said plainly the input failed. It still loses
  coverage, like a scraper that says nothing; it just does not also count as a bad row.
- `fields.<f>`: detail mode = resolved inputs whose chosen good row (first one) passes `f` / resolved (repeat, input)
  pairs; list mode = good rows passing `f` / good rows. In both, coverage alone punishes dropped inputs: the grade
  multiplies by coverage, so dividing fields by all inputs too punished a missed input twice (84% coverage with perfect
  rows gave C). Changed 9 Dec 2026 after the grade-ladder proof, before any release.
- `fields_filled` = sum of numerators / sum of denominators over all declared fields. `required_min` = the lowest required field.
- `speed`: total run time, resolved inputs per minute.
- `cost`: `billed` (Apify, see cost.md) or `declared` (command, `declared_per_1k` x resolved inputs); per 1,000 resolved
  inputs and per 1,000 good rows; `small_sample` under 20 resolved inputs. Badge: detail mode uses per inputs, list mode
  per good rows (in a search the rows are the product).
