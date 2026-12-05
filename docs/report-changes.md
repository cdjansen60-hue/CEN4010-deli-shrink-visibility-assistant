# Report Changes for the Real Solution Design Report

This file is the hand-off for edits to the real Assignment 2 Solution Design Report (the one with Figures 1 and 2, kept outside the repo). The `docs/` markdown version is only a reading copy.

**For the Claude App.** Apply only entries whose status is **Approved**. For each one, make the edit in the real report at the stated location, add the stated Appendix B row (columns: change, reason, effect on the design), then tell Caleb so he can mark the entry **Applied**. Do not change any wording. If the location text does not match the real report, stop and ask. Section 4.2 and Appendix B are quoted from the reading copy as of 2026-12-04, which already contains R1 to R7. The figures may also need a label change, which the AI that drafted these cannot see, so check Figures 1 and 2 for each entry and report anything that mentions the changed rule.

**For Claude Code.** Add an entry here for every change the real report needs. Set it to **Proposed** with the exact wording, and change it to **Approved** only after Caleb says yes to that entry. Editing the reading copy needs its own yes each time, and the copy should be updated to match once an entry is approved.

Already applied by Caleb before this file existed: the Section 4.2 "Missing sales" and "Unmatched discard" rows and the two matching Appendix B rows.

## R1. The baseline forecast skips days with no stock

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** Sales on a day with no stock are stored as zero, and a same-weekday average would treat them as low demand. The stock estimate knows when an item had no stock, so those days can be left out, the same way missing days already are.
- **Where:** Section 4.2, new row directly after the "Training window" row.
- **New row:**

  | Rule | Definition |
  |---|---|
  | Baseline forecast | Mean of the last 4 same-weekday sales values. A day with a data gap, or a day on which the item had no estimated stock at opening, is skipped and never counted as zero. |

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Baseline forecast skips days with no estimated stock | Days with no stock are stored as zero sales and would pull the same-weekday average below true demand. | 4.2 and the baseline forecast (C4). Days when stock ran out partway through the day are still included, so the baseline can still understate demand for items that sell out. |

## R2. Which missing days suppress flags

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** Section 4.2 says two or more consecutive missing days suppress new flags but does not say which days count. The prototype counts a run inside the baseline's 4-week window, since those are the days the forecast uses.
- **Where:** Section 4.2, "Missing sales" row, last sentence.
- **Current text:** "Two or more consecutive days suppress new flags for that item."
- **New text:** "Two or more consecutive days within the last 4 weeks suppress new flags for that item."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Flag suppression for missing sales counts runs within the last 4 weeks | The rule did not say which missing days count, and only the days the forecast uses can affect it. | 4.2 (Missing sales), C5. |

## R3. Lots without an expiration date still count as stock

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** The report excludes these lots from flagging but does not say whether their stock counts. Leaving it out would create false unmatched-discard and no-stock exceptions and would wrongly mark days as having no stock for R1.
- **Where:** Section 4.2, "Missing expiration date" row.
- **Current text:** "The lot is excluded from flagging and listed in the exception queue."
- **New text:** "The lot is excluded from flagging and listed in the exception queue. Its stock still counts in the stock estimate, after all lots that have an expiration date."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Lots without an expiration date count in the stock estimate, last in allocation order | Leaving them out would make real sales and discards look unmatched. | 4.2 (Missing expiration date), C5. |

## R4. A lot that expires beyond the forecast horizon is not evaluated

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** The horizon is capped at 14 days, so a lot that expires later cannot be projected to its expiration date. The report does not say what happens to it. The prototype leaves it out of the run, and it enters once its expiration date falls inside the horizon.
- **Where:** Section 4.2, "Forecast horizon" row.
- **Current text:** "Days from today to the latest expiration date among lots with stock, capped at 14 days."
- **New text:** "Days from today to the latest expiration date among lots with stock, capped at 14 days. A lot that expires after the horizon is not evaluated until its expiration date falls inside it."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Lots expiring beyond the 14-day horizon are not evaluated | The forecast cannot project a lot to its expiration date past the cap, and the rule did not say what to do with such a lot. | 4.2 (Forecast horizon), C5. |

