"""Stock estimate (C5, first part): replay each item's history to estimate stock per lot.

Each day, in this order: the day's receipts are added; sales are taken from the lots that
are still sellable, oldest expiration first; discards are taken from the oldest lot with
stock. A lot is sellable only on days before its expiration date, so what is left of it on
that date waits for its discard scan. A lot with no expiration date counts as stock but
comes last in every order. Sales and discards that the estimate cannot place go to the
exception queue and are not counted.

The replay reads only the data store, never truth/.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field, replace

from src.db import SALES_EXCEED_STOCK, UNMATCHED_DISCARD, record_exception_once

EPSILON = 1e-9


@dataclass
class LotStock:
    line_id: str
    item_id: str
    received_qty: float
    receipt_date: dt.date
    expiration_date: dt.date | None
    remaining: float

    def order_key(self):
        return (self.expiration_date or dt.date.max, self.receipt_date, self.line_id)

    def sellable_on(self, day):
        return self.expiration_date is None or self.expiration_date > day


@dataclass
class StockException:
    type: str
    record_ref: str
    reason: str


@dataclass
class ItemStock:
    item_id: str
    lots: list[LotStock]
    no_stock_days: set[dt.date]
    exceptions: list[StockException] = field(default_factory=list)

    def open_lots(self, as_of):
        """Lots that can still be sold on the as-of date, oldest expiration first."""
        return sorted((lot for lot in self.lots
                       if lot.sellable_on(as_of) and lot.remaining > EPSILON),
                      key=LotStock.order_key)


def take(lots, qty):
    """Take qty from the lots in the order given. Returns the quantity that did not fit."""
    for lot in lots:
        if qty <= EPSILON:
            break
        amount = min(qty, lot.remaining)
        lot.remaining -= amount
        qty -= amount
    return max(qty, 0.0)


def replay_item(item_id, lots, sales, discards, as_of):
    """Replay one item through the as-of date, except that day's sales: the projection starts with
    the as-of date's demand, so counting its sales here as well would count the day twice. In daily
    operation the as-of date has no sales yet; a run for a past date does, and used to lose a day of
    stock. Deliveries and discards on the as-of date are counted.

    lots: LotStock objects (their remaining quantity is ignored; the replay starts from the
    received quantity and works on copies). sales: {date: quantity sold}. discards: a list of
    (date, scan_id, quantity).
    """
    lots = [replace(lot, remaining=lot.received_qty) for lot in lots]
    receipts_by_day = defaultdict(list)
    for lot in lots:
        receipts_by_day[lot.receipt_date].append(lot)
    discards_by_day = defaultdict(list)
    for day, scan_id, qty in sorted(discards, key=lambda entry: (entry[0], entry[1])):
        discards_by_day[day].append((scan_id, qty))

    result = ItemStock(item_id, lots, set())
    first_days = [lot.receipt_date for lot in lots] + list(sales) + list(discards_by_day)
    if not first_days:
        return result
    held = []
    day = min(first_days)
    while day <= as_of:
        held.extend(receipts_by_day.get(day, []))
        sellable = sorted((lot for lot in held
                           if lot.sellable_on(day) and lot.remaining > EPSILON),
                          key=LotStock.order_key)
        if not sellable:
            result.no_stock_days.add(day)
        qty_sold = sales.get(day, 0) if day < as_of else 0      # not the as-of day's: see above
        if qty_sold > EPSILON:
            unplaced = take(sellable, qty_sold)
            if unplaced > EPSILON:
                result.exceptions.append(StockException(
                    SALES_EXCEED_STOCK, f"{item_id}|{day}",
                    f"{qty_sold:g} sold on {day} but only {qty_sold - unplaced:g} was "
                    "sellable; the rest is not counted"))
        for scan_id, qty in discards_by_day.get(day, []):
            with_stock = sorted((lot for lot in held if lot.remaining > EPSILON),
                                key=LotStock.order_key)
            unplaced = take(with_stock, qty)
            if unplaced > EPSILON:
                result.exceptions.append(StockException(
                    UNMATCHED_DISCARD, scan_id,
                    f"discard of {qty:g} on {day} for {item_id}: {unplaced:g} had no "
                    "stock to allocate to and is not counted"))
        held = [lot for lot in held if lot.remaining > EPSILON]
        day += dt.timedelta(days=1)
    return result


def as_of_date(connection):
    """The day after the last sales day, or None when no sales are loaded."""
    last_day = connection.execute("SELECT MAX(sale_date) FROM sales_daily").fetchone()[0]
    if last_day is None:
        return None
    return dt.date.fromisoformat(last_day) + dt.timedelta(days=1)


def replay_all(connection, as_of=None):
    """Replay every item in the data store. Returns {item_id: ItemStock}.

    Exceptions are written to the queue once each, so a daily re-run does not repeat them.
    """
    as_of = as_of or as_of_date(connection)
    if as_of is None:
        return {}
    lots, sales, discards = defaultdict(list), defaultdict(dict), defaultdict(list)
    for line_id, item_id, qty, receipt, expiration in connection.execute(
            "SELECT line_id, item_id, received_qty, receipt_date, expiration_date FROM lot"):
        lots[item_id].append(LotStock(
            line_id, item_id, qty, dt.date.fromisoformat(receipt),
            dt.date.fromisoformat(expiration) if expiration else None, qty))
    for item_id, sale_date, qty in connection.execute(
            "SELECT item_id, sale_date, qty_sold FROM sales_daily"):
        sales[item_id][dt.date.fromisoformat(sale_date)] = qty
    for scan_id, item_id, discard_date, qty in connection.execute(
            "SELECT scan_id, item_id, discard_date, qty FROM discard"):
        discards[item_id].append((dt.date.fromisoformat(discard_date), scan_id, qty))

    stock = {}
    with connection:
        for (item_id,) in connection.execute("SELECT item_id FROM item ORDER BY item_id").fetchall():
            stock[item_id] = replay_item(item_id, lots[item_id], sales[item_id],
                                         discards[item_id], as_of)
            for exception in stock[item_id].exceptions:
                record_exception_once(connection, exception.type, exception.record_ref,
                                      exception.reason)
    return stock
