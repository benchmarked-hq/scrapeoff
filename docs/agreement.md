# Comparing values (frozen for report schema 1)

Code: `scrapeoff/agree.py` (`compare`, `disagreement`, `stability`, `correctness`). Tests: `tests/test_step3.py`
(`CompareRules`), `tests/test_proof_agree_grade.py`. Written on 9 Dec 2026 from the code (the plan named this file before
it existed).

## Two values of one field (`compare`)
Result: `equal`, `differ`, `not_comparable` (one side does not parse as the type), `one_missing`, `both_missing`
(filler counts as missing, see `measures.md`). Only `equal` + `differ` are counted.

| Type | Equal when |
|---|---|
| number | same after parsing (`measures.md`, "Numbers"), or within 1% of the larger, or one is the other shown with fewer decimals (>= 1 decimal), rounded or cut: 4.7 vs 4.75 (an App Store page cuts the rating), 4.8 vs 4.8236. Whole numbers (4 vs 4.9) and opposite signs only get the 1% rule |
| money | as number, and the same currency; a currency on one side only = `not_comparable`; different currencies = `differ` |
| url | same after `link.norm_url` (scheme, `www.`, `#fragment`, trailing slash, host case and parameter order ignored; tracking parameters dropped; other parameters such as `variant` kept; path case kept) |
| date | same day if either side has no time; else less than 1 s apart |
| bool | true/yes/1 vs false/no/0 |
| list / object | same JSON with sorted keys |
| text (and the rest) | same after NFKC, case folding and collapsing whitespace |

## Disagreement between scrapers
Rows are "the same thing" when they share the bench key (or, in detail mode without a key, the input) in the same
repeat; only good rows count. The key field itself is not compared.
- Two scrapers (`mode: pair`): per field, how many matched rows `differ`, with up to 5 examples.
- Three or more (`mode: majority`): per thing and field, values that are not filler are grouped by `equal`; if the
  biggest group is more than half, every scraper outside it "deviates". No majority = nobody deviates. Needs >= 3
  non-filler values. Deviating is not "wrong": two copies of one source can make a majority.

## Stability (per scraper)
Runs that ended `ok`, times the share of non-`volatile` fields that kept an `equal` value for the same thing between
repeats.

## Correctness (optional `truth` file)
Per field, the share of rows `equal` to the truth value for their input or key.