## R5. Weather enters only as a manager-confirmed severe weather event

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** The prototype has no weather feed. A forecast covers only the next few days while flags look up to 14 days ahead, and there is no synthetic weather series to test against. Severe weather is large, rare and forecastable a few days ahead, so it fits the event path (manager note, confirmation, event). The report currently lists a weather forecast as an input in five places; this entry brings them in line and adds a limitation.
- **Where and what (six edits):**

  1. **Section 2.6, "Context signals" row of the data table.**
     - Current: `| Context signals | Holidays, weather forecast, local events | Public calendars and weather forecasts, plus manager-entered notes | Public sources; manager notes are new manual input. |`
     - New: `| Context signals | Holidays, severe weather, local events | A public holiday calendar, plus manager-entered notes (severe weather is entered as an event note) | Public source; manager notes are new manual input. |`

  2. **Section 4, FR-3, first sentence of the requirement.**
     - Current: "The system shall ingest holidays, weather forecasts, and manager event notes, and shall turn each manager note into a structured event candidateâ€¦"
     - New: "The system shall ingest holidays and manager event notes (severe weather is entered as an event note), and shall turn each manager note into a structured event candidateâ€¦" (the rest of FR-3 is unchanged)

  3. **Section 7.2, C1 row, "inputs" cell.**
     - Current: "Receiving, sales, discard files; weather and holiday feeds"
     - New: "Receiving, sales, discard files; holiday feed"

  4. **Section 7.3, data entity table, `context_signal` row.**
     - Current: `| context_signal | date, type (holiday or weather), value, source |`
     - New: `| context_signal | date, type (holiday), value, source |`

  5. **Section 2.10, new bullet directly after "One-time events need a human input."**
     - New: "- **No weather forecast feed.** Weather enters only as a manager-confirmed severe weather event. A forecast feed is left out of the prototype because weather forecasts cover only the next few days while flags look up to 14 days ahead, and there is no weather series to test against. A storm is not seen until the manager enters it."

  6. **Appendix B, new row.**

     | Change | Reason | Effect on the design |
     |---|---|---|
     | Weather enters only as a manager-confirmed severe weather event; no weather feed | A weather forecast covers only the next few days while flags look up to 14 days ahead, and the prototype has no weather series to test against. Severe weather is large, rare and forecastable, so it fits the event path. | FR-3, 2.6, 2.10, C1 (7.2), context_signal (7.3). Ordinary weather does not reach the forecast. |

- **Left unchanged on purpose:** goal G6 (2.5), the "What a model is for" paragraph (2.7) and the Executive Summary sentence all name weather among the conditions the forecast reflects. That stays true through severe weather events, so I did not change them. Say so if you would rather they say "severe weather".
- **Figures:** the AI that drafted this cannot see Figures 1 and 2. Check whether either labels a weather feed or weather input, and report it if so.

## R6. The flag's range is approximate

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** The flag's low and high come from running the projection on the 90th and 10th percentile demand of each day. A day's 10th-to-90th interval is an 80% interval for that day, but adding up per-day percentiles does not give an 80% interval for the lot's total unsold quantity. On generated data the daily interval held 75.5% to 81.8% of actual values over seven runs (the prototype's backtest), so the daily claim is about right and the range on a flag is approximate.
- **Where:** Section 7.3, "Processing rules", the "Flag decision" bullet.
- **Current text:** "**Flag decision.** A lot is flagged on the 50th-percentile projection. The low and high values come from the 90th and 10th percentile demand and are shown as a range."
- **New text:** "**Flag decision.** A lot is flagged on the 50th-percentile projection. The low and high values come from the 90th and 10th percentile demand and are shown as a range. Each day's percentile is used on its own, so the range is approximate and is not an exact 80% interval for the lot's total unsold quantity."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | The flag's low and high are described as an approximate range | Per-day 10th and 90th percentiles do not add up to an exact 80% interval for a lot's total. The daily interval held 75.5% to 81.8% of actual values in the backtest. | 7.3 (Flag decision), FR-4, FR-7. |

