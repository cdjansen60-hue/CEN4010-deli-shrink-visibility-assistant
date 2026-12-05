"""Weekly calibration and recurring patterns (C6, report FR-10, E8).

For each completed week (Monday to Sunday) and item: the projected unsold quantity of the item's
lots that expired that week, against what was scanned as discarded that week. The comparison is
at item level only, because a discard scan carries no lot or expiration date, so no discard is ever
tied to a lot.

A lot's projection is the one the manager was shown `calibration_lead_days` before it expired: the
latest stored run on or before that day (design draft step 7, D1 and D2). Nothing is recomputed.
That run either projected the lot, saw no stock left in it (so nothing was expected to be left),
had it but made no projection (beyond the horizon, no forecast), or does not exist.

An item-week is "over" when the item discarded at least the larger of flag_min_units and
pattern_fraction of what it received that week; pattern_weeks consecutive over weeks are a
recurring pattern, linked to its discard scans (NFR-3). Damage and expiry discards are counted
together, since the scan records no reason (D7).

Weeks are calibrated once, at the end of the first run after they complete, starting from the first
full week after the earliest stored run, and never recomputed (D4).
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

from src.db import now_text

ONE_WEEK = dt.timedelta(days=7)


def week_start(day):
    return day - dt.timedelta(days=day.weekday())


def _date(text):
    return dt.date.fromisoformat(text)


def weeks_to_calibrate(connection, as_of):
    """The Mondays of the completed weeks not yet calibrated, oldest first."""
    first_run = connection.execute("SELECT MIN(as_of) FROM run").fetchone()[0]
    if first_run is None:
        return []
    first = _date(first_run)
    start = first if first.weekday() == 0 else week_start(first) + ONE_WEEK
    stored = connection.execute("SELECT MAX(week_start) FROM calibration_week").fetchone()[0]
    if stored is not None:
        start = max(start, _date(stored) + ONE_WEEK)
    weeks = []
    while start + dt.timedelta(days=6) < as_of:
        weeks.append(start)
        start += ONE_WEEK
    return weeks


def lot_projection_at(connection, line_id, receipt_date, by_day):
    """(projected unsold or None, basis, run id) for a lot, from the latest run on or before by_day."""
    run = connection.execute("SELECT id, as_of FROM run WHERE as_of <= ? ORDER BY as_of DESC, id DESC "
                             "LIMIT 1", (by_day.isoformat(),)).fetchone()
    if run is None:
        return None, "no_run", None
    row = connection.execute("SELECT projected_unsold FROM lot_projection WHERE run_id = ? AND line_id = ?",
                             (run[0], line_id)).fetchone()
    if row is None:
        if receipt_date <= _date(run[1]):
            return 0.0, "no_stock", run[0]           # the run saw the lot with nothing left
        return None, "not_projected", run[0]         # received after that run
    if row[0] is None:
        return None, "not_projected", run[0]
    return row[0], "projected", run[0]


def calibrate_week(connection, monday, config):
    """Store the calibration rows of one completed week. Returns how many items it covers."""
    sunday = monday + dt.timedelta(days=6)
    span = (monday.isoformat(), sunday.isoformat())
    discarded = defaultdict(float)
    for item_id, qty in connection.execute(
            "SELECT item_id, SUM(qty) FROM discard WHERE discard_date BETWEEN ? AND ? GROUP BY item_id", span):
        discarded[item_id] = qty
    received = defaultdict(float)
    for item_id, qty in connection.execute(
            "SELECT item_id, SUM(received_qty) FROM lot WHERE receipt_date BETWEEN ? AND ? "
            "GROUP BY item_id", span):
        received[item_id] = qty
    lots = defaultdict(list)
    for line_id, item_id, receipt, expiration in connection.execute(
            "SELECT line_id, item_id, receipt_date, expiration_date FROM lot "
            "WHERE expiration_date BETWEEN ? AND ? ORDER BY expiration_date, line_id", span):
        expires = _date(expiration)
        unsold, basis, run_id = lot_projection_at(
            connection, line_id, _date(receipt), expires - dt.timedelta(days=config.calibration_lead_days))
        lots[item_id].append((line_id, expiration, unsold, basis, run_id))
    items = sorted(set(discarded) | set(lots))
    created = now_text()
    connection.execute("INSERT INTO calibration_week (week_start, created_at) VALUES (?, ?)",
                       (monday.isoformat(), created))
    for item_id in items:
        item_lots = lots.get(item_id, [])
        counted = [lot for lot in item_lots if lot[2] is not None]
        projected = sum(lot[2] for lot in counted) if counted else None
        threshold = max(config.flag_min_units, config.pattern_fraction * received[item_id])
        over = discarded[item_id] >= threshold - 1e-9           # threshold is at least one unit
        connection.execute(
            "INSERT INTO calibration (week_start, item_id, projected_qty, discarded_qty, variance, "
            "received_qty, over, lots_expired, lots_projected, lead_days, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (monday.isoformat(), item_id, projected, discarded[item_id],
             None if projected is None else discarded[item_id] - projected, received[item_id],
             int(over), len(item_lots), len(counted), config.calibration_lead_days, created))
        connection.executemany(
            "INSERT INTO calibration_lot (week_start, item_id, line_id, expiration_date, "
            "projected_unsold, basis, from_run_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(monday.isoformat(), item_id, *lot) for lot in item_lots])
    return len(items)


def rebuild_patterns(connection, config):
    """Recompute the recurring patterns from the stored calibration weeks."""
    connection.execute("DELETE FROM pattern_discard")
    connection.execute("DELETE FROM recurring_pattern")
    all_weeks = [_date(w) for (w,) in connection.execute(
        "SELECT week_start FROM calibration_week ORDER BY week_start")]
    over = defaultdict(set)
    for item_id, week in connection.execute("SELECT item_id, week_start FROM calibration WHERE over = 1"):
        over[item_id].add(_date(week))
    created = now_text()
    for item_id in sorted(over):
        streak = []
        for week in all_weeks + [None]:
            if week is not None and week in over[item_id]:     # calibrated weeks are contiguous
                streak.append(week)
                continue
            if len(streak) >= config.pattern_weeks:
                _store_pattern(connection, item_id, streak, created)
            streak = [week] if week is not None and week in over[item_id] else []


def _store_pattern(connection, item_id, weeks, created):
    first, last = weeks[0], weeks[-1] + dt.timedelta(days=6)
    scans = connection.execute(
        "SELECT scan_id, qty FROM discard WHERE item_id = ? AND discard_date BETWEEN ? AND ? "
        "ORDER BY discard_date, scan_id", (item_id, first.isoformat(), last.isoformat())).fetchall()
    pattern_id = connection.execute(
        "INSERT INTO recurring_pattern (item_id, first_week, last_week, weeks, total_discarded, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (item_id, first.isoformat(), weeks[-1].isoformat(), len(weeks), sum(q for _, q in scans),
         created)).lastrowid
    connection.executemany("INSERT INTO pattern_discard (pattern_id, scan_id) VALUES (?, ?)",
                           [(pattern_id, scan_id) for scan_id, _ in scans])


def calibrate(connection, as_of, config):
    """Calibrate every completed week not yet stored, then rebuild the patterns. Returns the Mondays
    of the weeks added. One transaction: a failure leaves nothing half-written."""
    weeks = weeks_to_calibrate(connection, as_of)
    if not weeks:
        return []
    with connection:
        for monday in weeks:
            calibrate_week(connection, monday, config)
        rebuild_patterns(connection, config)
    return weeks
