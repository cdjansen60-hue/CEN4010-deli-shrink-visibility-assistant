# CLAUDE.md

Project: **Deli Shrink Visibility Assistant** (CEN 4010 Final Project). Author: Caleb Jansen.
Repo: https://github.com/cdjansen60-hue/CEN1040-deli-shrink-visibility-assistant

## What this is

A decision-support prototype for grocery deli managers. It flags deli lots at risk of expiring unsold, ranked by days until expiration. The manager reviews every flag and keeps all ordering and rotation decisions. The system never orders, marks down, rotates, or discards anything, and markdown is never suggested.

## Source documents (read these first, in `docs/`)

- `CEN4010 - Assignment 2 - Solution Design Report Draft.md` is the authority for requirements (FR-1..FR-11, NFR-1..NFR-9), rules (Section 4.2), architecture (C1..C8, K1..K6, I1..I5), evidence (E1..E14), and build order (Section 8.1).
- `CEN4010 - Final Project.md` is the assignment: what must be delivered.
- `CEN4010 - Grading Criteria.md` is the rubric. Avoid excessive technical explanation typical of GenAI output.
- `CEN4010 - Guide to Canonical Architectures.md` covers the Data Intelligence pattern used here.

If code and the design report disagree, do not silently pick one. Flag it, and record the change (reason and effect) so the report can be updated. The report must distinguish planned from implemented.

## Decisions already made

- Language: Python. Forecast: scikit-learn `HistGradientBoostingRegressor` with quantile loss (10th, 50th, 90th percentiles), one global model, retrained weekly. A trailing same-weekday baseline always runs alongside it, and the baseline is used if the model loses the backtest (NFR-8).
- Data store: SQLite (relational, C2).
- Dashboard: Streamlit (C7). Streamlit enforces nothing, so review status, role checks, and the action log live in the Python/SQLite layer. The dashboard calls that layer and never writes to the database directly.
- Event interpreter (C3): Anthropic API when `ANTHROPIC_API_KEY` is set, otherwise a deterministic mock. The dashboard must show a visible "Mock interpreter" label when the mock is active. Only the note text and today's date are ever sent to the API (NFR-6).
- Data: synthetic only. Real store data is not authorized.
- Architecture: daily batch pipeline of eight components (C1 Ingestion and Validation, C2 Data Store, C3 Event Interpreter, C4 Forecast Service, C5 Lot Risk Engine, C6 Validation and Monitoring, C7 Review Dashboard, C8 Access Control and Audit). Components exchange records through C2.

## Key rules (details in report Section 4.2)

- Stock is tracked per lot (one delivery line = one lot). Sales are allocated oldest-expiration-first (FIFO). Discard scans carry no expiration date, so each discard is allocated to the oldest lot with stock, and discard validation is item-level only.
- Forecast horizon: days to the latest expiration among lots with stock, capped at 14. Needs at least 8 weeks of history. Under 4 weeks gives "insufficient history" and no forecast.
- Flag threshold: projected unsold of at least max(1 selling unit, 10% of lot received quantity).
- A missing sales day is never treated as zero. Missing expiration date, unmatched discards, and invalid rows go to the exception queue and are not assumed.
- Every estimate, forecast, and flag is labeled tier 2 (projected), distinct from tier 1 (observed).
- Only manager-confirmed events enter the forecast. The LLM never changes a number unreviewed.
- Employee identifiers in scan records are dropped at ingestion.

## Build order (report Section 8.1)

1. Synthetic data generator with documented injected effects (weekday, holiday, events, several lots per item, discards).
2. Data store, ingestion, exception queue (C1, C2).
3. Baseline forecast and lot risk engine (C5).
4. ML forecast and backtest (C4).
5. Context signals, event interpreter, confirmation gate (C3).
6. Dashboard review and action log (C7, C8).
7. Weekly calibration and pattern detection (C6).
8. Failure handling and performance.

Each step is done when its evidence items (E1..E14) pass. Write the test for an evidence item before or alongside the code that satisfies it.

## Current status (as of 2026-12-04)

