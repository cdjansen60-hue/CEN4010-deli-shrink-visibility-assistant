"""Lot risk engine (C5): project each lot's unsold quantity at expiration, flag, and rank.

Starting from the as-of morning, each day's forecast demand is taken from the lots that are
still sellable, oldest expiration first (a lot is sellable only on days before its expiration
date; a lot with no expiration date comes last). A lot's projected unsold quantity is what it
still holds when its last sellable day is over. A lot is flagged when that is at least the
larger of flag_min_units or flag_fraction of its received quantity.

Which forecast supplies the demand is decided by the latest backtest (NFR-8): the model if it
was no worse than the baseline, otherwise the baseline. With the model, a lot is flagged on
the 50th percentile projection and the projection is repeated on the 90th and 10th percentile
demand to give the flag's low and high. If the model is unavailable or fails, the run uses the
baseline and says so. The baseline's own data checks (enough history, a usable value for every
weekday, no run of missing days) apply to an item whichever forecast supplies the numbers.

Lots with no expiration date, lots expiring beyond the horizon cap, and items that fail those
checks are not flagged; they are returned as skipped. Everything written is a tier 2
projection.

Usage:
    python -m src.risk --db data/deli.db
"""
from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass, field

from src.backtest import ensure_backtest
from src.baseline import baseline_all
from src.db import MODEL_FAILURE, connect, initialize, now_text, record_exception_once
from src.calibration import calibrate
from src.effects import compute_effects
from src.forecast import (ModelUnavailable, load_inputs, train_model, training_cutoff,
                          without_events)
from src.notes import confirmed_events
from src.pipeline_config import load_config
from src.stock import EPSILON, as_of_date, replay_all

ALLOCATION_ASSUMPTION = ("Sales are allocated to the oldest expiration first (FIFO is assumed); "
                         "discards are allocated to the oldest lot with stock; lots with no "
                         "expiration date come last.")
# A new run's flag starts with its lot's current status: the latest manager decision on the lot
# (a dismissed or reviewed flag stays that way across runs), otherwise open. One placeholder.
LOT_STATUS_SQL = ("COALESCE((SELECT CASE decision WHEN 'dismissed' THEN 'dismissed' "
                  "WHEN 'reviewed' THEN 'reviewed' ELSE 'open' END FROM review "
                  "WHERE line_id = ? ORDER BY id DESC LIMIT 1), 'open')")
BASELINE = "baseline"
MODEL = "model"


@dataclass
class LotProjection:
    line_id: str
    days_to_expiration: int
    estimated_stock: float
    projected_unsold: float
    received_qty: float


@dataclass
class Flag:
    item_id: str
    line_id: str
    days_to_expiration: int
    estimated_stock: float
    projected_unsold: float
    threshold: float
    labels: list = field(default_factory=list)
    rank: int = 0
    projected_unsold_low: float | None = None      # empty for a baseline flag
    projected_unsold_high: float | None = None
    forecast_source: str = BASELINE
    projected_unsold_no_events: float | None = None     # a model flag only


@dataclass
class LotRow:
    """What a run could say about one lot (for the dashboard's overview of every lot)."""
    item_id: str
    line_id: str
    expiration_date: dt.date | None
    days_to_expiration: int | None
    estimated_stock: float
    status: str                       # projected, suppressed, beyond_horizon, no_expiration, no_forecast
    projected_unsold: float | None = None
    projected_unsold_low: float | None = None
    projected_unsold_high: float | None = None
    flagged: bool = False
    forecast_source: str = BASELINE
    threshold: float | None = None


@dataclass
class ModelForecast:
    """One item's model forecast: {date: (10th, 50th, 90th percentile demand)}."""
    quantiles: dict
    context_available: bool = True

    def p10_on(self, day):
        return self.quantiles[day][0]

    def p50_on(self, day):
        return self.quantiles[day][1]

    def p90_on(self, day):
        return self.quantiles[day][2]


@dataclass
class ForecastChoice:
    source: str                    # "model" or "baseline"
    reason: str
    model: object = None           # the trained model when source is "model"
    inputs: object = None


@dataclass
class RunResult:
    run_id: int
    as_of: dt.date
    flags: list
    skipped: list              # (item_id, line_id, reason)
    forecast_source: str = BASELINE
    forecast_reason: str = ""


