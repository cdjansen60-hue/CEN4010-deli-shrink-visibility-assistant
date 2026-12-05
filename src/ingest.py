"""Ingestion and validation (C1): load the feed CSVs into the data store (C2).

A row-level error becomes an exception and the rest of the file still loads. A
file-level error (missing file, unreadable file, missing required column) rejects the
whole file. Employee identifiers are never stored. A missing sales day is recorded as a
data gap and never as a zero. Only the feed files are read, never truth/.

Usage:
    python -m src.ingest --feeds data/generated --db data/deli.db
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from src.db import (CONFLICT, FILE_ERROR, INVALID_ROW, MISSING_EXPIRATION, MISSING_SALES_DAY,
                    connect, initialize, now_text, record_exception, record_exception_once)


class RowError(Exception):
    """A row that cannot be stored. The message becomes the exception's reason."""


# ------------------------------------------------------------------ parsing
def parse_date(text, field):
    try:
        return dt.datetime.strptime(text.strip(), "%Y-%m-%d").date().isoformat()
    except (AttributeError, ValueError):
        raise RowError(f"{field} is not a valid YYYY-MM-DD date: {text!r}") from None


def parse_quantity(text, field, allow_zero):
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise RowError(f"{field} is not a number: {text!r}") from None
    if not math.isfinite(value):
        raise RowError(f"{field} is not a finite number: {text!r}")
    if value < 0 or (value == 0 and not allow_zero):
        needed = "zero or more" if allow_zero else "above zero"
        raise RowError(f"{field} must be {needed}: {text!r}")
    return value


def require_text(text, field):
    value = (text or "").strip()
    if not value:
        raise RowError(f"{field} is blank")
    return value


def require_known_item(text, known_items):
    item_id = require_text(text, "item_id")
    if item_id not in known_items:
        raise RowError(f"unknown item_id: {item_id}")
    return item_id


# One parser per feed. Each returns (column values, notes), where a note is an
# (exception type, reason) pair raised for a row that is still stored.
def parse_item(row, known_items):
    return dict(item_id=require_text(row["item_id"], "item_id"),
                description=require_text(row["description"], "description"),
                selling_unit=require_text(row["selling_unit"], "selling_unit")), []


def parse_lot(row, known_items):
    values = dict(line_id=require_text(row["line_id"], "line_id"),
                  item_id=require_known_item(row["item_id"], known_items),
                  received_qty=parse_quantity(row["received_qty"], "received_qty", allow_zero=False),
                  receipt_date=parse_date(row["delivery_date"], "delivery_date"))
    notes = []
    if (row["expiration_date"] or "").strip():
        values["expiration_date"] = parse_date(row["expiration_date"], "expiration_date")
    else:
        values["expiration_date"] = None
        notes.append((MISSING_EXPIRATION, "lot stored without an expiration date"))
    return values, notes


def parse_sale(row, known_items):
    return dict(item_id=require_known_item(row["item_id"], known_items),
                sale_date=parse_date(row["sale_date"], "sale_date"),
                qty_sold=parse_quantity(row["qty_sold"], "qty_sold", allow_zero=True)), []


NOTE_MAX_CHARS = 1000


def parse_note(row, known_items):
    text = require_text(row["note_text"], "note_text")
    if len(text) > NOTE_MAX_CHARS:
        raise RowError(f"note_text is longer than {NOTE_MAX_CHARS} characters")
    return dict(note_id=require_text(row["note_id"], "note_id"),
                note_date=parse_date(row["note_date"], "note_date"),
                note_text=text), []


def parse_discard(row, known_items):
    # employee_id is deliberately never stored.
    return dict(scan_id=require_text(row["scan_id"], "scan_id"),
                item_id=require_known_item(row["item_id"], known_items),
                discard_date=parse_date(row["discard_date"], "discard_date"),
                qty=parse_quantity(row["qty"], "qty", allow_zero=False)), []


