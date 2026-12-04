"""FR-4 evidence on generated data: the forecast for a holiday reflects the injected uplift and
shows an interval, and with the model disabled the flags are still produced and labeled as
baseline forecasts.

The data is 79 weeks from the default start, so the as-of date is Monday 2027-11-22 and
Thanksgiving 2027 (Thursday the 25th) falls three days ahead, with Thanksgiving 2026 in the
history. The generator lifts Thanksgiving by 50%, the day before by 15% and the day after by
-30%. The tolerance is 0.2 on the ratio of the model's 50th percentile to the same-weekday
baseline (which has only ordinary days to go on). Measured on seeds 42 and 7: holiday 1.36 and
1.48, day before 1.19 and 1.18, day after 0.71 and 0.71.
"""
import datetime as dt
import statistics

import pytest

from src import risk
from src.baseline import baseline_item
from src.db import connect
from src.forecast import load_inputs, train_model, training_cutoff
from src.generate_data import generate
from src.ingest import load_all
from src.pipeline_config import load_config
from src.risk import run_risk
from src.stock import as_of_date, replay_all

BEFORE, HOLIDAY, AFTER = dt.date(2027, 11, 24), dt.date(2027, 11, 25), dt.date(2027, 11, 26)


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fr4")
    generate(folder / "feeds", n_items=40, weeks=79, seed=42)
    load_all(folder / "feeds", folder / "test.db")
    return folder / "test.db"


def ratios_to_baseline(connection, config):
    """Per item: the model's 50th percentile over the baseline's, for the three days."""
    as_of = as_of_date(connection)
    inputs = load_inputs(connection, replay_all(connection, as_of), as_of, config)
    model = train_model(inputs, training_cutoff(as_of), config)
    days = [BEFORE, HOLIDAY, AFTER]
    found = {day: [] for day in days}
    intervals = []
    for item_id in sorted(inputs.sales):
        baseline = baseline_item(item_id, inputs.sales[item_id],
                                 inputs.no_stock_days.get(item_id, set()), set(), as_of, config)
        predicted = model.predict(item_id, days, inputs)
        if baseline.status != "ok" or predicted is None:
            continue
        for day, (p10, p50, p90) in zip(days, predicted):
            found[day].append(p50 / baseline.demand_on(day))
        intervals.append(predicted[1])
    return found, intervals


def test_the_forecast_for_thanksgiving_reflects_the_injected_uplift_and_shows_an_interval(database):
    connection = connect(database)
    try:
        found, intervals = ratios_to_baseline(connection, load_config())
    finally:
        connection.close()
    assert len(intervals) >= 35
    assert statistics.median(found[HOLIDAY]) == pytest.approx(1.5, abs=0.2)     # +50%
    assert statistics.median(found[BEFORE]) == pytest.approx(1.15, abs=0.2)     # +15%
    assert statistics.median(found[AFTER]) == pytest.approx(0.7, abs=0.2)       # -30%
    assert all(p10 <= p50 <= p90 for p10, p50, p90 in intervals)
    assert all(p90 > p10 for p10, p50, p90 in intervals)                         # an interval


def test_a_model_run_flags_with_ranges_and_records_the_model(database):
    connection = connect(database)
    try:
        result = run_risk(connection, load_config())
        run = connection.execute(
            "SELECT forecast_source, model_version, training_window, inputs FROM run "
            "WHERE id = ?", (result.run_id,)).fetchone()
        holiday_rows = connection.execute(
            "SELECT baseline_qty, p10_qty, p50_qty, p90_qty FROM forecast "
            "WHERE run_id = ? AND forecast_date = ?", (result.run_id, HOLIDAY.isoformat())
        ).fetchall()
    finally:
        connection.close()
    assert result.as_of == dt.date(2027, 11, 22)
    assert run[0] == "model" and run[1] == "hgb-q10-50-90@2027-11-22"
    assert run[2] == "2026-05-18..2027-11-21" and "item-days" in run[3]
    assert result.flags and all(flag.forecast_source == "model" for flag in result.flags)
    for flag in result.flags:
        assert flag.projected_unsold_low <= flag.projected_unsold <= flag.projected_unsold_high
    # Items whose lots reach the holiday carry its forecast: well above the baseline.
    assert len(holiday_rows) >= 5
    assert statistics.median(p50 / baseline for baseline, _, p50, _ in holiday_rows) > 1.25


def test_with_the_model_disabled_flags_are_still_produced_and_labeled_as_baseline(
        database, monkeypatch):
    def disabled(inputs, cutoff, config):
        raise RuntimeError("model disabled")
    monkeypatch.setattr(risk, "train_model", disabled)
    connection = connect(database)
    try:
        result = run_risk(connection, load_config())
        failures = connection.execute(
            "SELECT COUNT(*) FROM exception WHERE type = 'model_failure'").fetchone()[0]
    finally:
        connection.close()
    assert result.forecast_source == "baseline" and "model disabled" in result.forecast_reason
    assert result.flags
    assert all(flag.forecast_source == "baseline" for flag in result.flags)
    assert all(flag.projected_unsold_low is None and flag.projected_unsold_high is None
               for flag in result.flags)
    assert failures == 1
