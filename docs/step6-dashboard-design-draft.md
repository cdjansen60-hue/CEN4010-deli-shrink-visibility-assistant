# Step 6 Design Draft: Review Dashboard and Access Control (C7, C8)

Draft for Caleb's review, written 2026-12-05 from the design report (FR-3, FR-6 to FR-9, FR-11, NFR-2 to NFR-5, NFR-7, NFR-9, I5, K3 to K5, flow 4, E7, E10, E12 to E14, 7.3 and 7.4), CLAUDE.md, and the code as of commit `e7dd510`. Nothing is built yet. Caleb accepted D1 to D4, D6, D7 and D9 on 2026-12-05, changed D5 (a confirmation before a refresh) and D8 (he checks the layout in a browser himself), and asked for forecast changes and event effects on the page, which is the new Section 2 part "Forecast changes and event effects" and decision D10.

## 1. What step 6 delivers

Done when **E7, E10, E12, E13 and E14** pass (report 8.1; the report says step 6 depends on step 3, but CLAUDE.md also puts the notes screens here, so step 5's gate gets its screen too):

- **E7.** Review, dismissal and action are logged, and no connection to ordering, pricing or POS exists (FR-9, NFR-5, NFR-9, S6).
- **E10.** Unauthenticated and unassigned users are denied, and employee identifiers appear in no output (NFR-4).
- **E12.** 25 flags fit one screen, each with a reason of two sentences or fewer (NFR-2).
- **E13.** A sample of flags resolves to its lot, forecast, events and allocation assumption (FR-7, NFR-3).
- **E14.** Every forecast, estimate and flag shown is labeled tier 2 (FR-8, NFR-6).

Also in scope: the forecast changes since the last run and the effect of events and holidays on the forecast (the new part of Section 2); a notes screen (type a note, see the interpreter's candidate, confirm, edit or reject it, with the "Mock interpreter" label when it applies), an exceptions screen, and the action log screen.

Not in scope: the stale-run banner and failure handling (step 8, E9), the weekly calibration and pattern screens (step 7, E8; the app leaves a tab for them), and the 500-item performance run (E11).

## 2. Proposed design

**Three layers, as CLAUDE.md requires.** Streamlit enforces nothing, so every rule lives below it and the page only calls it.

| Layer | File | Job |
|---|---|---|
| Access and audit (C8) | `src/access.py` | Users, password check, roles, store and department assignment, the append-only audit log. Every function in the layer below calls it first. |
| Review service (C7, write side) | `src/review.py` | Review, dismiss, reopen, record an action, submit a note, confirm or edit or reject a candidate, resolve an exception, refresh the run. Each one checks permission, writes in one transaction, and writes an audit row. |
| Views (C7, read side) | `src/views.py` | Builds what the page shows: the ranked flag list, a flag's basis, the notes, the exceptions, the action log. Every projected number is built as a `Shown(value, tier, label)`, so the page cannot print a tier-2 number without its label. |
| Page | `app.py` | Login, tabs (Flags, Notes and events, Exceptions, Action log, Reports for step 7), the run header. No SQL, no rules. |

**New tables (C2).** The schema does not migrate, so delete any old `data/deli.db`.

| Table | Key fields |
|---|---|
| app_user | username, display_name, password_hash (scrypt, salted), role (manager or staff), store_id, department, active |
| review | id, line_id (the lot), flag_id, reviewer, decision (reviewed, dismissed, reopened), reason, decided_at |
| flag_action | id, line_id, flag_id, kind (order reduced, rotation tightened, stock moved, other), detail, recorded_by, recorded_at. Recorded, never performed. |
| audit_log | id, at, username, action, target, detail, outcome (allowed or denied). SQLite triggers refuse UPDATE and DELETE on it, and a test checks that. |
| forecast_effect | run_id, kind (event or holiday), ref (candidate id or holiday date), label, start_date, end_date, effect_pct (empty when the model learned nothing), items, note. Written by the run, one row per event or holiday inside the horizon. |
| flag (new column) | projected_unsold_no_events: what the lot's projected unsold would be if no confirmed event counted. Empty for a baseline flag. |

**Status of a flag (NFR-9).** Each run writes its own flag rows, so the status has to follow the lot. The `review` table is the truth: a lot's status is its latest review decision (`reviewed`, `dismissed`, or `open` after a reopen or with none). It is `expired` when the lot's expiration date is before the as-of date of the latest run. The review layer also writes the status into the flag rows of that lot, and `run_risk` gives a new run's flag rows the lot's current status when it inserts them (a small change in `src/risk.py`). The page shows who changed a flag and when.

**The flag list (FR-6, NFR-2).** One list, ranked as the engine ranked it (days to expiration, then projected unsold), from the latest run. One row per flag: rank, item, lot, days to expiration, estimated stock, projected unsold with its range, status, forecast source, and a one-line reason. The reason is built from a template, not by a language model: "Lot L-104 (12 lb) expires in 5 days; about 4.0 lb (2.1 to 5.6) is projected unsold at the current pace." Two sentences at most, checked by a test over every flag in the generated data. Dismissed and reviewed flags stay in the list with their status, below a filter the manager can switch.

**A flag's basis (FR-7, E13).** Selecting a flag opens four items, each a stored record, never recomputed: (1) the lot record (received quantity, dates, source file); (2) the forecast the run stored for that item up to the lot's expiration, with the 10th, 50th and 90th percentile and the baseline beside it, and the model version or the reason the baseline was used; (3) the context signals used, meaning the holidays in those dates and the events confirmed by the run's as-of date that overlap them (an event applies if it was confirmed on or before the as-of date, the same rule the forecast used), or "not used" when the baseline made the flag; (4) the stock-allocation assumption stored on the flag, with the item's other open lots and their estimates.

**Tier labels (FR-8, E14).** Observed values (lot received quantity, dates, sales, discards) carry a "tier 1, observed" tag; estimated stock, forecasts, projected unsold, ranges and flags carry "tier 2, projected". The estimate of stock is tier 2 because it comes from the FIFO replay. A test walks every view the layer builds and fails on any numeric field that has no tier.

**Forecast changes and event effects (Caleb's request, 2026-12-05).** The page should make three things obvious: what the numbers were last period, what they are now, and how events push the forecast.

*Last period* means the previous run, and the page always names it ("Compared with the run of 2026-11-15"). A selector can switch the comparison to the run closest to seven days earlier (D10). With only one run it says "no earlier run". From the stored `flag` and `forecast` rows of the two runs, nothing recomputed:
- **Per flag:** projected unsold now against then, with the change ("4.8 lb, was 4.0 on 11-15, +0.8") and a chip: New (the lot was not flagged then), Worse, Better, Unchanged (a change under 0.05 of a selling unit).
- **Per item, on the basis screen:** expected demand from today to the lot's expiration, now against the previous run over the same dates only, with the change in percent. Same-dates-only keeps it like for like.
- **Cleared since the last run:** flags in the previous run that are not in this one, with their old projection. The reason is given only when stored data supports it: the lot has expired; a confirmed event overlapping its days was confirmed since the previous run (the S3 case: "Playoff game, +25%, confirmed 11-17"); otherwise "no longer flagged: below the threshold, or the item's data checks now suppress it". The page does not guess beyond that.
- **Events confirmed since the previous run** are listed at the top of the header, so a change in the numbers can be matched to a decision.

*Event and holiday effects.* The model's forecast for a day is the item's ordinary demand times a multiplier it learned from the weekday, the holiday and the event. To show the size of one event, the run asks the same trained model twice for the event's dates, once with the event and once with that event removed, and stores the median across items of with divided by without, minus one. That is `forecast_effect`, one row per confirmed event and per holiday inside the horizon. It is tier 2 and labeled "the model's estimate". The page shows it as "Thunderstorm, Sat to Sun: -10% (40 items)".
- **On each flag:** the events and holidays that fall between today and the lot's expiration, each with its percent, and one line: "Without confirmed events this lot would project 6.1 lb unsold; with them 4.8 lb" (from `projected_unsold_no_events`).
- **On the notes screen:** a confirmed event shows its effect from the latest run. A proposed one shows "not in the forecast until confirmed", because the trained model is not kept between runs, so there is no preview of what it would do. (A preview would need the model stored or retrained on request; left out, say so if you want it.)
- **Honest edge cases:** an event the model has too little history to learn (R7: it needs about 20 item-days) shows "no effect learned; these days are forecast as ordinary days" rather than 0%. If the effect the model learned points the opposite way from the direction the manager entered, both are shown ("you entered: lower, large; the model learned +4%"). A run that fell back to the baseline stores no effects and the page says "baseline forecast: events and holidays are not used".
- **Where the code goes:** `run_risk` computes the effects and the no-events projection with the model it already has (one extra prediction per flagged item), so it costs seconds, not a retrain. The measured time of a run is in D5.

**Notes and events (FR-3, K2).** A manager types a note. The layer stores it with the note date, runs the configured interpreter on it (the mock or Claude, as `python -m src.interpreter` does), and shows the result: a candidate (type, dates, direction, magnitude, rationale, interpreter label) or "not an event" with the reason, or "needs a rewrite", or "the interpreter is unavailable, try again". The manager confirms, edits or rejects a candidate; `decided_by` is the signed-in user. A confirmed event reaches the forecast only at the next run (or after "Refresh", D5), and the page says so. The page shows "Mock interpreter" beside every candidate whose version is `mock-rules-1`.

**Exceptions (FR-11).** The open exceptions with type, record reference and reason; the manager can mark one resolved with a note. Resolving never edits the data (corrections are D7).

**Privacy (NFR-4, E10).** Discards carry no employee column, so identifiers are dropped before the dashboard sees anything. The test generates data with employee IDs, ingests it, builds every view and the audit log, and asserts none of the IDs appears in any text.

**Layout of the run header.** As-of date, run number and start time, forecast source (model or baseline) with its reason, and the note "Dates here are the data's dates, not today's" (D6). Step 8 adds the stale banner above it.

## 3. Decisions for you

**D1. How does a flag's review status carry over between runs?** The status must survive the next daily run, which writes new flag rows.
- **Recommendation:** the `review` table keyed by lot is the truth, written through to the lot's flag rows, with new runs inheriting it (the status rule above). The alternative is to derive the status only at read time and leave `flag.status` always `open`, which needs no change to `risk.py` but leaves a column that is wrong.

**D2. What happens when a dismissed lot's projection later rises?** It could stay dismissed or reopen on its own.
- **Recommendation:** it stays dismissed, but the row shows "Dismissed 2026-11-12 at 2.1 lb projected; now 4.8 lb" so the manager sees the change and can reopen it. Reopening on its own would bring back flags the manager already decided on, which is the alert fatigue risk (R2).

**D3. How do users sign in?** NFR-4 needs authentication and assignment but not a particular method.
- **Recommendation:** local accounts in `app_user` with salted scrypt hashes (standard library, no new dependency), created only by a command (`python -m src.access add-user`), never by the page. Each account is assigned a store and department, and the app is configured for one store and department, so an unassigned account is denied by the layer. No default password; the tests use throwaway accounts. Known limit, written in CLAUDE.md: no lockout, no password reset, no single sign-on.

**D4. Who may do what?**
- **Recommendation:** `manager` can do everything. `staff` can read the flags, their basis, the exceptions and the action log, and nothing else: no notes, confirmations, reviews, actions or refresh. Notes and confirmations are manager-only because the report says the manager types and confirms (flow 2). Easy to widen later.

**D5. Does confirming an event update the flags at once?** (revised 2026-12-05) S3 reads as if it does: "Once confirmed, Friday demand rises, the projection falls to 0 lb, and the flag clears."
- **Decided:** a manager-only "Refresh forecasts" button calls `run_risk` (audited), behind a confirmation so it cannot be hit by accident.
- **Measured runtime** (default generated data, 43 items, 26 weeks): a run takes about 3.5 seconds when the stored backtest is still fresh (it is reused for 7 days) and about 13 seconds when the backtest has to be redone. The effect calculation above adds a little. I will re-time it with the effects in and put the number on the page.
- **The confirmation:** pressing the button opens a dialog: "Refreshing re-runs the forecast and usually takes under 15 seconds. This page will not respond until it finishes. Other signed-in users are not affected. Refresh now?" with Cancel and Refresh. Streamlit blocks only the session that started the run, so the risk is that one manager is stuck waiting, and a second click or a second tab should not start a second run. The layer therefore holds a run lock (one refresh at a time, with a timeout so a crash cannot leave it stuck): a second request while one is running is refused with "A refresh is already running (started 12:03)". The button is also disabled for the rest of the session's run, and the result (new run number, flags changed) is shown when it ends. If a run fails, the page keeps the last good results and says the refresh failed (the full stale-run banner is step 8).

**D6. What is "today" on the page?** The generated data ends 2026-11-16, and the real date is later.
- **Recommendation:** the page uses the latest run's as-of date as today (for the note date, "expired", and days to expiration) and says so in the header, as the pipeline already does. A real deployment would have the as-of date equal the real date.

**D7. Corrections to lot or event records.** Flow 4 says a correction is stored beside the original. The only defined case is a missing expiration date; supporting it means a `lot_correction` table and a change in the stock replay.
- **Recommendation:** leave it out of step 6 and list it as not done. No evidence item needs it, and it touches code that steps 3 and 4 tested heavily. Say so if you would rather have it now.

**D8. How is E12 ("25 flags fit one screen") evidenced?** (revised 2026-12-05)
- **Decided:** a structural test (one row per flag, each row one line high with a reason of two sentences or fewer and under about 160 characters, 25 rows in the generated data), and Caleb checks the layout in his own browser, so I will not take a screenshot. The one-line rows now also carry the change since last run and the event chips, so the row width has to stay within one line at 1920 by 1080; I will tell you what to look for.

**D9. How is the page tested?** The rules are tested at the layer, like every earlier step. The page gets Streamlit's own test runner (`streamlit.testing.v1.AppTest`) for what only the page can show: a denied user sees nothing, the mock label appears, the tier tags are on the page, a staff user has no review buttons.
- **Recommendation:** this, and no browser tests.

**D10. Forecast changes and event effects: the choices behind them (new).**
- **What "last period" means.** Recommendation: the previous run (daily, so usually yesterday), always named on the page, with a selector for the run nearest a week earlier. The alternative is the previous run only, which is simpler.
- **Where the event percentages come from.** Recommendation: the trained model's own with-and-without answer, computed during the run and stored in `forecast_effect`. It is an estimate, not a fact: it is what the model learned from comparable past events, and it is shown as such. The manager's entered magnitude (small, moderate, large) is not a percentage, so I do not convert it to one.
- **The "without events" projection** needs a new `flag` column and a change in `risk.py`. If you would rather not touch the engine for it, the page can still show each event's percent and the item-level demand change, and drop only the "would be 6.1 lb without events" line.
- **No preview for a proposed event** (see above).

## 4. Test plan

- **Access (E10):** wrong password, unknown user, inactive user and an unassigned user are each denied and logged; the staff role is refused every write; a manager is allowed; passwords are never stored or logged in clear; the audit log refuses UPDATE and DELETE.
- **Review (E7, NFR-9):** review, dismiss (a reason is required) and reopen each change the status, store who and when, and write an audit row; an action is recorded with its kind and detail and nothing else happens; the status survives a second run; a lot past its expiration shows expired; a dismissed lot whose projection rose shows the change note. No-connection check: the layer, views and page import nothing that can reach ordering, pricing or POS (a test lists their imports against an allowed set), and no action kind is "markdown" (NFR-5).
- **Flag list (E12, FR-6):** ranking matches the engine's; every reason is two sentences or fewer; 25 rows are built in one list; the staff and manager views show the same list.
- **Basis (E13):** for a sample of flags, all four items resolve and their values equal the flag's stored numbers; a baseline flag says events were not used; the events listed are exactly those the forecast used (checked against `confirmed_events` at the as-of date).
- **Tier labels (E14):** every numeric field in every view has a tier; observed and projected values carry different tags.
- **Notes (K2):** a submitted note is stored and interpreted; a candidate is shown with the mock label while the mock is on; confirm, edit and reject record the signed-in user; a staff user cannot do any of them; an unavailable interpreter leaves the note pending with a message; an unconfirmed candidate never changes a run (the existing E5 tests stay green).
- **Exceptions:** listed with reason; resolving needs a note and is audited.
- **Privacy (E10):** employee IDs from generated data appear in no view text and no audit row.
- **Changes (D10):** the delta of a flag equals now minus the previous run's stored value; a lot not flagged before is New; a flag in the previous run and not now appears under "Cleared"; the cleared reason names a confirmed event only when one overlapping the lot's days was confirmed after the previous run, and says "expired" only for an expired lot; the item demand delta uses only dates both runs cover; a single run shows "no earlier run".
- **Event effects (D10):** on a known synthetic case (the home game injected at +25%) the stored effect is close to +25% and the page shows it; an event with no history shows "no effect learned"; an opposite-sign effect shows both; a baseline run stores no effects and says so; `projected_unsold_no_events` is never lower than the flag's projected unsold for a "higher" event and never higher for a "lower" one; S3 end to end (confirm, refresh, the flag appears under Cleared with the event named).
- **Refresh (D5):** the button asks for confirmation, a second refresh while one runs is refused and logged, a staff user cannot refresh, a failed run keeps the last good results.
- **Page (D9):** AppTest cases for the denied login, the staff view, the mock label, and the tier tags.
- **Mutation check, as before:** break the permission check, the status carry-over, the tier tagging, the audit write, the dismiss-needs-a-reason rule, the previous-run comparison, the effect sign and the run lock on purpose and confirm a test fails each time.

## 5. New files and changes

New: `src/access.py`, `src/review.py`, `src/views.py`, `app.py`, and tests for each. Changed: `src/db.py` (four tables plus `forecast_effect`, the new `flag` column, audit triggers), `src/risk.py` (a new run's flags inherit the lot's status; the run stores event and holiday effects and the no-events projection), `src/forecast.py` (a prediction with one event or holiday removed), `README.md` and `CLAUDE.md` (how to create a user and run the dashboard). Streamlit is already in `requirements.txt`.

## 6. Built differently from this draft

Written 2026-12-05 after the build, so the draft and the code can be compared.
- **The refresh confirmation** is an inline block in the sidebar (a warning, Refresh now and Cancel), not a pop-up dialog. It behaves the same and Streamlit's test runner can drive it. The text says "usually under 20 seconds": measured 5.8 seconds, and 15.8 when the weekly backtest has to be redone.
- **A flag's basis** lists the item's other open lots with their recorded quantities and dates, and an estimate only for a lot this run flagged. Showing every lot's estimate would need the stock replay again at read time, a second code path that could disagree with the run.
- **`run.events_used`** (the ids of the confirmed events a run knew about) was added so "confirmed since the previous run" is exact. Comparing decision dates does not work, because an event confirmed on the page carries the data's date, which can equal the previous run's.
- **Event decisions on the page** are stamped with the data's date (design draft D6) and the real time of day, so the next refresh counts them. Reviews, actions and the audit log keep the real time, to the microsecond.
- **Access settings** (store and department) are in `data/access_config.yaml`, a separate file for C8, not in `pipeline_config.yaml`.
- **Effects of the day before an event** are their own rows (`event_before`), and each holiday day has its own row, because the model learns the day before and after a holiday as separate categories.
- **`README.md`** was not touched; it is empty and is a final deliverable. The commands are in `CLAUDE.md`.

## 7. Changed after Caleb's first look (2026-12-05)

- **Reason column cut off.** The reason repeated the item, lot and days, which have their own columns, so it was too long. It is now one sentence about the quantity ("About 15 ct of the 31 ct on hand is projected to be left at expiry (range 12 to 18 ct).") and the table has explicit column widths with Reason wide.
- **Tier wording.** "Tier 1" and "tier 2" come from the design report (FR-8, NFR-6, K3): a recorded fact must never look like an estimate. Column headings now say "projected" or "est." and one legend line names tier 2; the detail views keep "projected (tier 2)" and "recorded (tier 1)". The data model still carries the tier on every number.
- **Rank** is now called Priority, with a tooltip: 1 is the lot that expires soonest; lots expiring the same day go in order of how much is projected to go unsold (FR-6).
- **Counts** (units `ct`, `each` and similar) show as whole numbers, halves rounding up; weights keep one decimal.
- **Landing page.** The first tab, Overview, lists every lot with stock. This needed a stored projection for every lot (`lot_projection`), not only flagged ones. It shows both what will sell and what will be left, because the projected unsold quantity is what flags and the threshold are decided on, and what will sell is the number a manager orders against; the two always add up to what is on hand. The run header and the comparison choice moved above the tabs.
- **Flag threshold.** An unflagged lot's status names its threshold ("OK: under its flag threshold of 4.9 lb"), because the threshold is the larger of one selling unit and 10% of the lot received, so 4 lb can be fine for one lot and flagged for another.

## 8. Changed after Caleb ran the demo (2026-12-05)

- **Reason cut off, and the layout.** Checked in a real browser at 1366 and 1920 wide. The table keeps its column widths and does not shrink, so on a laptop the columns past the first few were off the right edge, and the Reason, being last, was cut. The sidebar (about a third of a laptop screen) is gone: who is signed in, Refresh forecasts and Sign out are one row at the top. Columns have explicit pixel widths and the Reason sits beside the number it explains; Change and Events, which a manager can also read in a flag's detail, are last. The reason is now a short sentence ("Projected 15 ct of 31 ct unsold, over the 11 ct threshold.") because the range and the lot are already in their own columns.
- **No scrolling inside the tables.** The flag table showed 10 rows and scrolled inside itself, which works against "25 flags on one screen"; it is now as tall as its rows. The overview is capped at 700 pixels and scrolls beyond that.
- **Changes in a count.** A change smaller than half a unit is "Unchanged" for a count item, since it would display as zero; a weight still uses a twentieth of a pound. The dismissal note and the "without events" line use the same rule.
- **Calendar on Notes and events.** A month grid (Monday first) beside the selected day's details and the note form. Each day shows a green dot for a confirmed event, a yellow one for an event waiting for a decision, and a star for a holiday; the data's today is in brackets. Clicking a day shows its events (with their status, who decided, and the model's estimated effect), its holiday, and the notes written that day; clicking a later day selects a range, clicking the same single day clears it, and clicking an earlier day starts again. Staff can look but not enter.
- **How the picked day reaches the interpreter.** The date is written into the note text, so what the interpreter is sent is still only note text and today's date (report I2). The mock interpreter honors a date written YYYY-MM-DD and prefers it to a weekday typed in the note; the language model's instructions say to use such a date exactly. A day outside yesterday to 14 days ahead is refused before anything is saved, and the form's button is disabled with the allowed range shown.
- **Not done:** the calendar does not show the day-before lift an event also causes, and it does not let a manager drag an event to another day; both are possible later.

## 9. Stay on the tab, event colors, a larger data date (2026-12-05)

- **Staying on the tab.** After submitting a note or pressing Refresh forecasts the page showed Overview again. Cause, found by reproducing it in a browser: a result message or the refresh warning appeared above the tabs, which moved the tabs down the page, and Streamlit forgets the open tab when its position changes. The messages now live in containers created at fixed positions above the tabs. Nothing is remembered in session state, so it holds for every action, not only those two.
- **Colors follow the calendar.** Green is confirmed (and confirmed with changes), yellow is waiting for a decision, red is rejected. Confirm is a green button and Reject a red one; each event is a box tinted and edged in its status color with the status written in that color; each note's heading carries the same dot, and a note that is not an event has a grey one. The button colors use CSS on the class Streamlit gives each keyed widget, so they depend on Streamlit keeping those class names.
- **The data date is large** (about 2.2 rem, bold) above the smaller run details, since it is the one date a manager must not mistake for today's.
- **Reject beside Confirm.** They were at opposite ends of the row; they now sit together.
