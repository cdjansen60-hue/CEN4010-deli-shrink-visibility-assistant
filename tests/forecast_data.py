"""Synthetic sales for the forecast and backtest tests: demand = base x weekday multiplier
(skewed per item) x holiday lift x event lift, with optional noise."""
import datetime as dt

import numpy as np

from src.context import category
from src.forecast import ForecastInputs
from src.notes import ConfirmedEvent

START = dt.date(2026, 6, 1)                         # a Monday
WEEKDAY = [0.85, 0.85, 0.90, 0.95, 1.20, 1.35, 0.90]
HOLIDAYS = {START + dt.timedelta(days=n): "Thanksgiving Day" for n in (17, 38, 59)}  # Thursdays
LIFT = {"Thanksgiving Day": 1.5, "before": 1.15, "after": 0.7}
EVENT_LIFT = 1.25                                   # a home game: its dates and the day before


def day(n):
    return START + dt.timedelta(days=n)


def lift_on(date, holidays=HOLIDAYS):
    name = category(date, holidays)
    if name == "Thanksgiving Day":
        return LIFT[name]
    return {"before": LIFT["before"], "after": LIFT["after"]}.get(name.split(":")[0], 1.0)


def make_event(candidate_id, start, end=None, decided_on=None, kind="home_game"):
    """A confirmed event, `start` and `end` as day numbers. By default it was decided two days
    before it starts."""
    decided = start - 2 if decided_on is None else decided_on
    return ConfirmedEvent(candidate_id, f"N{candidate_id}", kind, day(start), day(end or start),
                          "higher", "moderate", day(decided), False)


def event_lift_on(date, events):
    """EVENT_LIFT on an event's dates and on the day before it starts. Every event in the list
    is real, whether or not the forecast is allowed to know about it yet."""
    for event in events:
        if event.start_date - dt.timedelta(days=1) <= date <= event.end_date:
            return EVENT_LIFT
    return 1.0


def make_inputs(items, weeks=12, noise=0.0, seed=1, extra_days=14, holidays=HOLIDAYS, events=()):
    """items: {item_id: (base, skew)}. Demand = base x weekday multiplier (skewed) x holiday lift
    x event lift, with optional noise. Sales run `weeks` full weeks plus `extra_days` after them.
    `holidays` is {date: name}; every holiday is lifted as "Thanksgiving Day" is (1.5, with 1.15
    before and 0.7 after). `events` are ConfirmedEvent objects (see make_event): demand is lifted
    by EVENT_LIFT on their dates and the day before, and they are handed to the forecast."""
    rng = np.random.default_rng(seed)
    sales = {}
    for item_id, (base, skew) in items.items():
        sales[item_id] = {}
        for n in range(weeks * 7 + extra_days):
            multiplier = 1 + skew * (WEEKDAY[day(n).weekday()] - 1)
            value = (base * multiplier * lift_on(day(n), holidays)
                     * event_lift_on(day(n), events) * (1 + rng.normal(0, noise)))
            sales[item_id][day(n)] = max(value, 0.0)
    contexts = {day(n): category(day(n), holidays) for n in range(-1, weeks * 7 + extra_days + 20)}
    return ForecastInputs(sales, {}, contexts, events=list(events))


# Twelve items, as the model pools items to learn: with only a few items a holiday has too few
# rows (the model needs at least 20 item-days in a leaf) to be learned at all.
ITEMS = {f"{kind}{i}": (base, skew)
         for kind, skew, bases in (("F", 0.0, (5, 8, 12, 3)), ("S", 1.0, (20, 15, 30, 10)),
                                   ("K", 1.5, (100, 60, 40, 80)))
         for i, base in enumerate(bases)}
CUTOFF = day(84)                                    # a Monday, after 12 full weeks


def true_value(item_id, n):
    base, skew = ITEMS[item_id]
    return base * (1 + skew * (WEEKDAY[day(n).weekday()] - 1)) * lift_on(day(n))
