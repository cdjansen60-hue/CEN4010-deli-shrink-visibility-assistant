"""Backtest (E4, NFR-8): score the model and the baseline on the same past item-days, and
choose which forecast the run uses.

Rolling origin, weekly: for each of the last backtest_weeks weekly cutoffs (Mondays, starting
one week before the current training cutoff), train on everything before the cutoff, forecast
the next horizon_cap_days days, and compare with what was sold. An item-day is scored only if
both forecasts exist for it and it was a valid day (a sales row, and stock on hand). The
decision uses overall mean absolute error, as NFR-8 words it; the error divided by the item's
level and the coverage of the 10th-to-90th interval are reported beside it.

Usage:
    python -m src.backtest --db data/deli.db
"""
from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass

from src.baseline import baseline_item
from src.db import connect, initialize, now_text
from src.forecast import ModelUnavailable, load_inputs, train_model, training_cutoff
from src.pipeline_config import load_config
from src.stock import as_of_date, replay_all

ONE_DAY = dt.timedelta(days=1)
MAX_AGE_DAYS = 7                      # the backtest is weekly, so a result this old is reused


@dataclass
class BacktestResult:
    as_of: dt.date
    cutoffs_scored: int
    item_days: int
    model_mae: float | None
    baseline_mae: float | None
    model_scaled_mae: float | None
    baseline_scaled_mae: float | None
    interval_coverage: float | None
    chosen_source: str                 # "model" or "baseline"
    reason: str


@dataclass
class ScoredRow:
    item_id: str
    day: dt.date
    actual: float
    p10: float
    p50: float
    p90: float
    baseline: float
    level: float


def backtest_cutoffs(as_of, config):
    """Weekly cutoffs, newest first, starting one week before the current training cutoff."""
    current = training_cutoff(as_of)
    return [current - dt.timedelta(days=7 * week) for week in range(1, config.backtest_weeks + 1)]


def scored_rows(inputs, model, cutoff, as_of, config):
    """Compare the model and the baseline, both as they stood at the cutoff, with what sold in
    the days from the cutoff to the end of the horizon (and before the as-of date)."""
    days = [cutoff + dt.timedelta(days=offset) for offset in range(config.horizon_cap_days)
            if cutoff + dt.timedelta(days=offset) < as_of]
    rows = []
    for item_id in sorted(inputs.sales):
        if item_id not in model.params:
            continue
        sales = inputs.sales[item_id]
        no_stock = inputs.no_stock_days.get(item_id, set())
        baseline = baseline_item(item_id, {d: q for d, q in sales.items() if d < cutoff},
                                 no_stock, set(), cutoff, config)
        scorable = [d for d in days if d in sales and d not in no_stock]
        if baseline.status != "ok" or not scorable:
            continue
        for scored_day, (p10, p50, p90) in zip(scorable, model.predict(item_id, scorable, inputs)):
            rows.append(ScoredRow(item_id, scored_day, sales[scored_day], p10, p50, p90,
                                  baseline.demand_on(scored_day), model.params[item_id].level))
    return rows


def run_backtest(inputs, as_of, config):
    rows, cutoffs_scored = [], 0
    for cutoff in backtest_cutoffs(as_of, config):
        try:
            model = train_model(inputs, cutoff, config)
        except ModelUnavailable:
            continue
        found = scored_rows(inputs, model, cutoff, as_of, config)
        if found:
            cutoffs_scored += 1
            rows += found
    if not rows:
        return BacktestResult(as_of, 0, 0, None, None, None, None, None, "baseline",
                              "no cutoff could be scored (too little history), so the "
                              "baseline is used")
    count = len(rows)
    model_mae = sum(abs(r.p50 - r.actual) for r in rows) / count
    baseline_mae = sum(abs(r.baseline - r.actual) for r in rows) / count
    chosen = "model" if model_mae <= baseline_mae else "baseline"
    relation = "no higher than" if chosen == "model" else "higher than"
    return BacktestResult(
        as_of, cutoffs_scored, count, model_mae, baseline_mae,
        sum(abs(r.p50 - r.actual) / r.level for r in rows) / count,
        sum(abs(r.baseline - r.actual) / r.level for r in rows) / count,
        sum(r.p10 <= r.actual <= r.p90 for r in rows) / count, chosen,
        f"model MAE {model_mae:.3f} is {relation} baseline MAE {baseline_mae:.3f}")


def store_backtest(connection, result):
    with connection:
        connection.execute(
            "INSERT INTO backtest (as_of, created_at, cutoffs_scored, item_days, model_mae, "
            "baseline_mae, model_scaled_mae, baseline_scaled_mae, interval_coverage, "
            "chosen_source, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (result.as_of.isoformat(), now_text(), result.cutoffs_scored, result.item_days,
             result.model_mae, result.baseline_mae, result.model_scaled_mae,
             result.baseline_scaled_mae, result.interval_coverage, result.chosen_source,
             result.reason))


def latest_backtest(connection):
    row = connection.execute(
        "SELECT as_of, cutoffs_scored, item_days, model_mae, baseline_mae, model_scaled_mae, "
        "baseline_scaled_mae, interval_coverage, chosen_source, reason FROM backtest "
        "ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    return BacktestResult(dt.date.fromisoformat(row[0]), *row[1:])


def ensure_backtest(connection, inputs, as_of, config):
    """The backtest result a run should use: the latest one if it is from the last week (and
    not from a later date, which would let the future leak into this run), else a new one."""
    latest = latest_backtest(connection)
    if latest is not None and 0 <= (as_of - latest.as_of).days <= MAX_AGE_DAYS:
        return latest
    result = run_backtest(inputs, as_of, config)
    store_backtest(connection, result)
    return result


def format_report(result, config):
    lines = [f"Backtest as of {result.as_of}: {result.cutoffs_scored} weekly cutoffs, "
             f"{config.horizon_cap_days}-day forecasts, {result.item_days} item-days scored"]
    if result.item_days:
        lines += [
            f"{'':26}{'model':>10}{'baseline':>10}",
            f"{'mean absolute error':26}{result.model_mae:>10.3f}{result.baseline_mae:>10.3f}",
            f"{'error / item level':26}{result.model_scaled_mae:>10.3f}"
            f"{result.baseline_scaled_mae:>10.3f}",
            f"Model 10th-90th interval held {result.interval_coverage:.1%} of actual values "
            "(an 80% interval should hold about 80%)"]
    lines.append(f"Forecast used: {result.chosen_source} ({result.reason})")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default="data/deli.db")
    args = parser.parse_args()
    config = load_config()
    connection = connect(args.db)
    try:
        initialize(connection)
        as_of = as_of_date(connection)
        if as_of is None:
            raise SystemExit("no sales are loaded, so there is no as-of date")
        inputs = load_inputs(connection, replay_all(connection, as_of), as_of, config)
        result = run_backtest(inputs, as_of, config)
        store_backtest(connection, result)
    finally:
        connection.close()
    print(format_report(result, config))


if __name__ == "__main__":
    main()
