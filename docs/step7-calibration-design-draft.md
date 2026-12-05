# Step 7 Design Draft: Weekly Calibration and Pattern Detection (C6)

Draft for Caleb's review, written 2026-12-05 from the design report (FR-10, S5, E8, C6, K6, NFR-3, the "Discard validation" rule in 4.2, flow 5 in 7.4 and the control logic in 7.3), CLAUDE.md, and the code and demo data as of commit `8e94905`. Nothing is built yet. Caleb accepted D1 to D7 as recommended on 2026-12-05; D5 depended on the measured back-fill time, which is in Section 2.

## 1. What step 7 delivers

Done when **E8** passes (report 8.1): "The calibration report shows projected against discarded quantity and a three-week pattern, and makes no lot-level claim, since the scan carries no expiration date." The requirement behind it is FR-10: weekly, per item, the projected unsold quantity against the quantity discarded, with items discarded in three or more consecutive weeks surfaced. S5 is the worked case: S1's flag projected 4 lb unsold, the discard log shows 5 lb, and the report shows a 1 lb variance at item level.

Also in scope: the Reports tab on the dashboard (a placeholder until now), and NFR-3's requirement that each recurring-pattern flag keeps its links to the discard-log entries behind it.

Not in scope: the backtest, which C6 also owns but which step 4 already built and stores; run monitoring and the stale-run banner (step 8, E9); and any action. Like everything else, the report recommends nothing and orders nothing (NFR-5).

## 2. Proposed design

**What is compared.** For each completed week (Monday to Sunday) and each item:
- **Projected:** the sum, over the item's lots that expired that week, of the projected unsold quantity the system showed for each lot `lead_days` before it expired (D1). It is tier 2.
- **Discarded:** the sum of the item's discard scans dated that week. It is tier 1, what was scanned.
- **Variance:** discarded minus projected. Positive means more went in the bin than the system expected.

A lot's leftover is scanned on its expiration day (the generator does this too), so the two sides fall in the same week. The scan carries no lot or expiration date, so this comparison is only ever made at item level, and the report says so on the page (the "no lot-level claim" in E8). The discard total includes every reason for a discard (expiry, damage), because the scan does not record why; the page says that too.

**Where the projections come from (D2).** Only from runs the system actually made and stored (`lot_projection`, from step 6), so the report compares the discard log with what the manager was really shown, not with a forecast recomputed afterwards. A lot with no stored projection at the lead time (it was beyond the horizon, had no expiration date, or the item had too little history) is listed with "not projected" rather than counted as zero.

**The recurring pattern (D3).** An item-week is "over" when the quantity discarded is at least the larger of one selling unit and `pattern_fraction` (10%) of what the item received that week, the same shape as the flag threshold. An item that is over in `pattern_weeks` (3) or more consecutive completed weeks is a recurring pattern, and the pattern keeps the scan IDs of every discard in its weeks (NFR-3). The literal reading of FR-10 (any discard at all, three weeks running) flags 12 to 15 of the 42 items in any three-week stretch of the demo data, because some discard happens in 56% of item-weeks. With the threshold it flags 1 to 6. Both counts are from `data/demo.db`, measured for this draft.

**When it runs and what is stored (D4).** At the end of every run, the completed weeks that are not yet calibrated are calibrated and stored. A week is complete once the run's as-of date is past its Sunday. Already-stored weeks are never recomputed, so the record of what the report said stays as it was. New tables:

| Table | Key fields |
|---|---|
| calibration | week_start, item_id, projected_qty (NULL if nothing was projected), discarded_qty, variance, lots_expired, lots_projected, lead_days, created_at |
| calibration_lot | week_start, item_id, line_id, expiration_date, projected_unsold (NULL if not projected), from_run_id |
| recurring_pattern | item_id, first_week, last_week, weeks, total_discarded, created_at |
| pattern_discard | pattern_id, scan_id (the NFR-3 link to the discard log) |

**History for the demo and the tests (D5).** The report needs runs from earlier days, and the generated data has none: the demo runs the engine only for the last two days. The demo setup would therefore make a daily run for each of the last `demo_history_weeks` (4) weeks before the as-of date. That is about 28 runs. A run takes about 3.5 seconds, or about 13 when the weekly backtest is redone (measured in step 6), so this would add roughly two to three minutes to the demo. Measured on 2026-12-05 (default demo data, 40 items, 26 weeks, the runs made in date order from 2026-10-18 to the as-of date 2026-11-16, 30 runs in all): 107 seconds for the runs, 108 for the whole build, against about 22 for today's demo. Most runs took 1.3 to 3.5 seconds; the four that had to redo the weekly backtest took 10.5 to 12.2. Every run used the model. A backtest from a later date is never reused for an earlier run (`ensure_backtest` already refuses it), so the back-filled runs see no future data. With a 3-day lead time, four weeks of back-fill gives three fully covered weeks and a partly covered first week (its earliest lots expire before the first back-filled run could project them three days ahead), which is just enough for a three-week pattern.

