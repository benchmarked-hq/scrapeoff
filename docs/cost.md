# How scrapeoff reads the cost of an Apify run

Code: `scrapeoff/runners/apify.py`, `compute_cost`. Every raw figure is kept in `cost.raw`, so the formula can be redone.

## Fields Apify gives on a run (seen 9 Dec 2026 on our own runs)

| Field | Meaning |
|---|---|
| `usageTotalUsd`, `usageUsd` | platform usage of the run (compute, storage, proxy), at the runner's account prices |
| `platformUsageBillingModel` | who pays that usage: `USER` (the runner) or, we expect, `DEVELOPER` for pay-per-event actors run by a buyer |
| `chargedEventCounts` | events the actor reported |
| `accountedChargedEventCounts` | events actually billed; **0 when the owner runs their own actor** |
| `pricingInfo` | the pricing in force for this run: `pricingModel`, `pricingPerEvent.actorChargeEvents.<e>.eventPriceUsd` (or `eventTieredPricingUsd`), `pricePerUnitUsd` |
| `options.maxTotalChargeUsd` | the money cap Apify enforces (we send it as a query parameter when starting) |

## Formula

```
platform = usageTotalUsd           if platformUsageBillingModel in (USER, missing) else 0
actor    = sum(accountedChargedEventCounts[e] * price[e])      PAY_PER_EVENT
         = dataset items * pricePerUnitUsd                     PRICE_PER_DATASET_ITEM
         = 0 (monthly rental not counted, noted)               FLAT_PRICE_PER_MONTH
billed   = platform + actor
```

## The `basis` label (changed in 2.0)

In 0.1.x every Apify run was `billed`. Two cases were not what a buyer pays, and now have their own label:

| `basis` | When | What `usd` is |
|---|---|---|
| `billed` | a buyer's run | the formula above: what the run cost the runner |
| `owner_wholesale` | the owner runs their own pay-per-event actor (`chargedEventCounts` > 0, `accountedChargedEventCounts` all 0) | platform usage only. `buyer_estimate_usd` = the events times their prices, what a buyer would have paid on top |
| `rental_plus_usage` | `FLAT_PRICE_PER_MONTH` actors | the usage of this run only; `monthly_rental_usd` = the rent, not included |

All three count in `money.spent_usd` and are checked by `verify`. Only `billed` is shown on a badge.

## Notes

- Tiered event prices: the runner's tier is not in the run, so the FREE tier (highest) is used and noted.
- The first figures are provisional: all runs are re-read once, at least 60 s after the last one finished
  (`first_read_usd` keeps the first figure).
- Usage-priced actors have no platform cap: scrapeoff polls the run and aborts it when the usage passes the cap.
- Pay-per-result actors also get `maxItems = cap / price per item`.

## Proven in step 5 (9 Dec 2026, launch condition 2)

- A buyer's runs of other people's pay-per-event actors show `DEVELOPER` and `accounted = charged`: 40 runs of a jobs
  actor, and runs of a Google Play actor where each run's billed figure is exactly start + apps x event price.
- `billed` equals the run's final cost on Apify, read >= 1 min after the run: `verify` re-read 80/80 + 54/54 + 2/2 runs
  (own copies billed on usage, others' on events), all equal. `verify` allows 1% (floor 0.000001 $): the 0.001 $ floor
  of the plan let a forged report halve a 0.0004 $ run unseen.
- Not done: matching the sum against the account's monthly invoice line by line (Apify invoices per month, not per run).
