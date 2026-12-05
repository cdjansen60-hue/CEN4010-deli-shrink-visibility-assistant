"""How much do confirmed events help the model, and when must they be known to help?

On generated data, with the mock interpreter and every note confirmed as 'synthetic backfill'
except notes dated on the as-of day, this scores the model for the backtest's weekly cutoffs
three ways: with no events, with the events known at the cutoff (what the backtest allows),
with each event known the day before it is used (a forecast refreshed daily), and with every
event known in advance (an upper bound). It reads truth/ only through the generator's own
files and so lives in scripts/, not src/.

Notes arrive one to three days before an event, so events known only at the Monday cutoff add
nothing; this script shows the gain that appears once they are known a day ahead.

Usage (from the repo root):
    python -m scripts.check_event_benefit [--seed 42] [--weeks 26]
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import tempfile
from pathlib import Path

from src.backtest import backtest_cutoffs
from src.baseline import baseline_item
from src.db import connect
from src.forecast import load_inputs, train_model
from src.generate_data import generate
from src.ingest import load_all
from src.interpreter import MockInterpreter, interpret_pending
from src.notes import confirm
from src.pipeline_config import load_config
from src.stock import as_of_date, replay_all

ONE_DAY = dt.timedelta(days=1)
MODES = ("cutoff", "day_before", "oracle")


def prepare(folder, seed, weeks, config):
    generate(folder, n_items=40, weeks=weeks, seed=seed)
    load_all(folder, folder / "check.db")
    connection = connect(folder / "check.db")
    as_of = as_of_date(connection)
    interpret_pending(connection, MockInterpreter(), config)
    for candidate_id, note_date in connection.execute(
            "SELECT e.id, n.note_date FROM event_candidate e JOIN note n USING (note_id) "
            "WHERE e.status = 'proposed'").fetchall():
        if note_date < as_of.isoformat():
            confirm(connection, candidate_id, "synthetic backfill", f"{note_date}T09:00:00+00:00")
    inputs = load_inputs(connection, replay_all(connection, as_of), as_of, config)
    connection.close()
    return inputs, as_of


def score(inputs, as_of, config, mode):
    """Mean absolute error of the baseline, the model without events and the model with events,
    and how often the actual value fell inside each model's 10th-to-90th interval."""
    without_events = dataclasses.replace(inputs, events=[], _event_maps={})
    errors = dict(baseline=[], plain=[], events=[])
    inside = dict(plain=[], events=[])
    for cutoff in backtest_cutoffs(as_of, config):
        with_model = train_model(inputs, cutoff, config)
        plain_model = train_model(without_events, cutoff, config)
        days = [cutoff + dt.timedelta(days=offset) for offset in range(config.horizon_cap_days)
                if cutoff + dt.timedelta(days=offset) < as_of]
        for item_id in sorted(inputs.sales):
            if item_id not in with_model.params:
                continue
            sales = inputs.sales[item_id]
            no_stock = inputs.no_stock_days.get(item_id, set())
            baseline = baseline_item(item_id, {d: q for d, q in sales.items() if d < cutoff},
                                     no_stock, set(), cutoff, config)
            if baseline.status != "ok":
                continue
            for day in [d for d in days if d in sales and d not in no_stock]:
                known = {"cutoff": cutoff, "day_before": day - ONE_DAY, "oracle": as_of}[mode]
                low, middle, high = with_model.predict(item_id, [day], inputs,
                                                       known_through=known)[0]
                plain_low, plain_middle, plain_high = plain_model.predict(
                    item_id, [day], without_events)[0]
                actual = sales[day]
                errors["baseline"].append(abs(baseline.demand_on(day) - actual))
                errors["plain"].append(abs(plain_middle - actual))
                errors["events"].append(abs(middle - actual))
                inside["plain"].append(plain_low <= actual <= plain_high)
                inside["events"].append(low <= actual <= high)
    count = len(errors["events"])
    mean = lambda values: sum(values) / count          # noqa: E731
    return {name: mean(values) for name, values in errors.items()} | {
        "coverage_plain": mean(inside["plain"]), "coverage_events": mean(inside["events"]),
        "item_days": count}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--weeks", type=int, default=26)
    args = parser.parse_args()
    config = load_config()
    with tempfile.TemporaryDirectory() as folder:
        inputs, as_of = prepare(Path(folder), args.seed, args.weeks, config)
        print(f"Seed {args.seed}, {args.weeks} weeks, as of {as_of}: {len(inputs.events)} confirmed "
              f"events (mock interpreter, synthetic backfill)")
        for mode in MODES:
            result = score(inputs, as_of, config, mode)
            change = result["events"] / result["plain"] - 1
            print(f"  events known {mode:10}: baseline {result['baseline']:.3f} | model without "
                  f"events {result['plain']:.3f} | with events {result['events']:.3f} "
                  f"({change:+.1%}) | interval held {result['coverage_events']:.1%} with, "
                  f"{result['coverage_plain']:.1%} without ({result['item_days']} item-days)")


if __name__ == "__main__":
    main()
