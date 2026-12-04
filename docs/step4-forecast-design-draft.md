# Step 4 Design Draft: ML Forecast and Backtest (C4, part of C6)

Draft for Caleb's review, written 2026-12-04 from the design report (Sections 4.2, 7.1 to 7.3, 8.1, 8.2, FR-4, NFR-6, NFR-8) and the generator's holiday and event parameters. Decisions D1 to D7 in Section 3 were accepted as recommended on 2026-12-04, and the step 4 code is built and tested (see `CLAUDE.md` for the results). One design change was made while testing the first model code; see the note after the features table.

## 1. What step 4 delivers

Done when **E4** passes (report 8.1): the backtest reports the model's mean absolute error beside the baseline's, and the baseline is used if the model is worse (FR-4, NFR-8).

Also in scope, because they are FR-4's evidence and the report's interface (I3):
- A holiday uplift in the history shows up in the model's forecast for a later holiday, with an 80% interval.
- With the model disabled or failing, flags come from the baseline and say so.
- Every run records the model version, training window and inputs (NFR-6).
- The risk engine uses the 10th and 90th percentile forecasts to give each flag its low and high (step 3 left them empty).

Not in scope: confirmed events as features and the event interpreter (step 5), weather (there is no weather feed in the generator; severe weather arrives as an event note in step 5), and the dashboard (step 6).

## 2. Proposed design

