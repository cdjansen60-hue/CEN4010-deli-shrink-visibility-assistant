"""Baseline forecast: the trailing same-weekday mean, the comparison forecast of NFR-8.

Expected demand for a weekday is the mean of the item's last N sales values on that weekday
(N is baseline_weeks). A day is skipped, never counted as zero, when it has no sales row (a
data gap) or when the stock estimate says the item had nothing to sell that morning. The
search goes back past skipped days until it has N values.

Flags are suppressed when a run of consecutive missing days falls inside the last N weeks.
An item with too little history gets no forecast and an exception for the dashboard.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field

from src.db import INSUFFICIENT_HISTORY, record_exception_once

ONE_DAY = dt.timedelta(days=1)


@dataclass
class Baseline:
    item_id: str
    status: str                        # "ok" or "insufficient_history"
    reason: str = ""
    expected_by_weekday: dict = field(default_factory=dict)   # Monday = 0 .. Sunday = 6
    labels: list = field(default_factory=list)
    suppress_flags: bool = False

    def demand_on(self, day):
        return self.expected_by_weekday[day.weekday()]

    @property
    def can_flag(self):
        return self.status == "ok" and not self.suppress_flags


def longest_run(days):
    """Length of the longest run of consecutive dates in a set of dates."""
    longest = 0
    for day in days:
        if day - ONE_DAY not in days:
            length = 1
            while day + length * ONE_DAY in days:
                length += 1
            longest = max(longest, length)
    return longest


def baseline_item(item_id, sales, no_stock_days, gap_days, as_of, config):
    """sales: {date: quantity}. no_stock_days and gap_days: sets of dates. Only sales before the
    as-of date count; a run for a past date has later sales loaded, which it must not see."""
    sales = {day: qty for day, qty in sales.items() if day < as_of}
    if not sales:
        return Baseline(item_id, "insufficient_history", f"no sales history before {as_of}")
    first_day = min(sales)
    history_days = (as_of - first_day).days
    if history_days < config.min_history_weeks * 7:
        return Baseline(item_id, "insufficient_history",
                        f"{history_days} days of history, at least "
                        f"{config.min_history_weeks * 7} needed")

    values = {weekday: [] for weekday in range(7)}
    day = as_of - ONE_DAY
    while day >= first_day and any(len(found) < config.baseline_weeks
                                   for found in values.values()):
        found = values[day.weekday()]
        if len(found) < config.baseline_weeks and day in sales and day not in no_stock_days:
            found.append(sales[day])
        day -= ONE_DAY
    if any(not found for found in values.values()):
        return Baseline(item_id, "insufficient_history",
                        "no usable sales value for at least one weekday")

    window_start = as_of - dt.timedelta(days=config.baseline_weeks * 7)
    gaps_in_window = {gap for gap in gap_days if window_start <= gap < as_of}
    suppress = longest_run(gaps_in_window) >= config.gap_suppress_days
    labels = []
    if suppress:
        labels.append(f"{config.gap_suppress_days} or more consecutive sales days missing "
                      f"in the last {config.baseline_weeks} weeks")
    elif gaps_in_window:
        labels.append(f"{len(gaps_in_window)} missing sales day(s) skipped in the last "
                      f"{config.baseline_weeks} weeks")
    return Baseline(item_id, "ok",
                    expected_by_weekday={weekday: sum(found) / len(found)
                                         for weekday, found in values.items()},
                    labels=labels, suppress_flags=suppress)


def baseline_all(connection, stock, as_of, config):
    """Baseline for every item in `stock` (the output of replay_all). Returns {item_id: Baseline}.

    An item with too little history gets one open insufficient_history exception, which is
    resolved once the item has a forecast.
    """
    sales, gaps = defaultdict(dict), defaultdict(set)
    for item_id, sale_date, qty in connection.execute(
            "SELECT item_id, sale_date, qty_sold FROM sales_daily"):
        sales[item_id][dt.date.fromisoformat(sale_date)] = qty
    for item_id, gap_date in connection.execute("SELECT item_id, sale_date FROM data_gap"):
        gaps[item_id].add(dt.date.fromisoformat(gap_date))

    results = {}
    with connection:
        for item_id, item_stock in stock.items():
            result = baseline_item(item_id, sales[item_id], item_stock.no_stock_days,
                                   gaps[item_id], as_of, config)
            results[item_id] = result
            if result.status == "ok":
                connection.execute(
                    "UPDATE exception SET status = 'resolved' "
                    "WHERE type = ? AND record_ref = ? AND status = 'open'",
                    (INSUFFICIENT_HISTORY, item_id))
            else:
                record_exception_once(connection, INSUFFICIENT_HISTORY, item_id, result.reason)
    return results
