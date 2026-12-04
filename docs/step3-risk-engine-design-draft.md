# Step 3 Design Draft: Baseline Forecast and Lot Risk Engine (C5)

Draft for Caleb's review, written 2026-12-04 from the design report (Sections 4.2, 7.3, 8.1, 8.2, scenarios S1 and S2) and the generator's code. Decisions D1 to D5 in Section 3 were settled on 2026-12-04 (D1 changed the generator, see below). The code is drafted and tested.

## 1. What step 3 delivers

Done when **E3** passes (report 8.1): flags and ranking for S1 and S2 match hand calculations (FR-5, FR-6).

Also in scope: the stock estimate per lot (4.2), the trailing same-weekday baseline forecast (the comparison baseline of NFR-8), the "discard with no stock to allocate" exception that step 2 deferred (D3 of the step 2 draft), the missing-expiration, short-history and data-gap handling for flags, and tier 2 labels on everything written.

Not in scope: the ML forecast and backtest (step 4), events and the interpreter, so S3 is not tested here (step 5), and the dashboard (step 6).

## 2. Proposed design

**Daily run, as of date `T`** (the day after the last sales day). Stock replay, then baseline forecast, then risk engine, each reading and writing C2 only. It never opens `truth/`.

**Stock estimate.** Replay every item's history in date order. Each morning, that day's receipts are added. Sales go to the lots that are still sellable, oldest expiration first. Discards go to the oldest lot with stock, expired or not, because expired leftovers are discarded on or after their expiration date. A discard with nothing to allocate to is not counted and raises an exception `unmatched_discard`, which closes the gap left by step 2.

**Baseline forecast.** Demand for item `i` on a future day = mean of the last 4 same-weekday sales values, skipping missing days (a gap is never a zero, so the mean uses earlier same weekdays instead). Under 4 weeks of history: no forecast and no flag, with an `insufficient_history` exception for the dashboard. The baseline is a point forecast, so the flag's low and high are empty and the flag says "baseline forecast, no interval".

**Projected unsold.** Horizon `H` = days from `T` to the latest expiration among lots with stock, capped at 14. Simulate day 0 (`T`) to `H-1`: each day's forecast demand is taken from the sellable lots in expiration order. A lot's projected unsold is what it still holds when its expiration day arrives. Check against S2: lot A (6 lb, expires in 2 days) gets 2 lb of demand on each of 2 days and keeps 2 lb. Lot B (8 lb, expires in 6 days) then gets 4 days of 2 lb and keeps 0.

**Flag and rank.** Flag a lot when projected unsold is at least max(1 selling unit, 10% of received quantity). Rank by days to expiration, soonest first, and break ties by larger projected unsold. A lot with no expiration date is never flagged. An item with two or more consecutive missing sales days in its baseline window gets no new flags.

**New tables.**

| Table | Key fields |
|---|---|
| run | id, as_of, started_at, forecast_source |
| forecast | run_id, item_id, date, baseline_qty (the 10th, 50th and 90th percentile columns stay empty until step 4) |
| flag | run_id, line_id, days_to_expiration, estimated_stock, projected_unsold (low, point, high), threshold, rank, status (open), tier (2), forecast_source, data_labels, allocation_assumption |

`flag` stores the allocation assumption as text and the forecast rows it used, so FR-7 and E13 only need the dashboard in step 6.