def project_lots(open_lots, demand_on, as_of, horizon_cap_days):
    """Project the open lots of one item.

    open_lots: the lots sellable on the as-of date, oldest expiration first (as returned by
    ItemStock.open_lots). demand_on: a function from a date to expected demand.
    Returns (projections, forecast, beyond_horizon): a LotProjection per dated lot that
    expires within the horizon, the (date, demand) pairs looked at, and the dated lots
    that expire after the horizon cap.
    """
    dated = [lot for lot in open_lots if lot.expiration_date is not None]
    if not dated:
        return [], [], []
    horizon = min(horizon_cap_days, max((lot.expiration_date - as_of).days for lot in dated))
    remaining = {lot.line_id: lot.remaining for lot in open_lots}
    unsold, forecast = {}, []
    for offset in range(horizon):
        day = as_of + dt.timedelta(days=offset)
        demand = demand_on(day)
        forecast.append((day, demand))
        for lot in open_lots:
            if demand <= EPSILON:
                break
            if lot.expiration_date is not None and (lot.expiration_date - as_of).days <= offset:
                continue                      # its last sellable day has passed
            taken = min(demand, remaining[lot.line_id])
            remaining[lot.line_id] -= taken
            demand -= taken
        for lot in dated:
            if (lot.expiration_date - as_of).days == offset + 1:
                unsold[lot.line_id] = remaining[lot.line_id]
    projections = [LotProjection(lot.line_id, (lot.expiration_date - as_of).days, lot.remaining,
                                 unsold[lot.line_id], lot.received_qty)
                   for lot in dated if lot.line_id in unsold]
    beyond_horizon = [lot for lot in dated if lot.line_id not in unsold]
    return projections, forecast, beyond_horizon


def flag_threshold(received_qty, config):
    return max(config.flag_min_units, config.flag_fraction * received_qty)


def flag_item(item_id, item_stock, baseline, as_of, config, forecast=None, collect=None):
    """Flag one item's lots. Returns (flags, forecast_days, skipped), where forecast_days is
    the (date, 50th percentile or baseline demand) pairs looked at and skipped is a list of
    (line_id, reason).

    baseline gates the item (its data checks) and supplies the demand unless a ModelForecast
    is given; with one, the flag decision uses its 50th percentile and each flag gets a low
    (from the 90th percentile demand) and a high (from the 10th).

    If `collect` is a list, a LotRow is appended for every open lot, flagged or not.
    """
    open_lots = item_stock.open_lots(as_of)

    def days_left(lot):
        return (lot.expiration_date - as_of).days if lot.expiration_date else None

    def unprojected(lot, status):
        if collect is not None:
            collect.append(LotRow(item_id, lot.line_id, lot.expiration_date, days_left(lot),
                                  lot.remaining, status))

    if baseline.status != "ok":
        for lot in open_lots:
            unprojected(lot, "no_forecast")
        return [], [], [(lot.line_id, "no_forecast") for lot in open_lots]
    demand_on = forecast.p50_on if forecast else baseline.demand_on
    projections, forecast_days, beyond_horizon = project_lots(
        open_lots, demand_on, as_of, config.horizon_cap_days)
    skipped = [(lot.line_id, "no_expiration") for lot in open_lots if lot.expiration_date is None]
    skipped += [(lot.line_id, "beyond_horizon") for lot in beyond_horizon]
    for lot in open_lots:
        if lot.expiration_date is None:
            unprojected(lot, "no_expiration")
    for lot in beyond_horizon:
        unprojected(lot, "beyond_horizon")
    if baseline.suppress_flags:
        skipped += [(projection.line_id, "flags_suppressed") for projection in projections]
        if collect is not None:
            collect += [LotRow(item_id, p.line_id, as_of + dt.timedelta(days=p.days_to_expiration),
                               p.days_to_expiration, p.estimated_stock, "suppressed",
                               p.projected_unsold, forecast_source=BASELINE) for p in projections]
        return [], forecast_days, skipped

    low, high, source, labels = {}, {}, BASELINE, list(baseline.labels)
    if forecast:
        source = MODEL
        if not forecast.context_available:
            labels.append("context signals unavailable")
        for demand_function, found in ((forecast.p90_on, low), (forecast.p10_on, high)):
            for projection in project_lots(open_lots, demand_function, as_of,
                                           config.horizon_cap_days)[0]:
                found[projection.line_id] = projection.projected_unsold
    flags = []
    for projection in projections:
        threshold = flag_threshold(projection.received_qty, config)
        is_flag = projection.projected_unsold >= threshold - EPSILON
        if collect is not None:
            collect.append(LotRow(
                item_id, projection.line_id, as_of + dt.timedelta(days=projection.days_to_expiration),
                projection.days_to_expiration, projection.estimated_stock, "projected",
                projection.projected_unsold, low.get(projection.line_id), high.get(projection.line_id),
                is_flag, source, threshold))
        if is_flag:
            flags.append(Flag(item_id, projection.line_id, projection.days_to_expiration,
                              projection.estimated_stock, projection.projected_unsold,
                              threshold, list(labels),
                              projected_unsold_low=low.get(projection.line_id),
                              projected_unsold_high=high.get(projection.line_id),
                              forecast_source=source))
    return flags, forecast_days, skipped