@dataclass
class Feed:
    name: str
    filename: str
    table: str
    required_columns: list[str]
    key_columns: list[str]
    value_columns: list[str]
    parse_row: Callable
    optional: bool = False      # a missing file is normal (no notes today), not an error


FEEDS = [
    Feed("items", "items.csv", "item", ["item_id", "description", "selling_unit"],
         ["item_id"], ["description", "selling_unit"], parse_item),
    Feed("receiving", "receiving.csv", "lot",
         ["line_id", "item_id", "delivery_date", "received_qty", "expiration_date"],
         ["line_id"], ["item_id", "received_qty", "receipt_date", "expiration_date"], parse_lot),
    Feed("sales", "sales.csv", "sales_daily", ["item_id", "sale_date", "qty_sold"],
         ["item_id", "sale_date"], ["qty_sold"], parse_sale),
    Feed("discards", "discards.csv", "discard", ["scan_id", "item_id", "discard_date", "qty"],
         ["scan_id"], ["item_id", "discard_date", "qty"], parse_discard),
    Feed("notes", "notes.csv", "note", ["note_id", "note_date", "note_text"],
         ["note_id"], ["note_date", "note_text"], parse_note, optional=True),
]


# ------------------------------------------------------------------ loading
def register_source_file(connection, path, sha256, status):
    cursor = connection.execute(
        "INSERT INTO source_file (path, sha256, status, loaded_at) VALUES (?, ?, ?, ?)",
        (str(path), sha256, status, now_text()))
    return cursor.lastrowid


def reject_file(connection, path, sha256, reason):
    file_id = register_source_file(connection, path, sha256, "rejected")
    record_exception(connection, FILE_ERROR, path.name, reason, file_id)
    return dict(status="rejected", reason=reason)


def load_feed(connection, feed_dir, feed):
    """Load one feed file. Returns a summary dict (status, row counts, source_file_id)."""
    path = Path(feed_dir) / feed.filename
    with connection:
        if not path.is_file():
            if feed.optional:
                return dict(status="absent")
            return reject_file(connection, path, None, "file not found")
        raw = path.read_bytes()
        sha256 = hashlib.sha256(raw).hexdigest()
        already_loaded = connection.execute(
            "SELECT id FROM source_file WHERE sha256 = ? AND status = 'loaded'",
            (sha256,)).fetchone()
        if already_loaded:
            return dict(status="skipped", reason="identical file already loaded",
                        source_file_id=already_loaded[0])
        try:
            reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
            missing_columns = [name for name in feed.required_columns
                               if name not in (reader.fieldnames or [])]
        except UnicodeDecodeError:
            return reject_file(connection, path, sha256, "file is not valid UTF-8 text")
        if missing_columns:
            return reject_file(connection, path, sha256,
                               "missing required columns: " + ", ".join(missing_columns))

        file_id = register_source_file(connection, path, sha256, "loaded")
        known_items = {row[0] for row in connection.execute("SELECT item_id FROM item")}
        counts = dict(rows_read=0, rows_loaded=0, rows_rejected=0, rows_duplicate=0,
                      rows_conflict=0)
        for row in reader:
            counts["rows_read"] += 1
            record_ref = f"{path.name}:{reader.line_num}"
            try:
                values, notes = feed.parse_row(row, known_items)
            except RowError as error:
                counts["rows_rejected"] += 1
                record_exception(connection, INVALID_ROW, record_ref, str(error), file_id)
                continue
            outcome = store_row(connection, feed, values, file_id, record_ref)
            counts[outcome] += 1
            if outcome == "rows_loaded":
                for exception_type, reason in notes:
                    record_exception(connection, exception_type, record_ref, reason, file_id)
        connection.execute(
            "UPDATE source_file SET rows_read = :rows_read, rows_loaded = :rows_loaded, "
            "rows_rejected = :rows_rejected, rows_duplicate = :rows_duplicate, "
            "rows_conflict = :rows_conflict WHERE id = :id",
            dict(counts, id=file_id))
        return dict(status="loaded", source_file_id=file_id, **counts)