**Step 1 (generator): done, committed.** Parameters are in `data/generator_config.yaml`. `tests/test_effects_recoverable.py` checks that the weekday, holiday, and event effects can be recovered from `sales.csv` (52 weeks, seed 7, tolerances 0.05 on weekday ratios and 5% on lifts); the measuring code is `scripts/check_effects.py`, which reads `truth/` and so stays out of `src/`. Versions in `requirements.txt` are pinned (Python 3.13). Decided 2026-12-04: lots are never sold on their expiration date (the leftover is discarded at the start of that day, before sales), so the generator was changed and retuned. `SHORT_SHELF_SHARE` 0.15, `DELIVERY_SIZE` 0.95 to 1.30, delivery gap 4 to 6 days, waste target 5 to 8% (about 6.5% over seeds 1 to 8, worst seed 6.9%), stockouts about 4.6% averaged over those seeds (worst seed 7.0%). Larger deliveries were rejected because waste passes 8%. The anchors S1 to S3 still end their history with a few zero-sales days (5, 6 and 3 on the default seed).

**Step 2 (C1, C2): done, reviewed by Caleb, committed.** `src/db.py` (SQLite schema, exception queue, `record_exception_once`), `src/ingest.py` (loaders, validation, gap detection), `tests/test_ingest.py` (E1 and E2). Accepted choices: a zero quantity is rejected for lots and discards but allowed for sales; an identical file (same SHA-256) is skipped; a same-key, different-value row keeps the original and raises `conflict` (counted in `rows_conflict`); lots that expire before receipt are out of scope. Delete any old `data/deli.db` and re-ingest after schema changes, since the schema does not migrate. Accepted limits: a missing first sales day and an item with no sales rows are undetectable; gap exceptions are not auto-resolved and a growing gap run raises a new exception beside the old one; a repeat load of a rejected file adds another `file_error`.