## R7. The model learns an effect only when enough item-days saw it

- **Status:** Approved 2026-12-04 (reading copy updated; real report not yet changed)
- **Why:** The model pools items to learn holiday and event effects, and it needs at least about 20 item-days in the history for an effect to be learned (the model's minimum leaf size). A first occurrence, or a store with few items, is forecast as an ordinary day. This is a real limit on what the forecast can do, and a reader of the report should see it.
- **Where:** Section 2.10, new bullet directly after the "No weather forecast feed" bullet.
- **New bullet:** "- **The model learns an effect only from enough examples.** It learns a holiday or event effect only if at least about 20 item-days in the history saw it, so a holiday it has never seen, or one seen on very few items, is forecast like an ordinary day. With the prototype's 40 items one earlier occurrence is enough; a store with only a few items would need several."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Limitation added: the model learns an effect only from enough examples | The model pools items to learn effects and needs about 20 item-days per effect. | 2.10, FR-4, C4. |

## R8. A note can be judged "not an event"

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** I2 gives the interpreter no way to say that a note is not an event. In the generated notes 15 of 36 are not events (maintenance, staffing, deliveries) or are uncertain ("Might be a game this weekend, not sure."). If every note had to become a candidate, the manager would be asked to confirm "back door sticky" as some event, and an uncertain note could reach the forecast. With a "not an event" answer such a note creates no candidate and is kept with the interpreter's reason.
- **Where and what (four edits and an Appendix B row):**

  1. **Section 7.3, I2 row** (the interface table).
     - Current: "Response must be JSON with event type (from a fixed list), start and end date, direction (higher or lower), magnitude (small, moderate, large), and a rationale of 200 characters or fewer."
     - New: "Response must be JSON with event type (from a fixed list that includes "not an event"), start and end date, direction (higher or lower), magnitude (small, moderate, large), and a rationale of 200 characters or fewer. For "not an event" only the rationale is needed: no candidate is created, and the note is kept with the rationale."

  2. **Section 4, FR-3, requirement text.**
     - Current: "â€¦and shall turn each manager note into a structured event candidate that the forecast uses only after the manager confirms it."
     - New: "â€¦and shall turn each manager note into a structured event candidate that the forecast uses only after the manager confirms it, or record that the note is not an event when it is not one or is too uncertain to call one."

  3. **Section 4, FR-3, the validation question and the pass criterion.**
     - Current question ending: "â€¦and does an invalid interpreter output produce an exception instead of a candidate?"
     - New question ending: "â€¦does an invalid interpreter output produce an exception instead of a candidate, and does a note that is not an event produce no candidate?"
     - Current criterion ending: "An invalid output becomes an exception and creates no candidate."
     - New criterion ending: "An invalid output becomes an exception and creates no candidate. A note that is not an event creates no candidate."

  4. **Section 8.2, E6.**
     - Current: "On at least 30 labeled synthetic notes, report the schema-valid rate and the event-type accuracy. Initial targets are 95% and 85%. Invalid outputs become exceptions."
     - New: "On at least 30 labeled synthetic notes, report the schema-valid rate and the event-type accuracy. A note that is not an event, or is uncertain, is answered correctly by "not an event". Initial targets are 95% and 85%. Invalid outputs become exceptions."

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | The interpreter can answer "not an event", which creates no candidate | Many manager notes are not events or are uncertain, and I2 had no way to say so. Without it, such notes would be put to the manager as candidates. | I2 (7.3), FR-3, E6. |

## R9. An event is used only from the day it was confirmed

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** A manager usually writes a note a day or two before an event. The forecast, its training data and the backtest must not use a confirmation that did not yet exist, or the backtest would look better than real operation. The prototype applies the rule everywhere: an event counts only for forecasts made on or after the day a manager confirmed it.
- **Where:** Section 7.3, "Processing rules", the "Event features" bullet.
- **Current text:** "**Event features.** A confirmed event adds its type, direction, and magnitude to the forecast features for its dates. The model learns the size of each effect from comparable past events in the history."
- **New text:** "**Event features.** A confirmed event adds its type, direction, and magnitude to the forecast features for its dates, and for the day before it starts. The model learns the size of each effect from comparable past events in the history. An event counts only from the day a manager confirmed it, in a forecast, in training and in the backtest, so none of them uses a confirmation that did not yet exist."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | An event is used only from the day it was confirmed, and also lifts the day before it starts | A forecast or backtest that used a later confirmation would overstate accuracy. Some events (a home game) also raise the day before. | 7.3 (Event features), C3, C4, E4, E5. |

## R10. Two limitations about events and the interpreter

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Both follow from what the prototype measured. `python -m scripts.check_event_benefit` shows that on the default synthetic data confirmed events change nothing when they are known only at a Monday cutoff (forecasting the next two weeks), and cut the forecast error by about 9% when each is known the day before. And E6 can only be measured on notes I generated; with the mock interpreter its scores say nothing about a language model.
- **Where:** Section 2.10, two new bullets directly after the "The model learns an effect only from enough examples" bullet.
- **New bullets:**
  - "- **Events help only after they are confirmed.** A note is usually written a day or two before an event, so a forecast made earlier, or an order already placed, does not include it. In the prototype's tests, confirmed events changed nothing for forecasts made on a Monday for the following two weeks, and reduced the forecast error by about 9% once each was known the day before."
  - "- **Interpreter accuracy is measured only on synthetic notes.** The notes in E6 are ones I generated, and notes written by a real manager will be messier. With no API key the prototype uses a rule-based stand-in that the dashboard labels "Mock interpreter"; its scores show that the pipeline works and say nothing about how well a language model reads notes."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Limitations added: events help only after confirmation; interpreter accuracy is measured on synthetic notes | Measured in the prototype: events known a day ahead help, events known only at a Monday cutoff do not, and the mock interpreter's scores are not evidence about a language model. | 2.10, FR-3, E5, E6. |

## R11. A manager can refresh the forecasts from the dashboard

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** S3 says that once the manager confirms the event, "Friday demand rises, the projection falls to 0 lb, and the flag clears." Without a refresh the manager would wait for the next daily run to see that. The dashboard has a manager-only "Refresh forecasts" button behind a confirmation (a run takes about 6 seconds, up to about 16 when the weekly backtest has to be redone, and the page does not respond meanwhile). A run lock allows one refresh at a time. A refresh runs C4 and C5 exactly as the daily run does and does not order, rotate, discard or mark anything down.
- **Where:** Section 7.3, interface table, the I5 row.
- **Current text:** "Read flags, candidates, exceptions, and reports. Write notes, confirmations, edits, rejections, reviews, dismissals, and action records. No operation writes outside C2."
- **New text:** "Read flags, candidates, exceptions, and reports. Write notes, confirmations, edits, rejections, reviews, dismissals, and action records. A manager may also request a refresh, which re-runs the forecast and the risk engine and writes a new run to C2. No operation writes outside C2."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | The dashboard can request a refresh of the forecasts | A confirmed event should change the flags when the manager confirms it (S3), not a day later. | I5 (7.3), C7, S3. The refresh is audited, limited to managers and to one at a time. |

## R12. The dashboard shows what changed since the last run and how much events move the forecast

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Caleb asked that it be obvious what the numbers were last period, what they are now, and how any events affect the forecast (for example "severe weather -10%"). Each run now stores the model's estimate of each confirmed event's and holiday's effect (it asks the same trained model with and without the event and keeps the median change across items), and each model flag stores what its projection would be without confirmed events. The dashboard compares each flag and each item's expected demand with the previous run (or the run nearest a week earlier), lists the flags that cleared and why where stored data supports a reason, and shows the events and holidays inside each lot's selling days.
- **Where and what (three edits and an Appendix B row):**

  1. **Section 7.3, information structures, new row directly after the "forecast" row.**
     - New: `| forecast_effect | run, kind (event, day before an event, or holiday), reference, dates, effect (percent change in the forecast, empty when the model learned nothing about it), number of items |`

  2. **Section 7.3, information structures, the "flag" row.**
     - Current: `| flag | run, lot, days to expiration, estimated stock, projected unsold (low, point, high), threshold, rank, status (open, reviewed, dismissed, expired), tier 2, references to forecast, events, and allocation assumption |`
     - New: `| flag | run, lot, days to expiration, estimated stock, projected unsold (low, point, high), projected unsold without events, threshold, rank, status (open, reviewed, dismissed, expired), tier 2, references to forecast, events, and allocation assumption |`

  3. **Section 7.4, flow 4, first sentence.**
     - Current: "The manager reads the ranked list and a flag's basis, then reviews or dismisses it with a reason and records any action taken outside the system."
     - New: "The manager reads the ranked list and a flag's basis, including how each flag and its expected demand changed since the previous run and how much each confirmed event and holiday moved the forecast (the model's estimate), then reviews or dismisses it with a reason and records any action taken outside the system."

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | The dashboard shows changes since the previous run and the estimated effect of each event and holiday | A manager needs to see what the numbers were, what they are now, and why an event moved them. | 7.3 (forecast_effect, flag), 7.4 (flow 4), FR-7, C5, C7. The effects are tier 2 model estimates; a baseline run shows none. |

- **Figures:** the AI that drafted this cannot see Figures 1 and 2. Check whether either shows what the dashboard displays and report anything that mentions it.

## R13. A review decision belongs to the lot, and record corrections are not built

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Each daily run writes new flag rows, so a status kept only on a flag row would reset every day. The prototype keeps the decision on the lot: a reviewed or dismissed lot stays that way in later runs. A dismissed lot whose projection later rises is not reopened by itself (that would bring back flags the manager already decided on, the alert-fatigue risk R2); the dashboard shows "Dismissed at 4.0 lb projected unsold; now 6.0 lb" so the manager can reopen it. Separately, flow 4 describes storing a correction to a lot or event record beside the original, and the prototype does not build that (agreed 2026-12-05, no evidence item needs it), so the report needs to say so. The review record also changed shape: the action taken is its own record, since actions can be recorded after the decision.
- **Where and what (four edits and an Appendix B row):**

  1. **Section 7.4, flow 4, last sentence.**
     - Current: "A flag moves from open to reviewed or dismissed, and to expired once its lot passes its expiration date."
     - New: "A flag moves from open to reviewed or dismissed, and to expired once its lot passes its expiration date. A decision applies to the lot, so it carries over to later runs. A dismissed flag stays dismissed even if its projection rises; the dashboard shows the change so the manager can reopen it."

  2. **Section 7.3, information structures, the "review" row.**
     - Current: `| review | flag, reviewer, decision, reason, action taken, time |`
     - New: `| review | lot, flag, reviewer, decision (reviewed, dismissed, or reopened), reason, projected unsold at the time, time |`

  3. **Section 7.3, information structures, new row directly after the "review" row.**
     - New: `| flag_action | lot, flag, kind (order reduced, rotation tightened, stock moved, or other), detail, recorded by, time |`

  4. **Section 2.10, new bullet directly after the "Interpreter accuracy is measured only on synthetic notes" bullet.**
     - New: "- **Records cannot be corrected in the prototype.** Flow 4 describes storing a correction beside the original record; the prototype does not build it. A lot with no expiration date stays in the exception queue until the data is fixed at the source, and the manager can only mark the exception resolved, with a note."

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | A review decision applies to the lot and carries over between runs; the action taken is its own record; record corrections are not built | A status kept on a daily flag row would reset every day; a correction flow has no evidence item and touches heavily tested code. | 7.3 (review, flag_action), 7.4 (flow 4), 2.10, NFR-9, FR-9. |

## R14. The dashboard opens on an overview of every lot

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Caleb asked for a landing page with a table of all items with their expiration and projections, with flags kept on the Flags tab. Until now only flagged lots had a stored projection. A run now stores a row for every lot it looks at (`lot_projection`): the estimated stock, the projected unsold and its range, the flag threshold for that lot, and a status saying why a lot has no projection (it expires after the forecast horizon, it has no expiration date, there is too little sales history, or missing sales days suppressed its flag). The overview shows what is on hand, what is projected to sell (on hand less what is projected to be left), and what is projected to be left at expiry, so a manager does not do the subtraction; flags are still decided on the unsold quantity (FR-5). An unflagged lot's status names its own threshold, because the threshold is the larger of one selling unit and 10% of the lot received and so differs from lot to lot. Column headings now say "projected" or "est." with one line of legend naming tier 2, so FR-8's labeling is kept in plainer words; say so if you would rather the headings read "tier 2".
- **Where and what (three edits and an Appendix B row):**

  1. **Section 7.3, information structures, new row directly after the "forecast_effect" row.**
     - New: `| lot_projection | run, lot, expiration date, estimated stock, projected unsold (low, point, high), flag threshold, status (projected, suppressed, beyond the forecast horizon, no expiration date, or too little history), flagged |`

  2. **Section 7.3, the C7 row of the component table.**
     - Current: `| C7 Review Dashboard | Show flags and their basis; take notes, confirmations, reviews, and actions | Flags, candidates, exceptions, reports | Notes, confirmations, review records | C2 (I5), C8 |`
     - New: `| C7 Review Dashboard | Show every lot with stock and its projection, and flags and their basis; take notes, confirmations, reviews, and actions | Lot projections, flags, candidates, exceptions, reports | Notes, confirmations, review records | C2 (I5), C8 |`

  3. **Section 7.3, interface table, the I5 row, first sentence.**
     - Current: "Read flags, candidates, exceptions, and reports."
     - New: "Read lot projections, flags, candidates, exceptions, and reports."

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | The dashboard opens on an overview of every lot with its projection; a run stores a projection for every lot, not only flagged ones | A manager deciding on orders needs to see all lots with stock, what will sell and what will be left, not only the flagged ones. | 7.3 (lot_projection, C7, I5), FR-5, FR-6, FR-8. Flags are unchanged. |

## R15. The manager can pick the event's day or days on a calendar

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Caleb asked for a calendar on the Notes and events tab that shows the events on each day and lets the manager select a day to enter an event instead of typing the date. The tab now opens on a month grid marking each day that has a confirmed event, an event waiting for a decision, or a holiday. Selecting a day (or a first and last day) shows what is on it and puts the dates into the manager's note, for example "Home game. (event date: 2026-11-20)". Because the dates become part of the note text, the request to the interpreter is unchanged (I2: note text and today's date only) and so is the confirmation gate: the interpreter still only proposes, and the manager still confirms. A picked day outside the interpreter's window (yesterday to 14 days ahead) is refused before anything is saved. The mock interpreter now honors a date written YYYY-MM-DD, and the language model's instructions say to use one exactly.
- **Where:** Section 7.4, flow 2, first sentence.
- **Current text:** "**Events.** The manager types a note in C7, C3 proposes a structured candidate, and the manager confirms, edits, or rejects it."
- **New text:** "**Events.** The manager types a note in C7, and may pick the event's day or days on a calendar, which writes the dates into the note. C3 proposes a structured candidate, and the manager confirms, edits, or rejects it."
- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | The manager can pick the event's day or days on a calendar, which writes the dates into the note | Typing a date into a note is slow and error-prone, and the calendar also shows what is already on each day. | 7.4 (flow 2), C7, FR-3. I2 and the confirmation gate (K2) are unchanged. |