def rank_flags(flags):
    """Soonest expiration first; ties go to the larger projected unsold, then to the lot ID."""
    ranked = sorted(flags, key=lambda flag: (flag.days_to_expiration, -flag.projected_unsold,
                                             flag.line_id))
    for position, flag in enumerate(ranked, 1):
        flag.rank = position
    return ranked


def choose_forecast(connection, stock, as_of, config):
    """Decide which forecast this run uses (NFR-8) and train the model if it is the model.

    The latest backtest decides. A model that cannot be built for lack of history gives the
    baseline with the reason; any other failure gives the baseline, the reason, and an
    exception in the queue, so a forecast failure never silences the flags.
    """
    inputs = None
    try:
        inputs = load_inputs(connection, stock, as_of, config)
        backtest = ensure_backtest(connection, inputs, as_of, config)
        if backtest.chosen_source != MODEL:
            return ForecastChoice(BASELINE, backtest.reason, inputs=inputs)
        model = train_model(inputs, training_cutoff(as_of), config)
        return ForecastChoice(MODEL, backtest.reason, model, inputs)
    except ModelUnavailable as error:
        return ForecastChoice(BASELINE, f"model unavailable: {error}", inputs=inputs)
    except Exception as error:                      # noqa: BLE001 - any failure falls back
        reason = f"model forecast failed ({type(error).__name__}: {error}); baseline used"
        with connection:
            record_exception_once(connection, MODEL_FAILURE, as_of.isoformat(), reason)
        return ForecastChoice(BASELINE, reason, inputs=inputs)


def model_forecasts(choice, stock, as_of, config, inputs=None):
    """{item_id: ModelForecast} for the days from the as-of date through the horizon cap.
    `inputs` replaces the run's inputs, to ask the same model a what-if question."""
    if choice.source != MODEL:
        return {}
    inputs = inputs or choice.inputs
    days = [as_of + dt.timedelta(days=offset) for offset in range(config.horizon_cap_days)]
    forecasts = {}
    for item_id in stock:
        predictions = choice.model.predict(item_id, days, inputs, known_through=as_of)
        if predictions is not None:
            forecasts[item_id] = ModelForecast(dict(zip(days, predictions)),
                                               choice.inputs.context_available)
    return forecasts


def projections_without_events(choice, stock, flags, as_of, config):
    """{line_id: projected unsold} for the flagged lots if no confirmed event counted, from the
    same model. Empty for a baseline run, which uses no events."""
    if choice.source != MODEL or not flags:
        return {}
    flagged_items = {flag.item_id for flag in flags}
    forecasts = model_forecasts(choice, {item_id: stock[item_id] for item_id in flagged_items},
                                as_of, config, inputs=without_events(choice.inputs))
    wanted = {flag.line_id for flag in flags}
    result = {}
    for item_id, forecast in forecasts.items():
        projections, _, _ = project_lots(stock[item_id].open_lots(as_of), forecast.p50_on, as_of,
                                         config.horizon_cap_days)
        result.update({p.line_id: p.projected_unsold for p in projections if p.line_id in wanted})
    return result


