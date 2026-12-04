"""Model forecast (C4): one global gradient-boosted model with quantile loss.

Each item has an ordinary expectation for every weekday: its level (the mean of its valid
sales over the last level_weeks before the cutoff) times its weekday ratio (from days with
no holiday). The model predicts the multiplier on that expectation from the weekday and a
holiday category. A holiday lift is then about the same for every item, which is what lets
one model pool all items to learn it. Three fits give the 10th, 50th and 90th percentiles of
the multiplier, which are sorted so they never cross.

The model for an as-of date is trained on all data before the most recent Monday on or
before that date. It is a pure function of that cutoff, the data and the settings, so a
re-run gives the same forecast and no model file is stored.

A valid day is a day with a sales row on which the stock estimate says the item had stock.
Gaps and no-stock days are never training rows, the same rule as the baseline.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from src.context import ensure_holidays, holiday_contexts, holiday_coverage

QUANTILES = (0.1, 0.5, 0.9)
MODEL_NAME = "hgb-q10-50-90"
FEATURE_NAMES = ("weekday", "holiday_context")
ONE_DAY = dt.timedelta(days=1)


class ModelUnavailable(Exception):
    """The model cannot be trained or used; the run falls back to the baseline."""


def training_cutoff(as_of):
    """The most recent Monday on or before the as-of date. Training uses data before it."""
    return as_of - dt.timedelta(days=as_of.weekday())


@dataclass
class ForecastInputs:
    sales: dict                          # {item_id: {date: quantity}}
    no_stock_days: dict                  # {item_id: set of dates}
    contexts: dict                       # {date: holiday category}
    context_available: bool = True

    def context_on(self, day):
        return self.contexts.get(day, "none")

    def valid_days(self, item_id, before):
        """[(date, quantity)] before the given date on which the item had stock."""
        skipped = self.no_stock_days.get(item_id, ())
        return [(day, qty) for day, qty in sorted(self.sales.get(item_id, {}).items())
                if day < before and day not in skipped]


@dataclass
class ItemParams:
    level: float
    weekday_ratio: dict                  # Monday = 0 .. Sunday = 6


def item_params(inputs, item_id, cutoff, config):
    """The item's level and weekday ratios, or None if it has too little usable history."""
    history = inputs.sales.get(item_id, {})
    first_day = min((day for day in history if day < cutoff), default=None)
    if first_day is None or (cutoff - first_day).days < config.min_history_weeks * 7:
        return None
    valid = inputs.valid_days(item_id, cutoff)
    level_start = cutoff - dt.timedelta(days=config.level_weeks * 7)
    recent = [qty for day, qty in valid if day >= level_start]
    if not recent or sum(recent) <= 0:
        return None
    level = sum(recent) / len(recent)
    by_weekday = defaultdict(list)
    for day, qty in valid:
        if inputs.context_on(day) == "none":              # holidays would blur the weekday
            by_weekday[day.weekday()].append(qty)
    ratios = {weekday: (sum(by_weekday[weekday]) / len(by_weekday[weekday]) / level
                        if by_weekday[weekday] else 1.0)
              for weekday in range(7)}
    return ItemParams(level, ratios)


@dataclass
class TrainedModel:
    cutoff: dt.date
    first_day: dt.date
    models: dict                         # quantile -> fitted regressor
    categories: dict                     # holiday category -> integer code
    params: dict                         # item_id -> ItemParams
    n_rows: int
    context_available: bool = True

    @property
    def version(self):
        return f"{MODEL_NAME}@{self.cutoff.isoformat()}"

    @property
    def training_window(self):
        return f"{self.first_day.isoformat()}..{(self.cutoff - ONE_DAY).isoformat()}"

    @property
    def inputs_description(self):
        return (f"{self.n_rows} item-days, {len(self.params)} items, features: "
                + ", ".join(FEATURE_NAMES))

    def predict(self, item_id, days, inputs):
        """[(p10, p50, p90)] per day, or None if the item has no usable history."""
        params = self.params.get(item_id)
        if params is None:
            return None
        features = np.array([[day.weekday(), self.categories.get(inputs.context_on(day), -1)]
                             for day in days], dtype=float)
        multipliers = np.sort(
            np.column_stack([self.models[q].predict(features) for q in QUANTILES]), axis=1)
        expected = [params.level * params.weekday_ratio[day.weekday()] for day in days]
        return [tuple(float(max(value, 0.0)) * usual for value in row)
                for row, usual in zip(multipliers, expected)]


def train_model(inputs, cutoff, config):
    """Train the three quantile models on everything before the cutoff."""
    params, rows, targets, contexts = {}, [], [], []
    first_day = None
    for item_id in sorted(inputs.sales):
        found = item_params(inputs, item_id, cutoff, config)
        if found is None:
            continue
        params[item_id] = found
        for day, qty in inputs.valid_days(item_id, cutoff):
            usual = found.level * found.weekday_ratio[day.weekday()]
            if usual <= 0:
                continue                         # the item never sells on this weekday
            rows.append((day.weekday(),))
            contexts.append(inputs.context_on(day))
            targets.append(qty / usual)
            first_day = day if first_day is None else min(first_day, day)
    if not rows:
        raise ModelUnavailable("no item has enough usable history to train on")
    if (cutoff - first_day).days < config.min_training_weeks * 7:
        raise ModelUnavailable(f"{(cutoff - first_day).days} days of history before the "
                               f"cutoff, at least {config.min_training_weeks * 7} needed")

    categories = {name: code for code, name in enumerate(sorted(set(contexts)))}
    features = np.array([(*row, categories[name]) for row, name in zip(rows, contexts)],
                        dtype=float)
    models = {}
    for quantile in QUANTILES:
        models[quantile] = HistGradientBoostingRegressor(
            loss="quantile", quantile=quantile, max_iter=config.model_max_iterations,
            categorical_features=[1], early_stopping=False,
            random_state=config.random_seed).fit(features, np.array(targets))
    return TrainedModel(cutoff, first_day, models, categories, params, len(rows),
                        inputs.context_available)


def load_inputs(connection, stock, as_of, config):
    """Gather the forecast inputs from the data store: sales, the replay's no-stock days,
    and holiday categories from the first sales day to the end of the horizon."""
    sales = defaultdict(dict)
    for item_id, sale_date, qty in connection.execute(
            "SELECT item_id, sale_date, qty_sold FROM sales_daily"):
        sales[item_id][dt.date.fromisoformat(sale_date)] = qty
    if not sales:
        return ForecastInputs({}, {}, {}, context_available=False)
    first_day = min(min(item_sales) for item_sales in sales.values())
    last_day = as_of + dt.timedelta(days=config.horizon_cap_days)
    ensure_holidays(connection, first_day, last_day)
    return ForecastInputs(
        dict(sales),
        {item_id: item_stock.no_stock_days for item_id, item_stock in stock.items()},
        holiday_contexts(connection, first_day, last_day),
        holiday_coverage(connection, first_day, last_day))