## R16. How the calibration picks a projection, and what counts as a recurring pattern

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Step 7 (decisions D1 and D3 in `docs/step7-calibration-design-draft.md`, accepted 2026-12-05). A lot's projection changes every day, and on its expiration day it is simply what is left, so the report must say which projection it compares with the discards; the prototype uses the one shown 3 days before the lot expired, which a manager could still have acted on. FR-10 surfaces "items discarded in three or more consecutive weeks"; read literally, that flagged 12 to 15 of the 42 demo items in any three-week stretch, because some discard happens in more than half of all item-weeks. The prototype counts a week only when the item discarded at least the larger of one selling unit and 10% of what it received that week, which flags a handful.
- **Where and what (three edits and an Appendix B row):**

  1. **Section 4, FR-10, requirement text.**
     - Current: "…and shall surface items discarded in three or more consecutive weeks."
     - New: "…and shall surface items whose weekly discards reach the larger of one selling unit or 10% of that week's receipts in three or more consecutive weeks."

  2. **Section 4.2, the "Discard validation" row.**
     - Current: "Weekly, per item: projected unsold against discarded quantity. No lot-level confirmation is claimed, because discard scans carry no expiration date."
     - New: "Weekly, per item: the projected unsold quantity of the lots that expired that week, as projected 3 days before each expired, against the quantity discarded that week. No lot-level confirmation is claimed, because discard scans carry no expiration date."

  3. **Section 2.10, new bullet directly after the "Records cannot be corrected in the prototype" bullet.**
     - New: "- **Calibration counts every discard.** A discard scan records no reason, so damaged product is counted with expired leftovers, and the weekly variance includes both."

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Calibration uses the projection shown 3 days before each lot expired; a recurring pattern needs discards of at least one unit and 10% of the week's receipts three weeks running | A projection made on the expiration day proves nothing, and any-discard-at-all flagged about a third of the items every few weeks. | FR-10, 4.2 (Discard validation), 2.10, C6, E8. |

