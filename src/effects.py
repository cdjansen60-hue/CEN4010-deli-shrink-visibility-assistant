"""How much each confirmed event and each holiday moves the model's forecast (design draft D10).

The trained model forecasts an item's ordinary demand times a multiplier it learned from the
weekday, the holiday and the event. To see what one event does, the run asks the same model for
the same days twice, once as it is and once with that one event (or holiday) taken out, and
reports the median change across items. This is the model's estimate of what it learned from
comparable past events, not a measured fact, and the dashboard says so (tier 2).

Nothing here is stored between runs except the answers, in the forecast_effect table.
"""
from __future__ import annotations

import datetime as dt
import statistics
from dataclasses import dataclass

from src.forecast import event_categories, without_events, without_holidays

ONE_DAY = dt.timedelta(days=1)
EPSILON = 1e-9
EVENT_LABELS = {"home_game": "Home game", "festival": "Festival",
                "severe_weather": "Severe weather", "promotion": "Promotion"}

NOT_LEARNED = ("not learned: too little history, so these days are forecast as ordinary days")


@dataclass(frozen=True)
class Effect:
    kind: str                    # 'event', 'event_before' (the day before it starts) or 'holiday'
    ref: str                     # the candidate id, or the holiday's date
    label: str
    start_date: dt.date
    end_date: dt.date
    effect_pct: float | None     # None when the model learned nothing about it
    items: int                   # how many items the percentage is the median of
    note: str = ""


def _p50_totals(model, inputs, item_ids, days, known_through):
    totals = {}
    for item_id in item_ids:
        predictions = model.predict(item_id, days, inputs, known_through=known_through)
        if predictions is not None:
            totals[item_id] = sum(p50 for _, p50, _ in predictions)
    return totals


def percent_change(model, real_inputs, other_inputs, item_ids, days, known_through):
    """(median percent change of the 50th percentile demand over `days`, how many items) from
    `other_inputs` to `real_inputs`; (None, 0) when nothing can be compared."""
    real = _p50_totals(model, real_inputs, item_ids, days, known_through)
    other = _p50_totals(model, other_inputs, item_ids, days, known_through)
    ratios = [real[item] / other[item] - 1 for item in real if other.get(item, 0) > EPSILON]
    if not ratios:
        return None, 0
    return round(statistics.median(ratios) * 100, 1), len(ratios)


def _holiday_label(category):
    if category.startswith("before:"):
        return f"{category[len('before:'):]}, day before"
    if category.startswith("after:"):
        return f"{category[len('after:'):]}, day after"
    return category


def compute_effects(model, inputs, item_ids, as_of, config):
    """One Effect per confirmed event (and day before it) and per holiday day in the window from
    the as-of date through the horizon cap. Only events confirmed by the as-of date count."""
    window = [as_of + dt.timedelta(days=offset) for offset in range(config.horizon_cap_days)]
    in_window = set(window)
    known = sorted((event for event in inputs.events if event.decided_on <= as_of),
                   key=lambda event: (event.start_date, event.candidate_id))
    categories = event_categories(known, as_of)
    effects = []
    for event in known:
        name = f"{event.event_type}:{event.direction}:{event.magnitude}"
        label = EVENT_LABELS.get(event.event_type, event.event_type)
        counterfactual = without_events(inputs, {event.candidate_id})
        own_days = [day for day in window if event.start_date <= day <= event.end_date]
        if own_days:
            effects.append(_event_effect(model, inputs, counterfactual, item_ids, own_days, as_of,
                                         "event", event, label, name in model.event_codes))
        before = event.start_date - ONE_DAY
        if before in in_window and categories.get(before) == f"before:{name}":
            effects.append(_event_effect(model, inputs, counterfactual, item_ids, [before], as_of,
                                         "event_before", event, f"{label}, day before",
                                         f"before:{name}" in model.event_codes))
    for day in window:
        category = inputs.context_on(day)
        if category == "none":
            continue
        pct, count = percent_change(model, inputs, without_holidays(inputs, {day}), item_ids,
                                    [day], as_of)
        learned = category in model.categories
        effects.append(Effect("holiday", day.isoformat(), _holiday_label(category), day, day,
                              pct if learned else None, count if learned else 0,
                              "" if learned else NOT_LEARNED))
    return effects


def _event_effect(model, inputs, counterfactual, item_ids, days, as_of, kind, event, label,
                  learned):
    if not learned:
        return Effect(kind, str(event.candidate_id), label, days[0], days[-1], None, 0, NOT_LEARNED)
    pct, count = percent_change(model, inputs, counterfactual, item_ids, days, as_of)
    note = ""
    if pct is not None and ((event.direction == "higher" and pct < 0)
                            or (event.direction == "lower" and pct > 0)):
        note = f"the model learned the opposite of the direction entered ({event.direction})"
    return Effect(kind, str(event.candidate_id), label, days[0], days[-1], pct, count, note)
