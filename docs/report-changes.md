# Report Changes for the Real Solution Design Report

This file is the hand-off for edits to the real Assignment 2 Solution Design Report (the one with Figures 1 and 2, kept outside the repo). The `docs/` markdown version is only a reading copy.

**For the Claude App.** Apply only entries whose status is **Approved**. For each one, make the edit in the real report at the stated location, add the stated Appendix B row (columns: change, reason, where it applies), then tell Caleb so he can mark the entry **Applied**. Do not change any wording. If the location text does not match the real report, stop and ask. Section 4.2 and Appendix B are quoted from the reading copy as of 2026-12-04, which already contains R1 to R4. The figures may also need a label change, which the AI that drafted these cannot see, so check Figures 1 and 2 for each entry and report anything that mentions the changed rule.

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