## R17. When results count as stale, and the one daily command

- **Status:** Approved 2026-12-05 (reading copy updated; real report not yet changed)
- **Why:** Step 8 (decisions D1, D2 and D4 in `docs/step8-failure-performance-design-draft.md`, accepted 2026-12-05). NFR-7 names only a failed run, but the error table already shows the stale banner when a file is missing "if no valid data arrived", and a day with no new sales would otherwise show yesterday's results as current. The prototype treats both as stale. A failed weekly calibration runs after the flags are written, so it does not make them stale; the page says only that the weekly report was not updated. The control logic's stages are now one command, `python -m src.pipeline`, which records each stage in the run log; the dashboard's Refresh is logged the same way. A daily run over 500 generated items took about a minute on the development laptop (E11).
- **Where and what (three edits and an Appendix B row):**

  1. **Section 5, NFR-7.**
     - Current: "When a daily run fails, the system shall show the last successful results with a banner stating their age, and shall not present stale results as current."
     - New: "When a daily run fails, or finds no new sales data, the system shall show the last successful results with a banner stating their age, and shall not present stale results as current."

  2. **Section 7.3, control logic, the last two sentences of the "Control logic, daily run" paragraph.**
     - Current: "Each stage records its status. A failed stage stops the stages that depend on it, and the dashboard then shows the last good results with their age."
     - New: "Each stage records its status. A failed stage stops the stages that depend on it, and the dashboard then shows the last good results with their age. A missing or rejected sales file stops the run, since the as-of date cannot move forward; a failed note interpretation does not, since only confirmed events reach the forecast; and a failed weekly calibration leaves the day's flags current and is reported on its own."

  3. **Section 7.3, error table, the "Daily run fails" row.**
     - Current: `| Daily run fails | Last successful results with a banner showing their age. |`
     - New: `| Daily run fails, or no new sales data arrives | Last successful results with a banner showing their age, the stage that failed, and why. |`

- **Appendix B row:**

  | Change | Reason | Effect on the design |
  |---|---|---|
  | Results are stale when a daily run fails or finds no new sales data; a failed calibration does not make the flags stale | A day without new data would otherwise show old results as current, and the weekly report runs after the flags are written. | NFR-7, 7.3 (control logic, error table), C6, C7, E9. |