**Step 3 (C5): done, committed (five commits).** Design and decisions D1 to D5 are in `docs/step3-risk-engine-design-draft.md` (accepted 2026-12-04). Key decisions: a lot is never sold on its expiration date (this changed the generator, see above); the baseline skips days with no estimated stock; lots with no expiration date count as stock, last in order, and are never flagged; a run of two or more missing days inside the last 4 weeks suppresses an item's flags; pipeline settings live in `data/pipeline_config.yaml` (one config file per component).
- Built and tested: `src/pipeline_config.py` + `data/pipeline_config.yaml`; `src/stock.py` (per-lot FIFO replay, `unmatched_discard` and `sales_exceed_stock` exceptions, no-stock days); `src/baseline.py` (same-weekday mean, `insufficient_history` exception, gap labels and suppression); `src/risk.py` (projection, threshold, ranking, `run`/`forecast`/`flag` tables, `python -m src.risk`). 109 tests pass. E3 passes at engine level (S1 4.0 lb flagged; S2 lot A 2.0 lb flagged and ranked first, lot B not flagged) and end to end on generated data (S1 and lot A always flagged, lot B never, over nine runs). The replay matches the generator's per-lot truth on every item with no injected defect. Skipping no-stock days roughly halves the baseline's error against true demand and brings S1 to S3 to 0.95 to 1.02 of true demand (0.75 to 0.89 without). The tests were checked by breaking the code on purpose (6 ways in the replay, 5 in the baseline, 11 in the risk engine).
- Known limit: a lost sales row or delivery leaves the stock estimate wrong for that item afterwards (phantom stock can hide a later no-stock discard).
- Not done: a daily pipeline command that ingests, runs the risk engine and writes everything (step 8 territory; `python -m src.ingest` then `python -m src.risk` do it in two steps for now), the dashboard (step 6), and performance at 500 items (E11). Flag review status does not carry over between runs yet (each run writes its own flags); that is a step 6 question. Suggested commits: config, replay with the `db.py` helper, baseline, risk engine, docs.
- Report changes go through `docs/report-changes.md`: R1 to R7 are Approved and already in the reading copy; R8 to R10 (from step 5) are Approved 2026-12-05 but NOT yet in the reading copy (ask Caleb before editing it). The real report still needs all the approved ones (Caleb's Claude App does that).

Step 2 behavior to remember: bad rows go to the exception queue and the rest of the file loads; a missing file or column rejects the file; a lot with a blank expiration is stored with NULL and raises `missing_expiration`; missing sales days go in `data_gap` (never zeros) with one `missing_sales_day` exception per run of days; identical files are skipped on re-load and a same-key, different-value row raises `conflict`; employee IDs are never stored. Known limits: a missing first sales day for an item is undetectable; gap exceptions are not auto-resolved; performance at 500 items (E11) is untested.

**Step 4 (C4, part of C6): done, committed (five commits).** Design and decisions D1 to D7 are in `docs/step4-forecast-design-draft.md` (accepted 2026-12-04). Weather enters only as manager-confirmed severe weather events, not as a feed (R5).
- Built and tested: `src/context.py` (holiday signals in `context_signal`, from the `holidays` package, observed=False); `src/forecast.py` (one global `HistGradientBoostingRegressor` with quantile loss at 0.1, 0.5 and 0.9, predicting a multiplier on each item's ordinary weekday demand from the weekday and a holiday category; trained on data before the most recent Monday, nothing stored); `src/backtest.py` (8 weekly cutoffs, 14-day forecasts, model and baseline scored on the same valid item-days, choice on overall MAE with a tie going to the model, result stored in `backtest`, reused for 7 days, `python -m src.backtest`); `src/risk.py` now takes the forecast source from the latest backtest: model flags are decided on the 50th percentile and carry a low (90th percentile demand) and high (10th); the run records model version, training window and inputs; any model failure falls back to the baseline with a reason and a `model_failure` exception, and too little history falls back with a reason only. The baseline's data checks (history, usable weekdays, missing-day runs) gate every item whichever forecast supplies the numbers. New settings: `min_training_weeks`, `level_weeks`, `backtest_weeks`, `model_max_iterations`, `random_seed`. Schema: `context_signal`, `backtest`, and new columns on `run` and `forecast` (delete any old `data/deli.db`). 185 tests pass (about 84 seconds).
- E4 result on generated data (seven runs, 26 to 79 weeks): the model's MAE is 8% to 14% below the baseline's, scaled MAE also lower, and the 10th-to-90th interval holds 75.5% to 81.8% of actual values. FR-4 on 79 weeks (as-of 2027-11-22): model p50 over the same-weekday baseline is about 1.4 to 1.5 for Thanksgiving (injected 1.5), 1.2 the day before (1.15) and 0.71 after (0.7); the test tolerance of 0.2 is the AI's proposal, not yet confirmed by Caleb. A full risk run takes about 10 seconds on the default data, a backtest 6 to 11, a model training about 3 on 20,000 item-days. Mutation checks: 10 breakages in the backtest, 9 in the risk integration, 8 in the forecast, 3 in the context code, all caught after the gaps they exposed were fixed.
- Model limits: it learns a holiday or effect only if at least about 20 item-days saw it (minimum leaf size); an unseen holiday is forecast as an ordinary day. Noiseless synthetic data makes the quantile trees unable to split, so model tests need some noise.
- Not done: the AI log row's review cell; E11 performance at 500 items; the dashboard (step 6). Report entries R1 to R7 are Approved and in the reading copy (R6: the flag range is approximate; R7: the model needs enough examples to learn an effect); the real report still needs them (Caleb's Claude App).

**Step 5 (C3): built, tested and committed (three commits: notes feed and gate, interpreter, events as a model feature).** Design and decisions D1 to D7 are in `docs/step5-events-design-draft.md` (accepted 2026-12-04).
- Built: the notes feed (`notes.csv`, optional, loaded by `src/ingest.py` into `note`); `src/notes.py` (the interpretation contract and its validation, the candidate lifecycle, and the confirmation gate: `propose`, `confirm`, `edit`, `reject`, `confirmed_events`, `confirm_all_synthetic`); `src/interpreter.py` (`MockInterpreter` labeled "Mock interpreter", `ClaudeInterpreter`, one retry then `needs_rewrite` plus an `interpreter_invalid` exception, service failure leaves the note pending plus `interpreter_unavailable`, each note read as of its own date, `python -m src.interpreter --db ... [--confirm-synthetic]`); confirmed events as a second categorical model feature in `src/forecast.py`; `scripts/eval_interpreter.py` (E6; `--real` uses the API and is never run by tests); `scripts/check_event_benefit.py`.
- Rules to remember: a note the interpreter calls `no_event` (including uncertain ones) creates no candidate; an event is used only from the day it was confirmed, in forecasts, training and the backtest; the mock follows the generator's wordings, so its E6 scores (100% on 36 notes) say nothing about a language model; the Claude model is the `interpreter_model` setting (default `claude-opus-5-5`); `tests/conftest.py` makes any attempt to build a real Anthropic client fail and removes the API key from the environment, so no test can call the API. I did not enable the server-side refusal fallbacks (the API guidance's default) because they cannot be tested without a key, and a refusal already degrades safely.
- Evidence: E5 at engine level reproduces the S3 hand numbers (9 lb lot, 1.3 lb/day: 1.07 lb unsold and flagged, then 0.37 lb and cleared once Thursday and Friday are lifted 25%); on generated data an unconfirmed, rejected or missing S3 note gives identical forecasts and flags, and confirming it raises only Thursday and Friday (median about 1.25) and never raises a lot's projected unsold. With the generator's own S3 numbers (1.5 lb/day) the S3 lot is not flagged even before the note. `python -m scripts.check_event_benefit`: confirmed events change nothing when known only at the Monday cutoff, and cut the error by 9.4% (default data) or 1.4% (52 weeks) when known the day before. 348 tests pass (about 2 minutes). Mutation check: 23 breakages across notes, interpreter, forecast and risk; the one that survived (a redundant uncertainty marker) is now pinned by its own test.
- Not validated: the real Claude interpreter (no API call was made; the request shape is tested with a fake client only, and whether the API accepts `output_config` with both `format` and `effort` on this model is unconfirmed), E6 on the real interpreter (needs a key and a small paid run: `python -m scripts.eval_interpreter --real`), and the dashboard side of notes and confirmation (step 6).