**The Reports tab.**
- A table per week, newest first: item, lots that expired, projected unsold, discarded, variance, and how many of those lots had a projection. Projected and variance are marked as estimates; discarded is marked as recorded.
- A one-line summary per week: total projected against total discarded.
- The recurring-pattern list above it: item, weeks, total discarded, and an expander per pattern listing its discard scans (scan ID, date, quantity). No employee ID, which is never stored.
- A plain note: "Discards are matched to projections by item and week only. The scan records no lot or expiration date, and no reason."

**Configuration** (`data/pipeline_config.yaml`): `calibration_lead_days` 3, `pattern_weeks` 3, `pattern_fraction` 0.10.

## 3. Decisions for you

**D1. Which projection is "the projected unsold" for a lot?** The projection changes every day; on the expiration day it is simply what is left, so comparing that to the discard proves nothing.
- **Recommendation:** the projection made `calibration_lead_days` (3) days before the lot expired, the one that a manager could still have acted on. If no run happened that day, the latest earlier run that projected the lot. Alternatives: the first projection made for the lot (varies from 1 to 14 days ahead, so weeks are not comparable), or the projection from the week's Monday run.

**D2. Use only stored runs, not a recomputed forecast?**
- **Recommendation:** stored runs only, as above. The alternative, recomputing past projections when the report is built, would fill gaps but would compare the discards with numbers the manager never saw, and would duplicate the risk engine.

**D3. What counts as a recurring pattern?** FR-10's wording is "items discarded in three or more consecutive weeks."
- **Recommendation:** an item over its weekly threshold (at least one unit and 10% of the week's receipts) three weeks running, which flags a handful of items rather than a third of them. This narrows FR-10, so it needs a report-change entry. The alternative is the literal rule, which matches the report as written but would flag 12 to 15 of 42 items, the alert fatigue that R2 names.

**D4. Calibrate at the end of every run, and store weeks once?**
- **Recommendation:** yes, as above. It is cheap (arithmetic on stored rows) and gives a stable record. The alternative is to compute the report on the page each time, which stores nothing but cannot keep the NFR-3 links "for the current quarterly cycle" as a record.

**D5. Back-fill daily runs in the demo?**
- **Recommendation:** yes, four weeks of daily runs, if the measured time is acceptable to you. Without it the demo's Reports tab is empty. A cheaper option is weekly runs only on the lead-time days, which needs fewer runs but makes the demo's history less like daily operation.

**D6. How is E8 shown to pass?** The generator injects no recurring over-ordering, so there is no known right answer for a pattern in generated data.
- **Recommendation:** at engine level, a hand-built store with exact numbers: S5 (4 lb projected, 5 lb discarded, a 1 lb variance), an item over its threshold three weeks running that becomes a pattern with its scan IDs, one that is over two weeks then not (no pattern), and a lot that was never projected. On generated data, a check that every item-week's discarded total equals the discard log and that the report never names a lot as the source of a discard. Optionally, add one deliberately over-ordered item to the generator so a pattern appears in the demo; that changes the generator and its waste figures, so I would only do it if you want it.

**D7. Damage and other discards.** The scan has no reason field, so damage discards (about 1% of item-days in the generator) land in the same totals as expired leftovers and push variance up.
- **Recommendation:** count them, and say on the page that discards of every kind are included. Separating them would need a reason on the scan, which the deli's log does not have.

## 4. Test plan

- **Calibration arithmetic (E8, S5):** the S5 numbers exactly; projected sums only lots that expired in that week; discards are bucketed by scan date into Monday-to-Sunday weeks; variance sign; a lot projected at the lead time is used, a later projection is ignored, and the latest earlier run is used when none ran on the lead day; a lot with no projection is "not projected", not zero; the current, incomplete week is never calibrated.
- **Storing once:** a week is stored at the first run after it completes, a second run does not duplicate or change it, and a run with an earlier as-of date does not calibrate later weeks.
- **Patterns:** three over weeks make a pattern, two do not, a gap breaks the run; four weeks extend one pattern rather than adding a second; the threshold uses the week's receipts and one selling unit; the pattern's scan IDs are exactly its weeks' discards (NFR-3).
- **No lot-level claim:** no calibration row or page text ties a discard to a lot.
- **Privacy:** no employee ID in the report tables or the page (as in step 6's check).
- **Page:** the Reports tab shows the weekly table with the right tier labels, the pattern list with its scans, and the item-level note; staff see the same report.
- **Demo:** the back-filled demo produces at least three calibrated weeks.
- **Mutation check, as before.**

## 5. New files and changes

New: `src/calibration.py` and `tests/test_calibration.py`. Changed: `src/db.py` (four tables), `src/risk.py` (calibrate at the end of a run), `src/views.py` and `app.py` (the Reports tab), `src/pipeline_config.py` and `data/pipeline_config.yaml` (three settings), `scripts/demo_setup.py` (history runs), and the README, CLAUDE.md and AI log. A report-change entry follows for D3 if you accept it, and for D1 and D5 if the report should name the lead time and the history.