**Features.** One global model for all items. Each item has an ordinary expectation for every weekday: its level (the mean of its valid sales over the last 8 weeks of the training window) times its weekday ratio (its mean on that weekday divided by its level, from days with no holiday; this is how an item's weekend skew is captured). The model predicts the multiplier on that expectation.

| Feature | Meaning |
|---|---|
| weekday | Monday to Sunday |
| holiday context | One category per date: `none`, `<holiday name>`, `before:<name>` or `after:<name>`, from the `holidays` package (see D1) |

Target = quantity sold divided by the item's ordinary expectation for that weekday. Training rows are every valid item-day: a day with no sales row (a gap) or no estimated stock is left out, the same rule as the baseline.

**Design change made during testing.** The first version predicted demand as a ratio to the item's level and gave the model the item's weekday ratio as a feature. A holiday's effect then had to be learned separately for every kind of weekday pattern (a flat item and a weekend-heavy item react differently to the same 70% post-holiday dip), and with this much data the model could not do that: the day-after dip came out near 0.9 instead of 0.7. Predicting the multiplier on the item's own ordinary demand fixes that, because a holiday lift is about the same for every item and can be pooled. Step 5's events fit the same way.

**A limit that follows.** The model learns a holiday or an effect only when enough item-days saw it: the default minimum leaf is 20 rows, so a holiday seen on fewer than 20 item-days in the history is not learned. With the 40-item generated data each holiday has about 40 rows, so it works; a store with five items would not learn holidays from one occurrence.

**Training.** `HistGradientBoostingRegressor` with quantile loss, three fits (0.1, 0.5, 0.9), fixed random seed, no early stopping. The three predictions are sorted per row so the 10th never exceeds the 50th or the 90th. Training needs at least 8 weeks of history across the data, and an item still needs 4 weeks to get a forecast, as in 4.2.

**Retrained weekly.** The model for an as-of date is trained on all data before the most recent Monday on or before that date. It is a pure function of that cutoff date, the data and the settings, so there is no model file to store, and re-running a day gives the same forecast. The run records the cutoff (the training window), the model version (`hgb-q10-50-90` plus the cutoff date) and the inputs (row count, item count, feature list).

**Backtest (E4).** Rolling origin, weekly. For each of the last 8 weekly cutoffs, train on everything before the cutoff, forecast the next 14 days for every item, and compare model and baseline on exactly the same item-days against actual sales. Item-days with a gap or no stock are not scored. It reports, side by side:
- mean absolute error of each (the measure NFR-8 names),
- the same error divided by each item's level, so large-volume items do not dominate (reported, not used to decide, see D3),
- the share of actual values inside the model's 10th-to-90th interval (the 80% interval should land near 80%),
- how many item-days were scored.

**Which forecast a run uses.** The latest backtest decides for the whole run: model if its MAE is no higher than the baseline's, otherwise baseline (NFR-8). The backtest runs weekly, or when none exists. If no backtest can run (too little history) or the model fails, the run uses the baseline and every flag is labeled "baseline forecast" with the reason.

**Intervals on flags.** A lot is flagged on the 50th percentile projection, as the report says. The projection is run again on the 90th percentile demand for the low value and on the 10th for the high. Baseline flags keep empty low and high.

**Schema (the database is rebuilt, not migrated).**

| Change | Detail |
|---|---|
| `context_signal` | date, type (`holiday`), value (the holiday name), source |
| `forecast` | adds the 10th, 50th and 90th percentile columns and `model_version` (the baseline column stays) |
| `run` | adds `model_version`, `training_window`, `inputs` and `forecast_reason` |
| `backtest` | as-of date, cutoffs scored, MAE and scaled MAE of each, interval coverage, item-days scored, the source chosen |

**Layout.** `src/context.py` (holiday signals), `src/forecast.py` (features, training, prediction), `src/backtest.py` (the backtest, the choice, and `python -m src.backtest --db data/deli.db`). `src/risk.py` takes a forecast source instead of the baseline directly.

**New settings in `data/pipeline_config.yaml`:** `min_training_weeks` 8, `level_weeks` 8, `model_max_iterations` 100 (a speed limit) and `random_seed` 42 are in. `backtest_weeks` 8 is added with the backtest. The 14-day backtest horizon is the existing `horizon_cap_days`, so there is no separate setting.

## 3. Decisions for you

**D1. Where do holiday signals come from, and how does the model learn them?** FR-3 and step 5 are about ingesting context signals, but FR-4's evidence needs holidays now. The generator took its holidays from the `holidays` package, and using the same public calendar in the pipeline is legitimate (it is a calendar, not the answer key).
- **Recommendation:** step 4 writes holiday rows to `context_signal` from the package (name per date). Step 5 adds notes and events to the same table. One limit follows from a category per holiday: the model can only learn what it has seen. A holiday it has never seen (the first Thanksgiving in the data) is forecast as an ordinary day, which is no worse than the baseline. Holidays with no effect in the generator (Columbus Day, Veterans Day and so on) are learned as no effect once they have been seen.

**D2. Store the trained model, or recompute it?** I recommend recompute: the model is a function of the weekly cutoff, the data and the settings, with no pickle files and nothing to go stale. The cost is training time on every run; I have not measured it yet, and I will report it before E11.

**D3. Which error decides model versus baseline?** NFR-8 says mean absolute error. Overall MAE mixes pounds and counts and is dominated by high-volume items, so I would report the per-item scaled MAE beside it.
- **Recommendation:** decide on overall MAE exactly as the report says, report the scaled MAE as information, and use the baseline when the model's MAE is higher (a tie goes to the model). The choice is made once for the whole run, not per item.

**D4. Backtest shape.** Eight weekly cutoffs, 14-day forecasts from each, overlapping windows counted for both forecasters on the same days. The 14 days match the horizon cap. The alternative is scoring only the 7 days after each cutoff, which matches the weekly retrain better but ignores how stale the model is late in a horizon. I recommend the 14-day version.

**D5. Interval on flags.** Low from the 90th percentile demand, high from the 10th, point from the 50th, as the report says. The per-day percentiles are not the percentiles of the total over several days, so the interval is only approximately 80%. The backtest's coverage number is for single days. I recommend using it as the report describes and noting this in the limits.

**D6. How the FR-4 test is built.** The default 26-week data contains no Thanksgiving or Christmas. The holiday test needs a holiday that appeared in the history and then recurs, so I would generate 79 weeks from the default start (as-of 2027-11-22, three days before Thanksgiving 2027) and check the forecast for 2027-11-25 against the injected +50% lift. That is a larger dataset than the other tests use, so it will be the slowest test.

**D7. When does the backtest run?** The report says weekly, after the daily run. I recommend the daily run uses the most recent backtest decision and runs a new backtest itself only when none exists or the last one is more than 7 days old. The step 8 daily pipeline command would later own this schedule.

## 4. Test plan

- **Holidays (FR-4 evidence):** on the 79-week data, the 50th percentile forecast for Thanksgiving 2027 is above the baseline's by roughly the injected lift within an agreed tolerance (I will measure first and write the tolerance down), an interval is present, and the day after (the dip) is forecast lower. Unseen holidays fall back to ordinary-day behavior.
- **Features and training:** the forecast for ordinary days is close to the true weekday demand for flat, standard and weekend-skewed items; the three quantiles are ordered; the same data and cutoff give the same forecast; gaps and no-stock days are not in the training rows.
- **No look-ahead:** moving the cutoff earlier never uses sales dated on or after it (a test that changes later sales and checks the forecast does not move).
- **E4:** the backtest reports model and baseline MAE side by side on the same item-days, the interval coverage and the count. With a deliberately broken model (a constant forecast of zero) it chooses the baseline; with a deliberately broken baseline it chooses the model.
- **Fallback:** a model that raises an error leads to baseline flags labeled with the reason and an exception in the queue; the run still finishes.
- **Run record (NFR-6):** a model run stores the model version, training window and inputs.
- **Flags:** a model flag has low at or below point at or below high, and a baseline flag keeps empty low and high.
- **Mutation check, as in steps 2 and 3:** break the cutoff handling, the quantile ordering, the choice rule and the scoring on purpose, and confirm a test fails each time.