def store_row(connection, feed, values, file_id, record_ref):
    """Insert a row, or skip an identical one, or raise a conflict. Returns the count to bump."""
    key_where = " AND ".join(f"{column} = ?" for column in feed.key_columns)
    key_values = [values[column] for column in feed.key_columns]
    existing = connection.execute(
        f"SELECT {', '.join(feed.value_columns)} FROM {feed.table} WHERE {key_where}",
        key_values).fetchone()
    if existing is None:
        columns = feed.key_columns + feed.value_columns + ["source_file_id"]
        connection.execute(
            f"INSERT INTO {feed.table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            [values[column] for column in feed.key_columns + feed.value_columns] + [file_id])
        return "rows_loaded"
    if list(existing) == [values[column] for column in feed.value_columns]:
        return "rows_duplicate"  # same key, same values: re-loading is harmless
    key_text = "|".join(str(value) for value in key_values)
    record_exception(connection, CONFLICT, record_ref,
                     f"{feed.table} {key_text} already stored with different values; "
                     "original kept", file_id)
    return "rows_conflict"


# --------------------------------------------------------------- data gaps
def detect_gaps(connection, source_file_id=None):
    """Rebuild data_gap and raise one exception per new run of missing sales days.

    Each item's expected days run from its first sales date to the latest sales date
    anywhere in the data, so a short-history item is not blamed for weeks before it
    started and a missing final day is still caught. A missing first day cannot be seen.
    Returns the number of gap days.
    """
    connection.execute("DELETE FROM data_gap")
    last_day = connection.execute("SELECT MAX(sale_date) FROM sales_daily").fetchone()[0]
    if last_day is None:
        return 0
    last_date = dt.date.fromisoformat(last_day)
    gap_days = 0
    first_days = connection.execute(
        "SELECT item_id, MIN(sale_date) FROM sales_daily GROUP BY item_id").fetchall()
    for item_id, first_day in first_days:
        present = {row[0] for row in connection.execute(
            "SELECT sale_date FROM sales_daily WHERE item_id = ?", (item_id,))}
        day = dt.date.fromisoformat(first_day)
        run_start = None
        while day <= last_date + dt.timedelta(days=1):
            missing = day <= last_date and day.isoformat() not in present
            if missing:
                connection.execute("INSERT INTO data_gap (item_id, sale_date) VALUES (?, ?)",
                                   (item_id, day.isoformat()))
                gap_days += 1
                run_start = run_start or day
            elif run_start is not None:
                record_gap_run(connection, item_id, run_start, day - dt.timedelta(days=1),
                               source_file_id)
                run_start = None
            day += dt.timedelta(days=1)
    return gap_days


def record_gap_run(connection, item_id, first_day, last_day, source_file_id):
    run_length = (last_day - first_day).days + 1
    plural = "day" if run_length == 1 else "consecutive days"
    record_exception_once(connection, MISSING_SALES_DAY, f"{item_id}|{first_day}|{last_day}",
                          f"{run_length} {plural} of sales missing, {first_day} to {last_day}",
                          source_file_id)


# ------------------------------------------------------------------- entry
def load_all(feed_dir, db_path):
    """Load every feed in order (items first), then detect gaps. Returns a summary."""
    connection = connect(db_path)
    try:
        initialize(connection)
        summary = {feed.name: load_feed(connection, feed_dir, feed) for feed in FEEDS}
        with connection:
            summary["gap_days"] = detect_gaps(
                connection, summary["sales"].get("source_file_id"))
        summary["exceptions"] = dict(connection.execute(
            "SELECT type, COUNT(*) FROM exception WHERE status = 'open' GROUP BY type"))
        return summary
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--feeds", type=Path, default=Path("data/generated"))
    parser.add_argument("--db", type=Path, default=Path("data/deli.db"))
    args = parser.parse_args()
    print(json.dumps(load_all(args.feeds, args.db), indent=2))


if __name__ == "__main__":
    main()