**Paused 2026-12-05. Resume here.** Steps 1 to 5 are committed (step 5 has three commits; its docs are a fourth). Open items, all for Caleb:
1. Say whether to update the reading copy for R8 to R10, which Caleb approved on 2026-12-05 (the entries in `docs/report-changes.md` are marked Approved; the copy is not yet changed).
2. Confirm the FR-4 holiday tolerance of 0.2 (the AI's proposal), and fill in the review cells still marked `_(add after your review of the code)_` in the AI log (steps 3, 4 and 5, plus the scaffolding and 2026-11-18 rows).
3. Decide whether to run E6 on the real interpreter: it needs `ANTHROPIC_API_KEY` in `.env` and a small paid run of 36 short synthetic notes (`python -m scripts.eval_interpreter --real`). It also settles whether the API accepts the request as written, which is unverified.
4. Decide whether to enable the server-side refusal fallbacks for the Claude interpreter (left off, see step 5), and whether to leave the generator's S3 anchor at 1.5 lb/day (the S3 lot is then never flagged; S3 is proven by hand numbers instead).
5. The real report (kept outside the repo) still needs R1 to R10 applied by Caleb's Claude App, with Figures 1 and 2 checked for weather-feed, model and interval labels.
Then step 6 (dashboard, C7 and C8: notes entry and confirmation by a person, the "Mock interpreter" label, tier 2 labels, exceptions, review status, the action log, roles) or step 7 (weekly calibration and pattern detection). Not yet tested anywhere: performance at 500 items (E11).

**Environment:** the scratch venvs used in earlier sessions lived in a temporary folder and may be gone. To run anything: create a venv on Python 3.13, `pip install -r requirements.txt`, run `pytest` from the repo root (the `scripts` and `tests` packages must be importable). The full suite takes about 2 minutes. Tests never call the Anthropic API: `tests/conftest.py` removes the key and makes building a real client fail. Delete any old `data/deli.db` after a schema change (the schema does not migrate). On this Windows setup a very long shell heredoc (a big Python script or file pasted into a Bash command) can fail to parse before running anything; write files with the Write or Edit tools instead. A script that rewrites a source file must keep its line endings (use bytes), or it turns CRLF files into LF.

Generator facts a later step needs:
- Default run: 40 items plus anchors S1 to S3 (43 items), 26 weeks from 2026-05-18, seed 42. As-of date is the day after history ends (2026-11-16). Output is deterministic for a given seed and settings; truth files change with the seed.
- Anchors S1 to S3 are hand-placed lots received on the as-of morning (after the sales history), for E3. S1: 12 lb, expires as_of+5, 1.6 lb/day. S2: 6 lb expiring as_of+2 and 8 lb expiring as_of+6, 2 lb/day. S3: 9 lb expiring the Sunday after the playoff game note, 1.5 lb/day (my choice, not in the spec). Details in the comment in `make_items`.
- Anchors stop regular deliveries early, so their last ~5 history days show zero sales.
- Stockout days appear as zero-sales rows in the sales feed. The flag lives only in `truth/stockouts_truth.csv`.
- Defects (3 to 5 each) are listed in `truth/defects.csv`. Malformed rows corrupt an existing row in place and log the original value.
- Default window has no Thanksgiving or Christmas. Use `--start 2026-08-31` to include them.
- Only the pipeline's inputs are the feeds (items, receiving, sales, discards, notes). It must never read `truth/`.

## Working rules

- Treat generated code as a candidate. Run it and review it. Do not claim a validation result that has not been run.
- Keep AI assistance logged in `docs/AI_ASSISTANCE.md`, one table row per activity in the shape of Appendix A of the design report: AI contribution (including what was rejected or revised), Caleb's decision, and validation that was actually run.
- Caleb reviews and architects; he does not write the code. Draft code for his review, do not prompt him to write it. Work one logical piece at a time.
- Ask Caleb before editing the design report (`docs/CEN4010 - Assignment 2 - Solution Design Report Draft.md`), every time, showing the exact wording. It is a reading copy of the real report. Every change the real report needs goes in `docs/report-changes.md` as an entry (Proposed until Caleb says yes, then Approved) with exact wording, location and the Appendix B (revision log) row. Caleb's Claude App applies Approved entries to the real report.
- When code and the report disagree, flag it and record the change (reason and effect), as in the source-documents section.
- Make small commits with meaningful messages, one logical change each.
- Never commit secrets. Keep `.env` gitignored and ship `.env.example` with blank values. Tests must not call the real API; use the mock.
- Keep thresholds and windows configurable in one config file per component (`data/generator_config.yaml` for the generator, `data/pipeline_config.yaml` for the pipeline), since they are starting values to tune against the backtest.
- Keep the scope bounded. No ordering, POS, or pricing integration, no real-time processing, no theft-driven shrink.

## Repository expectations (Final Project deliverable)

README.md (purpose, architecture summary, prerequisites, setup, configuration, run and test instructions, sample data guidance, limitations, repo link), LICENSE, CONTRIBUTING.md, tests, config, and docs. A reviewer must be able to stand up and run the project from the repo, with and without an API key.

## Commands (fill in as they are created)

- Setup: `pip install -r requirements.txt`
- Generator parameters: edit `data/generator_config.yaml`, then regenerate.
- Generate data: `python -m src.generate_data --items 40 --weeks 26 --seed 42 --out data/generated` (writes feeds plus a `truth/` folder the pipeline must never read; `data/generated/` is gitignored)
- Ingest feeds into SQLite: `python -m src.ingest --feeds data/generated --db data/deli.db`
- Run the risk engine on an ingested database: `python -m src.risk --db data/deli.db [--as-of YYYY-MM-DD]`. Full daily pipeline command: TBD
- Run the backtest on an ingested database (prints model and baseline error side by side and stores the result): `python -m src.backtest --db data/deli.db`
- Interpret pending notes (the mock without `ANTHROPIC_API_KEY`, Claude with it; reads `.env`): `python -m src.interpreter --db data/deli.db [--confirm-synthetic]`. `--confirm-synthetic` is for generated history only.
- Score an interpreter on the generated notes (E6): `python -m scripts.eval_interpreter --data data/generated [--real]`. `--real` spends money and needs a key; tests never use it.
- Show how much confirmed events help: `python -m scripts.check_event_benefit [--seed 42] [--weeks 26]`
- Run dashboard: `streamlit run app.py` (TBD)
- Tests: `pytest`
- Print the effect-recovery numbers: `python -m scripts.check_effects --data data/generated [--keep-stockouts]` (run from the repo root)