**Layout.** `src/stock.py` (replay and allocation), `src/baseline.py`, `src/risk.py` (projection, flags, ranking), `src/pipeline_config.py`, and a command `python -m src.risk --db data/deli.db` (the risk engine's own entry point, until a daily pipeline command exists).

**Configurable values** (starting values, to tune against the backtest): baseline window 4 weeks, minimum history 4 weeks, horizon cap 14 days, flag minimum 1 unit, flag fraction 0.10, gap suppression 2 days.

## 3. Decisions for you

**D1. The report and the generator disagreed on the expiration day. Decided: a lot is never sold on its expiration date.**

- The report's S1 and S2 numbers need the last sellable day to be the day *before* expiration. The generator used to sell on the expiration day and discard the leftover that evening.
- You ruled that product is discarded before the expiration date, so the generator was the part that was wrong. It now discards the leftover at the start of the expiration day, before sales, and the short-life share and delivery size were retuned (0.15 and 0.95 to 1.30; see `docs/AI_ASSISTANCE.md`, 2026-12-04).
- Replay and projection both treat a lot as sellable only on days before its expiration date. There is nothing to add to the report's revision log for this one, because the report was right.

**D2. Stockout days drag the baseline down. Decided: exclude days with no stock.** Sales on a day with no stock are zero rows, and the baseline would average them in. The anchors are the worst case: their last 3 to 6 history days are zero, so most weekdays have a zero as their most recent value, and S1's baseline would come out below 1.6 lb/day. The replay knows when an item had no stock at the start of a day, so those days are skipped the same way gap days are. This does not catch days when stock ran out partway through, so those still pull the baseline down. It is a new rule, so it needs one sentence in 4.2 and an Appendix B row. I will show you the exact wording before editing the report copy.

**D3. Lots with no expiration date. Decided: they count in the replay, last in order, and are never flagged.** A flag needs an expiration date, so these lots only appear as `missing_expiration` exceptions. Counting their stock avoids false `sales_exceed_stock` and `unmatched_discard` exceptions and keeps D2's no-stock days correct.

**D4. Which missing days suppress flags? Decided: a run of two or more inside the baseline's 4-week window.** One missing day is skipped by the baseline and the flag carries the label "one missing sales day".

**D5. Where do pipeline thresholds live? Decided: `data/pipeline_config.yaml`, one config file per component (generator, pipeline).** The working rule in CLAUDE.md gets reworded to match.

**Smaller defaults I will use unless you object (not yet confirmed):**

- A lot expiring after the horizon cap is not evaluated and is noted as "beyond horizon".
- A sale larger than the stock the replay holds is capped at the stock and raises a `sales_exceed_stock` exception.
- The threshold's "1 selling unit" means 1.0 in the item's unit (1 lb for S1 and S2).

**Choices made while drafting the stock replay (`src/stock.py`), accepted by Caleb on 2026-12-04:**

- A discard larger than the stock on hand takes what exists, and the shortfall raises `unmatched_discard`. The report only covers a discard with no stock at all.
- What is left of an expired lot stays on the books until a discard scan removes it. It is not sellable, but a later discard goes to it first because it is the oldest. There is no time limit on that.
- Within one day the order is: receipts, sales, then discards. Sales never touch an expired lot.
- The exception queue keeps one row per type and record, so a daily re-run does not repeat itself. A resolved exception also blocks a repeat.

**Known limit found while testing the replay.** A lost sales row (a missing day or a rejected row) or a lost delivery leaves the estimate wrong for that item from then on. A lost sale leaves phantom stock that can hide a later no-stock discard. On the generated data, the replay matched the generator's per-lot truth on every item with no injected defect, and caught every injected no-stock discard on items with no other defect. Of 36 injected no-stock discards across nine runs, 31 were caught; the other 5 were on items that also had lost sales or deliveries.

## 4. Test plan

- **E3, engine level.** S1 and S2 with the forecast supplied by the test at exactly 1.6 and 2.0 lb/day. Expect S1 to flag with 4.0 lb, S2's lot A to flag with 2.0 lb, lot B to stay unflagged, and A to rank first. Each expected value is written out as a hand calculation in the test.
- **E3, end to end.** Generate the default data, ingest, run. S1 and A flag, and A ranks above B. The baseline-driven numbers are printed next to the hand values and not asserted tightly, because the data carries weekday effects and noise.
- **Rules.** Threshold edges (exactly 10%, exactly 1 unit, just under). Ranking ties. A lot with no expiration is never flagged. Two missing days suppress an item's flags and one does not. Under 4 weeks gives no forecast. A lot beyond the horizon is not evaluated.
- **Stock replay.** Two-lot FIFO allocation. Discards go to the oldest lot with stock. The count of `unmatched_discard` exceptions is compared with `truth/defects.csv` (tests may read it, the pipeline may not).
- **D2.** Zero-stock days leave the baseline unchanged, and the share of true stockout days that are caught is measured against `truth/stockouts_truth.csv`.
- **Mutation check, as in step 2:** break the allocation order, the threshold and the gap rule on purpose, and confirm a test fails each time.
- **Separation:** run on a copy of the feeds with `truth/` removed.
