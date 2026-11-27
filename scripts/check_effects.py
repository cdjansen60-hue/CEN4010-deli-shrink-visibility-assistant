"""Development check: can the injected demand effects be recovered from the feeds?

The generator multiplies demand by a weekday factor, a holiday factor, and an event
factor. This module measures those effects from sales.csv alone (what the pipeline
will see) and compares them with the factors recorded in truth/demand_truth.csv.
tests/test_effects_recoverable.py asserts on the same numbers; running this file
prints them.

By default, stockout days are excluded (a stockout day's sales understate demand).
The pipeline cannot do that, so run with --keep-stockouts to see how much they
blur the effects.

Usage:
    python -m scripts.check_effects [--data data/generated] [--keep-stockouts]
"""
import argparse
from pathlib import Path

import pandas as pd

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def load_sales(feed_dir):
    """Read sales.csv and drop malformed rows, as ingestion would."""
    sales = pd.read_csv(feed_dir / "sales.csv", dtype=str)
    sales["qty_sold"] = pd.to_numeric(sales["qty_sold"], errors="coerce")
    sales["date"] = pd.to_datetime(sales["sale_date"], errors="coerce")
    valid = (sales["qty_sold"] >= 0) & sales["date"].notna() & sales["item_id"].notna()
    return sales[valid][["item_id", "date", "qty_sold"]]


def build_table(data_dir, keep_stockouts=False):
    """One row per item-day: observed sales plus the injected factors."""
    data_dir = Path(data_dir)
    sales = load_sales(data_dir)
    truth_dir = data_dir / "truth"
    demand = pd.read_csv(truth_dir / "demand_truth.csv", parse_dates=["date"])
    items = pd.read_csv(truth_dir / "items_truth.csv")
    stockouts = pd.read_csv(truth_dir / "stockouts_truth.csv", parse_dates=["date"])

    table = sales.merge(demand, on=["item_id", "date"])
    table = table.merge(items[["item_id", "weekday_skew_k", "anchor"]], on="item_id")
    table = table[table["anchor"].isna()]  # anchors S1 to S3 have artificial zero days
    if not keep_stockouts:
        stockout_keys = set(zip(stockouts["item_id"], stockouts["date"]))
        is_stockout = [key in stockout_keys for key in zip(table["item_id"], table["date"])]
        table = table[[not flag for flag in is_stockout]]

    table = table.copy()
    table["weekday"] = table["date"].dt.day_of_week
    table["clean"] = (table["holiday_factor"] == 1.0) & (table["event_factor"] == 1.0)
    # The weekday part of expected demand, with holiday and event effects divided out.
    table["injected_weekday"] = table["expected_demand"] / (
        table["holiday_factor"] * table["event_factor"])
    return table


def weekday_pattern(table):
    """Observed vs injected weekday pattern as ratios to each item's mean.

    Returns a DataFrame indexed by (weekday_skew_k, weekday) with columns
    observed_ratio, injected_ratio, diff.
    """
    clean = table[table["clean"]].copy()
    item_groups = clean.groupby("item_id")
    clean["observed_ratio"] = clean["qty_sold"] / item_groups["qty_sold"].transform("mean")
    clean["injected_ratio"] = (clean["injected_weekday"]
                               / item_groups["injected_weekday"].transform("mean"))
    pattern = clean.groupby(["weekday_skew_k", "weekday"])[
        ["observed_ratio", "injected_ratio"]].mean()
    pattern["diff"] = pattern["observed_ratio"] - pattern["injected_ratio"]
    return pattern


def lifts(table):
    """Observed lift vs injected factor for holiday days and for event days.

    Lift is sum(sales) / sum(same-weekday baseline), where the baseline is the item's
    mean sales for that weekday on days with no holiday or event effect. Days where a
    holiday and an event overlap are dropped. Returns (holiday, event): DataFrames
    indexed by the injected factor, with columns n_days and observed_lift.
    """
    clean = table[table["clean"]]
    baseline = (clean.groupby(["item_id", "weekday"])["qty_sold"].mean()
                .rename("baseline").reset_index())
    table = table.merge(baseline, on=["item_id", "weekday"])
    table = table[table["baseline"] > 0]

    holiday_only = table[(table["holiday_factor"] != 1.0) & (table["event_factor"] == 1.0)]
    event_only = table[(table["holiday_factor"] == 1.0) & (table["event_factor"] != 1.0)]
    results = []
    for rows, column in ((holiday_only, "holiday_factor"), (event_only, "event_factor")):
        grouped = rows.groupby(rows[column].round(2)).agg(
            n_days=("qty_sold", "size"), sales=("qty_sold", "sum"), baseline=("baseline", "sum"))
        grouped["observed_lift"] = grouped["sales"] / grouped["baseline"]
        grouped.index.name = "injected"
        results.append(grouped[["n_days", "observed_lift"]])
    return tuple(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data/generated"))
    parser.add_argument("--keep-stockouts", action="store_true")
    args = parser.parse_args()

    table = build_table(args.data, args.keep_stockouts)
    print(f"{len(table)} item-days used, {int(table['clean'].sum())} with no holiday or event effect")

    pattern = weekday_pattern(table)
    for skew, group in pattern.groupby(level="weekday_skew_k"):
        group = group.droplevel("weekday_skew_k")
        group.index = [WEEKDAY_NAMES[day] for day in group.index]
        n_items = table[table["weekday_skew_k"] == skew]["item_id"].nunique()
        print(f"\nWeekday pattern, skew group k={skew} ({n_items} items)")
        print(group.round(3).to_string())

    holiday, event = lifts(table)
    for label, result in (("Holiday", holiday), ("Event", event)):
        print(f"\n{label} lift by injected factor")
        print("  no rows (try more weeks or a different --start)" if result.empty
              else result.round(3).to_string())


if __name__ == "__main__":
    main()
