"""Data store (C2): the SQLite schema and the exception queue.

Every loaded row carries the source_file it came from. Employee identifiers are not
part of any table. Dates are stored as ISO text (YYYY-MM-DD).
"""
import datetime as dt
import sqlite3

# Exception types written by ingestion. Later stages write to the same queue.
FILE_ERROR = "file_error"
INVALID_ROW = "invalid_row"
MISSING_EXPIRATION = "missing_expiration"
MISSING_SALES_DAY = "missing_sales_day"
CONFLICT = "conflict"
# Exception types written by the stock estimate (step 3).
UNMATCHED_DISCARD = "unmatched_discard"
SALES_EXCEED_STOCK = "sales_exceed_stock"
INSUFFICIENT_HISTORY = "insufficient_history"
# Exception type written when the model forecast fails and the run falls back to the baseline.
MODEL_FAILURE = "model_failure"
# Exception types written by the event interpreter.
INTERPRETER_INVALID = "interpreter_invalid"          # no valid answer after one retry
INTERPRETER_UNAVAILABLE = "interpreter_unavailable"  # the service could not be reached

SCHEMA = """
CREATE TABLE IF NOT EXISTS source_file (
    id             INTEGER PRIMARY KEY,
    path           TEXT NOT NULL,
    sha256         TEXT,
    status         TEXT NOT NULL CHECK (status IN ('loaded', 'rejected')),
    loaded_at      TEXT NOT NULL,
    rows_read      INTEGER NOT NULL DEFAULT 0,
    rows_loaded    INTEGER NOT NULL DEFAULT 0,
    rows_rejected  INTEGER NOT NULL DEFAULT 0,
    rows_duplicate INTEGER NOT NULL DEFAULT 0,
    rows_conflict  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS item (
    item_id        TEXT PRIMARY KEY,
    description    TEXT NOT NULL,
    selling_unit   TEXT NOT NULL,
    source_file_id INTEGER NOT NULL REFERENCES source_file (id)
);

-- One delivery line is one lot, so the delivery line ID is the lot ID.
CREATE TABLE IF NOT EXISTS lot (
    line_id         TEXT PRIMARY KEY,
    item_id         TEXT NOT NULL REFERENCES item (item_id),
    received_qty    REAL NOT NULL,
    receipt_date    TEXT NOT NULL,
    expiration_date TEXT,
    source_file_id  INTEGER NOT NULL REFERENCES source_file (id)
);

CREATE TABLE IF NOT EXISTS sales_daily (
    item_id        TEXT NOT NULL REFERENCES item (item_id),
    sale_date      TEXT NOT NULL,
    qty_sold       REAL NOT NULL,
    source_file_id INTEGER NOT NULL REFERENCES source_file (id),
    PRIMARY KEY (item_id, sale_date)
);

-- No employee column: employee identifiers are dropped at ingestion.
CREATE TABLE IF NOT EXISTS discard (
    scan_id        TEXT PRIMARY KEY,
    item_id        TEXT NOT NULL REFERENCES item (item_id),
    discard_date   TEXT NOT NULL,
    qty            REAL NOT NULL,
    source_file_id INTEGER NOT NULL REFERENCES source_file (id)
);

-- Derived, rebuilt after every sales load. A gap is a day with no sales row, never a zero.
CREATE TABLE IF NOT EXISTS data_gap (
    item_id   TEXT NOT NULL REFERENCES item (item_id),
    sale_date TEXT NOT NULL,
    PRIMARY KEY (item_id, sale_date)
);

-- A manager's free-text note. status says where it is in interpretation: 'pending' (not yet
-- interpreted), 'interpreted' (a candidate was proposed), 'no_event' (the interpreter judged it
-- not an event, with a rationale), 'needs_rewrite' (the interpreter gave no valid answer twice).
CREATE TABLE IF NOT EXISTS note (
    note_id             TEXT PRIMARY KEY,
    note_date           TEXT NOT NULL,
    note_text           TEXT NOT NULL,
    source_file_id      INTEGER NOT NULL REFERENCES source_file (id),
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'interpreted', 'no_event', 'needs_rewrite')),
    rationale           TEXT,
    interpreter_version TEXT
);

-- An event the interpreter proposed. Only 'confirmed' and 'edited' rows ever reach the forecast
-- (the confirmation gate). proposed_json keeps what the interpreter said, whatever the manager
-- later edits. A row has a decision (who and when) exactly when it is no longer 'proposed'.
CREATE TABLE IF NOT EXISTS event_candidate (
    id                  INTEGER PRIMARY KEY,
    note_id             TEXT NOT NULL REFERENCES note (note_id),
    event_type          TEXT NOT NULL,
    start_date          TEXT NOT NULL,
    end_date            TEXT NOT NULL,
    direction           TEXT NOT NULL,
    magnitude           TEXT NOT NULL,
    rationale           TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'proposed'
                        CHECK (status IN ('proposed', 'confirmed', 'edited', 'rejected')),
    decided_by          TEXT,
    decided_at          TEXT,
    interpreter_version TEXT NOT NULL,
    proposed_json       TEXT NOT NULL,
    CHECK ((status = 'proposed' AND decided_by IS NULL AND decided_at IS NULL)
           OR (status != 'proposed' AND decided_by IS NOT NULL AND decided_at IS NOT NULL))
);

-- Outside signals the forecast can use: type 'holiday' now, weather and events later.
CREATE TABLE IF NOT EXISTS context_signal (
    signal_date TEXT NOT NULL,
    type        TEXT NOT NULL,
    value       TEXT NOT NULL,
    source      TEXT NOT NULL,
    PRIMARY KEY (signal_date, type, value)
);

-- One row per pipeline run. forecast_source says which forecast produced the flags
-- ('model' or 'baseline'); forecast_reason says why. For a model run, model_version,
-- training_window and inputs record what the model was and what it learned from (NFR-6).
CREATE TABLE IF NOT EXISTS run (
    id              INTEGER PRIMARY KEY,
    as_of           TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    forecast_source TEXT NOT NULL,
    forecast_reason TEXT NOT NULL DEFAULT '',
    model_version   TEXT,
    training_window TEXT,
    inputs          TEXT,
    events_used     TEXT NOT NULL DEFAULT ''   -- ids of the confirmed events known at the as-of date
);

-- Expected daily demand per item for the days a run looked ahead. The baseline is always
-- stored; the percentile columns and model_version are filled when the model forecast
-- was used for the item.
CREATE TABLE IF NOT EXISTS forecast (
    run_id        INTEGER NOT NULL REFERENCES run (id),
    item_id       TEXT NOT NULL REFERENCES item (item_id),
    forecast_date TEXT NOT NULL,
    baseline_qty  REAL NOT NULL,
    p10_qty       REAL,
    p50_qty       REAL,
    p90_qty       REAL,
    model_version TEXT,
    PRIMARY KEY (run_id, item_id, forecast_date)
);

-- One row per backtest: model and baseline scored on the same item-days (NFR-8). The
-- metric columns are empty when no cutoff could be scored; the baseline is then used.
CREATE TABLE IF NOT EXISTS backtest (
    id                  INTEGER PRIMARY KEY,
    as_of               TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    cutoffs_scored      INTEGER NOT NULL,
    item_days           INTEGER NOT NULL,
    model_mae           REAL,
    baseline_mae        REAL,
    model_scaled_mae    REAL,
    baseline_scaled_mae REAL,
    interval_coverage   REAL,
    chosen_source       TEXT NOT NULL CHECK (chosen_source IN ('model', 'baseline')),
    reason              TEXT NOT NULL
);

-- One row per lot a run looked at, flagged or not, so the dashboard can show every lot with
-- stock. status says what the run could say about it: 'projected' (a projection was made),
-- 'suppressed' (projected, but the item's recent missing sales days suppress its flags),
-- 'beyond_horizon' (expires after the forecast horizon, so not evaluated yet), 'no_expiration'
-- (never flagged) or 'no_forecast' (too little history). Projections are tier 2; a lot that was
-- not projected has only its estimated stock. Written by the same run as the flags.
CREATE TABLE IF NOT EXISTS lot_projection (
    run_id                INTEGER NOT NULL REFERENCES run (id),
    line_id               TEXT NOT NULL REFERENCES lot (line_id),
    item_id               TEXT NOT NULL REFERENCES item (item_id),
    expiration_date       TEXT,
    days_to_expiration    INTEGER,
    estimated_stock       REAL NOT NULL,
    projected_unsold      REAL,
    projected_unsold_low  REAL,
    projected_unsold_high REAL,
    threshold             REAL,       -- the flag threshold for this lot, when it was projected
    status                TEXT NOT NULL CHECK (status IN
                          ('projected', 'suppressed', 'beyond_horizon', 'no_expiration', 'no_forecast')),
    flagged               INTEGER NOT NULL DEFAULT 0 CHECK (flagged IN (0, 1)),
    forecast_source       TEXT NOT NULL,
    PRIMARY KEY (run_id, line_id)
);

-- How much each confirmed event and holiday inside a run's horizon moves the model's forecast
-- (the median change across items, from asking the same model with and without it). A model
-- estimate, tier 2. effect_pct is empty when the model learned nothing about it (see note). A
-- baseline run stores none.
CREATE TABLE IF NOT EXISTS forecast_effect (
    run_id     INTEGER NOT NULL REFERENCES run (id),
    kind       TEXT NOT NULL CHECK (kind IN ('event', 'event_before', 'holiday')),
    ref        TEXT NOT NULL,
    label      TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date   TEXT NOT NULL,
    effect_pct REAL,
    items      INTEGER NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, kind, ref)
);

-- Everything here is a tier 2 projection, never an observed fact. The low and high
-- columns are empty for a flag made from the baseline forecast (a point forecast).
CREATE TABLE IF NOT EXISTS flag (
    id                    INTEGER PRIMARY KEY,
    run_id                INTEGER NOT NULL REFERENCES run (id),
    line_id               TEXT NOT NULL REFERENCES lot (line_id),
    days_to_expiration    INTEGER NOT NULL,
    estimated_stock       REAL NOT NULL,
    projected_unsold_low  REAL,
    projected_unsold      REAL NOT NULL,
    projected_unsold_high REAL,
    projected_unsold_no_events REAL,
    threshold             REAL NOT NULL,
    rank                  INTEGER NOT NULL,
    status                TEXT NOT NULL DEFAULT 'open'
                          CHECK (status IN ('open', 'reviewed', 'dismissed', 'expired')),
    tier                  INTEGER NOT NULL DEFAULT 2 CHECK (tier = 2),
    forecast_source       TEXT NOT NULL,
    data_labels           TEXT NOT NULL DEFAULT '',
    allocation_assumption TEXT NOT NULL,
    UNIQUE (run_id, line_id)
);

-- A manager's decision on a flagged lot. The status of a lot follows its latest decision
-- ('reviewed', 'dismissed', or 'reopened' meaning open again), whichever run the flag came from.
-- projected_unsold is what the flag said when the decision was made, so a later change is visible.
CREATE TABLE IF NOT EXISTS review (
    id               INTEGER PRIMARY KEY,
    line_id          TEXT NOT NULL REFERENCES lot (line_id),
    flag_id          INTEGER NOT NULL REFERENCES flag (id),
    reviewer         TEXT NOT NULL,
    decision         TEXT NOT NULL CHECK (decision IN ('reviewed', 'dismissed', 'reopened')),
    reason           TEXT NOT NULL DEFAULT '',
    projected_unsold REAL NOT NULL,
    decided_at       TEXT NOT NULL,
    CHECK (decision != 'dismissed' OR length(trim(reason)) > 0)
);

-- An action the manager took outside the system (an order reduced, say). It is only recorded:
-- nothing here places an order, rotates stock, discards or marks anything down.
CREATE TABLE IF NOT EXISTS flag_action (
    id          INTEGER PRIMARY KEY,
    line_id     TEXT NOT NULL REFERENCES lot (line_id),
    flag_id     INTEGER NOT NULL REFERENCES flag (id),
    kind        TEXT NOT NULL CHECK (kind IN ('order_reduced', 'rotation_tightened', 'stock_moved', 'other')),
    detail      TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

-- At most one refresh runs at a time. A row older than the timeout is a crashed run's leftover.
CREATE TABLE IF NOT EXISTS refresh_lock (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    started_at TEXT NOT NULL,
    started_by TEXT NOT NULL
);

-- Dashboard accounts (C8). Only the hash of a password is kept. An account is assigned to one
-- store and department; a user is never deleted, only made inactive, so the audit log still
-- names them.
CREATE TABLE IF NOT EXISTS app_user (
    username      TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('manager', 'staff')),
    store_id      TEXT NOT NULL,
    department    TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at    TEXT NOT NULL
);

-- Every sign-in, denial, review, confirmation and refresh. Append-only: the triggers refuse
-- any change or removal. username is what was typed, so a failed sign-in is recorded too.
CREATE TABLE IF NOT EXISTS audit_log (
    id       INTEGER PRIMARY KEY,
    at       TEXT NOT NULL,
    username TEXT NOT NULL,
    action   TEXT NOT NULL,
    target   TEXT NOT NULL DEFAULT '',
    detail   TEXT NOT NULL DEFAULT '',
    outcome  TEXT NOT NULL CHECK (outcome IN ('allowed', 'denied'))
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-- Weekly calibration (C6, FR-10). One row per completed week (Monday to Sunday) and item: what the
-- system projected would be left of the item's lots that expired that week (tier 2), against what
-- was scanned as discarded that week (tier 1). Item level only: a scan carries no lot. A week is
-- stored once, by the first run after it completes, and never recomputed.
-- Each calibrated week, even one with nothing to report, so it is never calibrated twice.
CREATE TABLE IF NOT EXISTS calibration_week (
    week_start TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calibration (
    week_start     TEXT NOT NULL,
    item_id        TEXT NOT NULL REFERENCES item (item_id),
    projected_qty  REAL,                -- NULL when no lot that expired that week was projected
    discarded_qty  REAL NOT NULL,
    variance       REAL,                -- discarded minus projected
    received_qty   REAL NOT NULL,
    over           INTEGER NOT NULL CHECK (over IN (0, 1)),
    lots_expired   INTEGER NOT NULL,
    lots_projected INTEGER NOT NULL,
    lead_days      INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (week_start, item_id)
);

-- The lots behind a calibration row, and which run's projection was used for each.
-- basis: 'projected', 'no_stock' (the run saw no stock left, so nothing was expected to be left),
-- 'not_projected' (the run had the lot but made no projection), 'no_run' (no run early enough).
CREATE TABLE IF NOT EXISTS calibration_lot (
    week_start       TEXT NOT NULL,
    item_id          TEXT NOT NULL,
    line_id          TEXT NOT NULL REFERENCES lot (line_id),
    expiration_date  TEXT NOT NULL,
    projected_unsold REAL,
    basis            TEXT NOT NULL CHECK (basis IN ('projected', 'no_stock', 'not_projected', 'no_run')),
    from_run_id      INTEGER REFERENCES run (id),
    PRIMARY KEY (week_start, line_id)
);

-- Items over their weekly discard threshold for pattern_weeks or more consecutive calibrated
-- weeks, rebuilt from the calibration rows after each new week. pattern_discard keeps the links
-- to the discard scans behind each pattern (NFR-3).
CREATE TABLE IF NOT EXISTS recurring_pattern (
    id              INTEGER PRIMARY KEY,
    item_id         TEXT NOT NULL REFERENCES item (item_id),
    first_week      TEXT NOT NULL,
    last_week       TEXT NOT NULL,
    weeks           INTEGER NOT NULL,
    total_discarded REAL NOT NULL,
    created_at      TEXT NOT NULL,
    UNIQUE (item_id, first_week)
);
CREATE TABLE IF NOT EXISTS pattern_discard (
    pattern_id INTEGER NOT NULL REFERENCES recurring_pattern (id),
    scan_id    TEXT NOT NULL REFERENCES discard (scan_id),
    PRIMARY KEY (pattern_id, scan_id)
);

-- The run log (K6, the report's run_log). One row per daily pipeline run or Refresh, and one per
-- stage. status: 'running' until it ends, then 'ok', 'failed' (a stage that later stages depend on
-- failed) or 'no_new_data' (no new sales arrived). run_id is the results it produced, if any.
CREATE TABLE IF NOT EXISTS pipeline_run (
    id           INTEGER PRIMARY KEY,
    origin       TEXT NOT NULL,                -- 'daily', 'refresh' or 'demo'
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    as_of        TEXT,
    status       TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed', 'no_new_data')),
    failed_stage TEXT,
    reason       TEXT NOT NULL DEFAULT '',
    run_id       INTEGER REFERENCES run (id)
);
CREATE TABLE IF NOT EXISTS pipeline_stage (
    pipeline_run_id INTEGER NOT NULL REFERENCES pipeline_run (id),
    stage           TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('ok', 'failed', 'not_run')),
    started_at      TEXT,
    finished_at     TEXT,
    seconds         REAL,
    detail          TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (pipeline_run_id, stage)
);

-- record_ref points at a source line or key and never holds the raw row, because a raw
-- discard row would carry an employee identifier.
CREATE TABLE IF NOT EXISTS exception (
    id             INTEGER PRIMARY KEY,
    type           TEXT NOT NULL,
    source_file_id INTEGER REFERENCES source_file (id),
    record_ref     TEXT NOT NULL,
    reason         TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at     TEXT NOT NULL,
    resolved_by     TEXT,
    resolved_at     TEXT,
    resolution_note TEXT
);
"""


def now_text():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def connect(db_path):
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize(connection):
    connection.executescript(SCHEMA)


def record_exception(connection, exception_type, record_ref, reason, source_file_id=None):
    connection.execute(
        "INSERT INTO exception (type, source_file_id, record_ref, reason, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (exception_type, source_file_id, record_ref, reason, now_text()))


def record_exception_once(connection, exception_type, record_ref, reason, source_file_id=None):
    """Like record_exception, but skips a type and record_ref already in the queue (open or
    resolved), so a daily re-run does not repeat itself. Returns True if a row was added."""
    already_raised = connection.execute(
        "SELECT 1 FROM exception WHERE type = ? AND record_ref = ?",
        (exception_type, record_ref)).fetchone()
    if already_raised:
        return False
    record_exception(connection, exception_type, record_ref, reason, source_file_id)
    return True
