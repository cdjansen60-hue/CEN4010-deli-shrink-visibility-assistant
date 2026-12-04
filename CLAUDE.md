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

**Step 2 (C1, C2): drafted and reviewed by Caleb on 2026-12-04, NOT yet committed.** Review outcome: zero-quantity rule, SHA-256 skip of identical files, and "original kept plus conflict exception" for restated sales rows were all accepted. Lots that expire before receipt are out of scope (no check). Review changes: conflicting rows now count in `source_file.rows_conflict` instead of `rows_duplicate` (delete any old `data/deli.db` and re-ingest, since the schema will not add the column), and employee identifiers are described as "never stored" (the report only requires that they are dropped). Accepted limitations: a missing first sales day and an item with no sales rows are undetectable; gap exceptions are not auto-resolved and a growing gap run raises a new exception beside the old one; a repeat load of a rejected file adds another `file_error`. Uncommitted files:
- `src/db.py` (SQLite schema, exception queue), `src/ingest.py` (loaders, validation, gap detection), `tests/test_ingest.py` (E1 and E2 pass; 25 tests, 33 in the suite).
- `docs/step2-ingestion-design-draft.md` (design and decisions D1 to D5, all accepted).
- Edits to the markdown copy of the design report: the 4.2 "Missing sales" and "Unmatched discard" rows, and two Appendix B rows. Caleb approved this wording. The real report (with diagrams, kept outside the repo) still needs the same edits applied by hand by Caleb.
- `docs/AI_ASSISTANCE.md` has two new 2026-11-27 rows (report edits; step 2 code), and the step 2 decision cell is now filled in. The scaffolding and 2026-11-18 rows each still have an `_(add anything else from your review)_` marker.
- When Caleb is ready, suggest separate commits: report edits, design draft, step 2 code and tests, doc updates. Do not commit until he asks.

Step 2 behavior to remember: bad rows go to the exception queue and the rest of the file loads; a missing file or column rejects the file; a lot with a blank expiration is stored with NULL and raises `missing_expiration`; missing sales days go in `data_gap` (never zeros) with one `missing_sales_day` exception per run of days; identical files are skipped on re-load and a same-key, different-value row raises `conflict`; employee IDs are never read or stored. Known limits: a missing first sales day for an item is undetectable; gap exceptions are not auto-resolved; the "no stock that day" discard check is deferred to step 3 (it needs stock estimation) and writes to the same queue; performance at 500 items (E11) is untested.

**Next:** commit step 2 when Caleb asks, then step 3 (baseline forecast and lot risk engine, C5; E3 for S1 and S2). Step 3 must also add the "discard for a known item with no stock to allocate" exception. Pipeline thresholds (flag threshold, horizon cap) are not in `data/generator_config.yaml`; decide at step 3 whether they join it or get their own config file (the working rule says one).

**Environment:** the scratch venvs used this session lived in a temporary folder and may be gone. To run anything: create a venv on Python 3.13, `pip install -r requirements.txt`, run `pytest` from the repo root (the `scripts` package must be importable).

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
- Ask Caleb before editing the design report (`docs/CEN4010 - Assignment 2 - Solution Design Report Draft.md`), every time, showing the exact wording. It is a reading copy of the real report, so also tell him which edits he must apply there, and add an Appendix B (revision log) row.
- When code and the report disagree, flag it and record the change (reason and effect), as in the source-documents section.
- Make small commits with meaningful messages, one logical change each.
- Never commit secrets. Keep `.env` gitignored and ship `.env.example` with blank values. Tests must not call the real API; use the mock.
- Keep thresholds and windows configurable in one config file, since they are starting values to tune against the backtest.
- Keep the scope bounded. No ordering, POS, or pricing integration, no real-time processing, no theft-driven shrink.

## Repository expectations (Final Project deliverable)

README.md (purpose, architecture summary, prerequisites, setup, configuration, run and test instructions, sample data guidance, limitations, repo link), LICENSE, CONTRIBUTING.md, tests, config, and docs. A reviewer must be able to stand up and run the project from the repo, with and without an API key.

## Commands (fill in as they are created)

- Setup: `pip install -r requirements.txt`
- Generator parameters: edit `data/generator_config.yaml`, then regenerate.
- Generate data: `python -m src.generate_data --items 40 --weeks 26 --seed 42 --out data/generated` (writes feeds plus a `truth/` folder the pipeline must never read; `data/generated/` is gitignored)
- Ingest feeds into SQLite: `python -m src.ingest --feeds data/generated --db data/deli.db`
- Run pipeline: TBD
- Run dashboard: `streamlit run app.py` (TBD)
- Tests: `pytest`
- Print the effect-recovery numbers: `python -m scripts.check_effects --data data/generated [--keep-stockouts]` (run from the repo root)
