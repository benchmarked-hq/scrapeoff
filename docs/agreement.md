# Comparing values (report schema 2, scrapeoff 2.0)

Code: `scrapeoff/agree.py` (`compare`, `disagreement`, `stability`, `correctness`). Tests: `tests/test_step3.py`
(`CompareRules`), `tests/test_proof_agree_grade.py`, `tests/test_v2_problems.py`. Written on 9 Dec 2026 from the code,
updated for 2.0 on 10 Dec 2026.

Changed in 2.0: dates are equal within 15 minutes (was 1 second) and compared in UTC; `#/` routes of single-page apps
are kept in URLs; a price of 0 is a value; the majority no longer depends on the order of the scrapers; stability is
no longer multiplied by the share of finished runs; a `document` type was added.

## Two values of one field (`compare`)
Result: `equal`, `differ`, `not_comparable` (one side does not parse as the type), `one_missing`, `both_missing`
(filler counts as missing, see `measures.md`). Only `equal` + `differ` are counted.

| Type | Equal when |
|---|---|
| number | same after parsing (`measures.md`, "Numbers"), or within 1% of the larger, or one is the other shown with fewer decimals (>= 1 decimal), rounded or cut: 4.7 vs 4.75 (an App Store page cuts the rating), 4.8 vs 4.8236. Whole numbers (4 vs 4.9) and opposite signs only get the 1% rule |
| money | as number, and the same currency; a currency on one side only = `not_comparable`; different currencies = `differ`. 0 is a price like any other |
| url | same after `link.norm_url` (scheme, `www.`, `#fragment`, trailing slash, host case and parameter order ignored; tracking parameters dropped; other parameters such as `variant` kept; path case kept). A fragment that is a route (`#/item/1`, `#!/item/1`) is kept, so two pages of a single-page app stay apart |
| date | same day if either side has no time; else at most 15 minutes apart (a scraper that turns "3 hours ago" into a time gives a different time on each repeat). Times with a timezone are turned into UTC first, also for the day |
| document | the same text, or their 5-word shingles overlap (Jaccard) 0.85 or more: a page with a new date line or ad is still the same page |
| bool | true/yes/1 vs false/no/0 |
| list / object | same JSON with sorted keys |
| text (and the rest) | same after NFKC, case folding and collapsing whitespace |

## Disagreement between scrapers
Rows are "the same thing" when they share the bench key (or, in detail mode without a key, the input) in the same
repeat; only good rows count. The key field itself is not compared.
- Two scrapers (`mode: pair`): per field, how many matched rows `differ`, with up to 5 examples.
- Three or more (`mode: majority`): per thing and field, take the values that are not filler (needs >= 3). Around each
  value, its group is every value `equal` to it. If the biggest group holds more than half of the values, every
  scraper in a biggest group is in the majority and the others "deviate". No majority = nobody deviates. Because
  number equality has a tolerance, A can equal B and B equal C while A differs from C; 0.1.x grouped greedily in
  config order, so the result could change when you reordered the scrapers. Now it cannot. Deviating is not "wrong":
  two copies of one source can make a majority.

## Stability (per scraper)
The share of non-`volatile` fields that kept an `equal` value for the same thing between repeats (`values_same`; 1.0
when nothing could be compared). `runs_ok`, the share of runs that ended `ok`, is still reported but no longer
multiplied in: coverage already counts a failed run, and in 0.1.x the same 99 of 100 rows gave 0.995 for a scraper
run per input and 0.50 for one run for all inputs.

## Correctness (optional `truth` file)
Per field, the share of rows `equal` to the truth value for their input or key.
