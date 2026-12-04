"""Lot risk engine (C5): project each lot's unsold quantity at expiration, flag, and rank.

Starting from the as-of morning, each day's forecast demand is taken from the lots that are
still sellable, oldest expiration first (a lot is sellable only on days before its expiration
date; a lot with no expiration date comes last). A lot's projected unsold quantity is what it
still holds when its last sellable day is over. A lot is flagged when that is at least the
larger of flag_min_units or flag_fraction of its received quantity.

Lots with no expiration date, lots expiring beyond the horizon cap, and items with no usable
forecast or with their flags suppressed are not flagged; they are returned as skipped.
Everything written is a tier 2 projection.

Usage:
    python -m src.risk --db data/deli.db
"""
from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass, field

from src.baseline import baseline_all
from src.db import connect, initialize, now_text
from src.pipeline_config import load_config
from src.stock import EPSILON, as_of_date, replay_all

ALLOCATION_ASSUMPTION = ("Sales are allocated to the oldest expiration first (FIFO is assumed); "
                         "discards are allocated to the oldest lot with stock; lots with no "
                         "expiration date come last.")
FORECAST_SOURCE = "baseline"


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


@dataclass
class RunResult:
    run_id: int
    as_of: dt.date
    flags: list
    skipped: list              # (item_id, line_id, reason)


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


def flag_item(item_id, item_stock, baseline, as_of, config):
    """Flag one item's lots. Returns (flags, forecast, skipped), where skipped is a list of
    (line_id, reason)."""
    open_lots = item_stock.open_lots(as_of)
    if baseline.status != "ok":
        return [], [], [(lot.line_id, "no_forecast") for lot in open_lots]
    projections, forecast, beyond_horizon = project_lots(
        open_lots, baseline.demand_on, as_of, config.horizon_cap_days)
    skipped = [(lot.line_id, "no_expiration") for lot in open_lots if lot.expiration_date is None]
    skipped += [(lot.line_id, "beyond_horizon") for lot in beyond_horizon]
    if baseline.suppress_flags:
        skipped += [(projection.line_id, "flags_suppressed") for projection in projections]
        return [], forecast, skipped
    flags = []
    for projection in projections:
        threshold = flag_threshold(projection.received_qty, config)
        if projection.projected_unsold >= threshold - EPSILON:
            flags.append(Flag(item_id, projection.line_id, projection.days_to_expiration,
                              projection.estimated_stock, projection.projected_unsold,
                              threshold, list(baseline.labels)))
    return flags, forecast, skipped


def rank_flags(flags):
    """Soonest expiration first; ties go to the larger projected unsold, then to the lot ID."""
    ranked = sorted(flags, key=lambda flag: (flag.days_to_expiration, -flag.projected_unsold,
                                             flag.line_id))
    for position, flag in enumerate(ranked, 1):
        flag.rank = position
    return ranked


def run_risk(connection, config, as_of=None):
    """Run the stock replay, the baseline forecast and the risk engine on the data store and
    write the run, its forecasts and its ranked flags. Returns a RunResult."""
    as_of = as_of or as_of_date(connection)
    if as_of is None:
        raise ValueError("no sales are loaded, so there is no as-of date")
    stock = replay_all(connection, as_of)
    baselines = baseline_all(connection, stock, as_of, config)

    all_flags, all_forecasts, all_skipped = [], {}, []
    for item_id in sorted(stock):
        flags, forecast, skipped = flag_item(item_id, stock[item_id], baselines[item_id],
                                             as_of, config)
        all_flags += flags
        all_forecasts[item_id] = forecast
        all_skipped += [(item_id, line_id, reason) for line_id, reason in skipped]
    ranked = rank_flags(all_flags)

    with connection:
        run_id = connection.execute(
            "INSERT INTO run (as_of, started_at, forecast_source) VALUES (?, ?, ?)",
            (as_of.isoformat(), now_text(), FORECAST_SOURCE)).lastrowid
        connection.executemany(
            "INSERT INTO forecast (run_id, item_id, forecast_date, baseline_qty) VALUES (?, ?, ?, ?)",
            [(run_id, item_id, day.isoformat(), demand)
             for item_id, forecast in all_forecasts.items() for day, demand in forecast])
        connection.executemany(
            "INSERT INTO flag (run_id, line_id, days_to_expiration, estimated_stock, "
            "projected_unsold, threshold, rank, forecast_source, data_labels, "
            "allocation_assumption) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(run_id, flag.line_id, flag.days_to_expiration, flag.estimated_stock,
              flag.projected_unsold, flag.threshold, flag.rank, FORECAST_SOURCE,
              "; ".join(flag.labels), ALLOCATION_ASSUMPTION) for flag in ranked])
    return RunResult(run_id, as_of, ranked, all_skipped)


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
          f"(tier 2, projected; baseline forecast, no interval)")
    for flag in result.flags:
        labels = f"  [{'; '.join(flag.labels)}]" if flag.labels else ""
        print(f"{flag.rank:>3}  {flag.item_id}  {flag.line_id}  expires in "
              f"{flag.days_to_expiration}d  stock {flag.estimated_stock:g}  projected unsold "
              f"{flag.projected_unsold:.2f} (threshold {flag.threshold:.2f}){labels}")
    skipped = {}
    for _, _, reason in result.skipped:
        skipped[reason] = skipped.get(reason, 0) + 1
    if skipped:
        print("Not flagged: " + ", ".join(f"{count} {reason}" for reason, count in sorted(skipped.items())))


if __name__ == "__main__":
    main()
