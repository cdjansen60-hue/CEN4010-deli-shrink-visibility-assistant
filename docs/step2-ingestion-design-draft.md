# Step 2 Design Draft: Data Store, Ingestion, Exception Queue (C1, C2)

Draft for Caleb's review. Written from the design report (Sections 4.2, 7.3, 8.1, 8.2) and the generator's output. Decisions D1 to D5 in Section 3 were accepted on 2026-11-27 (D1 narrowed to prototype simplifications; the D2 and D3 wording is in the markdown copy of the report). The code is drafted in `src/db.py`, `src/ingest.py` and `tests/test_ingest.py`, pending review.

## 1. What step 2 delivers

Done when **E1** and **E2** pass (report 8.1):

- **E1.** A two-line delivery for one item is stored as two lots (FR-1).
- **E2.** Removing sales days produces a gap and an exception, never zeros (FR-2, FR-11).

Also in scope, because they are C1's job: employee identifiers are dropped at ingestion (NFR-4, tested fully at E10 in step 6), row-level errors go to the exception queue while the rest of the file loads, and a file-level error rejects the file (I1).

Not in scope: weather and holiday feeds, the notes feed and event interpreter (step 5), stock allocation and flagging (step 3), the dashboard view of exceptions (step 6), and an adapter for a real SIIMS export (the generator's CSV layout is the generic contract).

## 2. Proposed design

**Inputs** are the four generator feeds, read from a feed directory. The pipeline never opens `truth/`.

| Feed | Columns |
|---|---|
| items.csv | item_id, description, selling_unit |
| receiving.csv | line_id, item_id, delivery_date, received_qty, expiration_date |
| sales.csv | item_id, sale_date, qty_sold |
| discards.csv | scan_id, item_id, discard_date, qty, employee_id |

**SQLite tables (C2).** Every loaded row carries a `source_file_id`.

| Table | Key fields |
|---|---|
| source_file | id, path, sha256, status (loaded, rejected), loaded_at, rows_read, rows_loaded, rows_rejected, rows_duplicate |
| item | item_id, description, selling_unit |
| lot | line_id (the lot ID), item_id, received_qty, receipt_date, expiration_date (NULL allowed) |
| sales_daily | item_id, sale_date, qty_sold |
| discard | scan_id, item_id, discard_date, qty (no employee column) |
| data_gap | item_id, sale_date (derived and rebuilt after every sales load, so it has no source file) |
| exception | id, type, source_file_id, record_ref, reason, status (open, resolved), created_at |

`exception` is generic on purpose: later stages (stock allocation, interpreter, run failures) write to the same queue. `record_ref` is a file and line or a record key, never the raw row, because a raw discard row would carry the employee ID.

Quantities are stored as REAL with the unit coming from `item`. Quarter-pound steps are exactly representable in binary floating point, so this is safe for the generator's data; arbitrary decimals from a real export would need more care.

**What happens to each injected defect** (the counts come from `truth/defects.csv`, which tests may read and the pipeline may not):

| Defect | Outcome in step 2 |
|---|---|
| malformed row: negative or non-numeric quantity, unparseable date, blank item_id | Row not stored. Exception `invalid_row` with the reason. The rest of the file loads. |
| missing expiration date | Lot **is** stored with a NULL expiration. Exception `missing_expiration`. Step 3 excludes it from flagging (4.2). |
| missing sales day | Gap recorded in `data_gap`, no zero stored. Exception `missing_sales_day` (see D2). |
| unmatched discard (item has no stock that day) | Not detectable here. See D3. |

A side effect for the tests: a *rejected* sales row also leaves a gap at its item-day, so the expected gap count is the removed days plus the rejected sales rows, not the removed days alone.

**Gap detection.** For each item, the expected calendar runs from its first sales date to the latest sales date anywhere in the file, so short-history items are not flagged for the weeks before they started and a missing final day is still caught. Stockout days are stored as zeros, because the pipeline cannot tell them from real slow days.

**Layout.** `src/db.py` (schema, connection) and `src/ingest.py` (one loader per feed, gap detection, a `load_all(feed_dir, db_path)` entry point), run as `python -m src.ingest --feeds data/generated --db data/deli.db`. `*.db` is already gitignored.

## 3. Decisions for you

**D1. The report and the generator disagree in a few places.** Per CLAUDE.md I should not pick silently.

| Topic | Report | Generator | My recommendation |
|---|---|---|---|
| Discard timestamp | "date and time" (2.6, 7.3) | date only | Keep date only; update the report text. |
| File cadence | one file per source per **day** (I1) | one file per feed for the whole history | Accept any file covering any date range; the history file is a backfill and later daily files use the same loader. Update I1's wording. |
| Unit | discard and lot records carry a unit | no unit column; it lives in items.csv | Take the unit from `item`. |

**D2. Does a single missing sales day raise an exception?** 4.2 says one missing day carries the forecast forward with a data-gap label, and that only two or more consecutive days raise an exception. E2 and FR-2/FR-11 say removing days produces a gap *and* an exception. I recommend an exception for every run of missing days, with the run length stored, so E2 holds and step 3 can still apply the 1-day versus 2-or-more rule. The report would then need one sentence changed.

**D3. Where is "unmatched discard" caught?** The report defines it as a discard that matches no item. The generator's defect is different: a discard for an existing item with no stock that day. That can only be known by replaying sales and lots oldest-first, which is the stock-estimation logic in step 3. I recommend that step 2 checks only that the item exists (blank or unknown item IDs become `invalid_row`), and the no-stock check is built in step 3 using the same queue. The report's definition and the generator's would then be reconciled in the revision log.

**D4. Duplicates and conflicts.** The generator never produces them, but FR-11 mentions conflicting data. I recommend: the same key with the same values is skipped silently (so re-loading a file is harmless), and the same key with different values keeps the original and raises a `conflict` exception. Resolving it is a dashboard job for later.

**D5. Also test E10's core part now?** A test that no employee identifier appears anywhere in the database is cheap and belongs to C1. I recommend adding it here.

## 4. Test plan

- **E1:** load S2's two lines (same delivery date, different expirations); two lot rows exist, each with its own quantity and expiration.
- **E2:** load the default data; every injected missing day appears in `data_gap` and has an exception, and no zero was inserted for it. The expected gap count is the removed days plus rejected sales rows.
- **Row-level errors:** exception counts by feed match the injected malformed and missing-expiration rows, and the rows are absent from their tables.
- **Idempotence:** loading the same files twice leaves identical table contents.
- **File-level error:** a file missing a required column is rejected with an exception and nothing from it is loaded.
- **Privacy:** no employee ID text in any table (D5).
- **Separation:** ingestion runs on a copy of the feeds with `truth/` removed.