def run_risk(connection, config, as_of=None):
    """Run the stock replay, the forecasts and the risk engine on the data store and write the
    run, its forecasts and its ranked flags. Returns a RunResult."""
    as_of = as_of or as_of_date(connection)
    if as_of is None:
        raise ValueError("no sales are loaded, so there is no as-of date")
    stock = replay_all(connection, as_of)
    known_events = confirmed_events(connection, as_of)
    baselines = baseline_all(connection, stock, as_of, config)
    choice = choose_forecast(connection, stock, as_of, config)
    forecasts = model_forecasts(choice, stock, as_of, config)

    all_flags, forecast_rows, all_skipped, lot_rows = [], [], [], []
    for item_id in sorted(stock):
        flags, forecast_days, skipped = flag_item(item_id, stock[item_id], baselines[item_id],
                                                  as_of, config, forecasts.get(item_id),
                                                  collect=lot_rows)
        all_flags += flags
        all_skipped += [(item_id, line_id, reason) for line_id, reason in skipped]
        model_item = forecasts.get(item_id)
        for day, _ in forecast_days:
            percentiles = model_item.quantiles[day] if model_item else (None, None, None)
            forecast_rows.append((item_id, day.isoformat(), baselines[item_id].demand_on(day),
                                  *percentiles, choice.model.version if model_item else None))
    ranked = rank_flags(all_flags)
    unsold_without_events = projections_without_events(choice, stock, ranked, as_of, config)
    for flag in ranked:
        flag.projected_unsold_no_events = unsold_without_events.get(flag.line_id)
    effects = (compute_effects(choice.model, choice.inputs, sorted(forecasts), as_of, config)
               if choice.source == MODEL else [])

    with connection:
        run_id = connection.execute(
            "INSERT INTO run (as_of, started_at, forecast_source, forecast_reason, "
            "model_version, training_window, inputs, events_used) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (as_of.isoformat(), now_text(), choice.source, choice.reason,
             choice.model.version if choice.model else None,
             choice.model.training_window if choice.model else None,
             choice.model.inputs_description if choice.model else None,
             ",".join(str(event.candidate_id) for event in known_events))).lastrowid
        connection.executemany(
            "INSERT INTO forecast (run_id, item_id, forecast_date, baseline_qty, p10_qty, "
            "p50_qty, p90_qty, model_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(run_id, *row) for row in forecast_rows])
        connection.executemany(
            "INSERT INTO flag (run_id, line_id, days_to_expiration, estimated_stock, "
            "projected_unsold_low, projected_unsold, projected_unsold_high, "
            "projected_unsold_no_events, threshold, rank, "
            "forecast_source, data_labels, allocation_assumption, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, " + LOT_STATUS_SQL + ")",
            [(run_id, flag.line_id, flag.days_to_expiration, flag.estimated_stock,
              flag.projected_unsold_low, flag.projected_unsold, flag.projected_unsold_high,
              flag.projected_unsold_no_events, flag.threshold, flag.rank, flag.forecast_source,
              "; ".join(flag.labels), ALLOCATION_ASSUMPTION, flag.line_id) for flag in ranked])
        connection.executemany(
            "INSERT INTO lot_projection (run_id, line_id, item_id, expiration_date, "
            "days_to_expiration, estimated_stock, projected_unsold, projected_unsold_low, "
            "projected_unsold_high, threshold, status, flagged, forecast_source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(run_id, row.line_id, row.item_id,
              row.expiration_date.isoformat() if row.expiration_date else None,
              row.days_to_expiration, row.estimated_stock, row.projected_unsold,
              row.projected_unsold_low, row.projected_unsold_high, row.threshold, row.status,
              int(row.flagged),
              row.forecast_source) for row in lot_rows])
        connection.executemany(
            "INSERT INTO forecast_effect (run_id, kind, ref, label, start_date, end_date, "
            "effect_pct, items, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(run_id, e.kind, e.ref, e.label, e.start_date.isoformat(), e.end_date.isoformat(),
              e.effect_pct, e.items, e.note) for e in effects])
    calibrate(connection, as_of, config)      # weekly calibration of any newly completed week (C6)
    return RunResult(run_id, as_of, ranked, all_skipped, choice.source, choice.reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default="data/deli.db")
    parser.add_argument("--as-of", type=dt.date.fromisoformat, default=None,
                        help="YYYY-MM-DD; defaults to the day after the last sales day")
    args = parser.parse_args()
    connection = connect(args.db)
    try:
        initialize(connection)
        result = run_risk(connection, load_config(), args.as_of)
    finally:
        connection.close()
    print(f"Run {result.run_id} as of {result.as_of}: {len(result.flags)} flagged lots "
          f"(tier 2, projected)")
    print(f"Forecast: {result.forecast_source} ({result.forecast_reason})")
    for flag in result.flags:
        interval = ("" if flag.projected_unsold_low is None else
                    f" [{flag.projected_unsold_low:.2f} to {flag.projected_unsold_high:.2f}]")
        labels = f"  [{'; '.join(flag.labels)}]" if flag.labels else ""
        print(f"{flag.rank:>3}  {flag.item_id}  {flag.line_id}  expires in "
              f"{flag.days_to_expiration}d  stock {flag.estimated_stock:g}  projected unsold "
              f"{flag.projected_unsold:.2f}{interval} (threshold {flag.threshold:.2f}){labels}")
    skipped = {}
    for _, _, reason in result.skipped:
        skipped[reason] = skipped.get(reason, 0) + 1
    if skipped:
        print("Not flagged: " + ", ".join(f"{count} {reason}" for reason, count in sorted(skipped.items())))


if __name__ == "__main__":
    main()
