"""Context signals (holidays): written to the data store, then read back for the forecast.

Holidays come from the public `holidays` package (US federal holidays, on the day itself,
not the weekday it is observed). The forecast sees each date as one category: `none`, the
holiday's name, `before:<name>` for the day before it, or `after:<name>` for the day after.
"""
from __future__ import annotations

import datetime as dt

import holidays

HOLIDAY = "holiday"
SOURCE = "holidays package (US federal)"
ONE_DAY = dt.timedelta(days=1)


def ensure_holidays(connection, first_day, last_day):
    """Store the holidays from the day before first_day to the day after last_day.
    Safe to repeat: a signal already stored is kept."""
    first, last = first_day - ONE_DAY, last_day + ONE_DAY
    calendar = holidays.US(years=range(first.year, last.year + 1), observed=False)
    with connection:
        connection.executemany(
            "INSERT OR IGNORE INTO context_signal (signal_date, type, value, source) "
            "VALUES (?, ?, ?, ?)",
            [(day.isoformat(), HOLIDAY, name, SOURCE)
             for day, name in sorted(calendar.items()) if first <= day <= last])


def holiday_coverage(connection, first_day, last_day):
    """True if every calendar year from first_day to last_day has at least one holiday
    stored, so the forecast can tell 'no holiday today' from 'holidays not loaded'."""
    for year in range(first_day.year, last_day.year + 1):
        found = connection.execute(
            "SELECT 1 FROM context_signal WHERE type = ? AND signal_date BETWEEN ? AND ?",
            (HOLIDAY, f"{year}-01-01", f"{year}-12-31")).fetchone()
        if not found:
            return False
    return True


def holiday_contexts(connection, first_day, last_day):
    """{date: category} for every day from first_day to last_day, read from the store."""
    names = {}
    for signal_date, value in connection.execute(
            "SELECT signal_date, value FROM context_signal WHERE type = ? "
            "AND signal_date BETWEEN ? AND ? ORDER BY signal_date, value",
            (HOLIDAY, (first_day - ONE_DAY).isoformat(), (last_day + ONE_DAY).isoformat())):
        names.setdefault(dt.date.fromisoformat(signal_date), value)
    contexts = {}
    day = first_day
    while day <= last_day:
        contexts[day] = category(day, names)
        day += ONE_DAY
    return contexts


def category(day, names):
    if day in names:
        return names[day]
    if day + ONE_DAY in names:
        return f"before:{names[day + ONE_DAY]}"
    if day - ONE_DAY in names:
        return f"after:{names[day - ONE_DAY]}"
    return "none"
