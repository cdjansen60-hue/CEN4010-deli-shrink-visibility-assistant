import datetime as dt
import sqlite3

import pytest

from src import backtest
from src.backtest import (BacktestResult, backtest_cutoffs, ensure_backtest, format_report,
                          latest_backtest, main, run_backtest, scored_rows, store_backtest)
from src.baseline import Baseline
from src.db import connect, initialize
from src.forecast import ForecastInputs, ItemParams, train_model
from src.pipeline_config import PipelineConfig
from tests.forecast_data import ITEMS, day, make_event, make_inputs

CONFIG = PipelineConfig(baseline_weeks=4, min_history_weeks=4, horizon_cap_days=14,
                        flag_min_units=1, flag_fraction=0.10, gap_suppress_days=2,
                        min_training_weeks=8, level_weeks=8, backtest_weeks=8,
                        model_max_iterations=100, random_seed=42,
                        event_window_back_days=1, event_window_ahead_days=14, rationale_max_chars=200,
                        interpreter_model="claude-opus-5-5",
                        calibration_lead_days=3, pattern_weeks=3, pattern_fraction=0.10)
# A holiday every three weeks (Thursdays), so some scored weeks contain one.
HOLIDAYS = {day(n): "Thanksgiving Day" for n in range(17, 160, 21)}
AS_OF = day(140)                                           # a Monday, after 20 full weeks


def inputs_20_weeks(noise=0.05):
    return make_inputs(ITEMS, weeks=20, noise=noise, extra_days=0, holidays=HOLIDAYS)


# ------------------------------------------------------------------- cutoffs
def test_cutoffs_are_weekly_mondays_starting_a_week_before_the_current_cutoff():
    cutoffs = backtest_cutoffs(AS_OF, CONFIG)
    assert cutoffs == [day(133 - 7 * week) for week in range(8)]
    assert all(cutoff.weekday() == 0 for cutoff in cutoffs)
    midweek = backtest_cutoffs(day(143), CONFIG)             # a Thursday: same Mondays
    assert midweek == cutoffs


# ------------------------------------------------------------- the comparison
def test_model_and_baseline_are_scored_on_the_same_item_days_and_the_model_wins_here():
    result = run_backtest(inputs_20_weeks(), AS_OF, CONFIG)
    # 12 items x (7 days from the newest cutoff + 14 days from each of the other 7 cutoffs).
    assert result.item_days == 12 * (7 + 7 * 14)
    assert result.cutoffs_scored == 8
    assert result.model_mae < result.baseline_mae
    assert result.model_scaled_mae < result.baseline_scaled_mae
    assert result.chosen_source == "model"
    assert 0.3 < result.interval_coverage <= 1.0
    assert "no higher than" in result.reason


class StubModel:
    """A model that gives the same (10th, 50th, 90th) forecast every time, at level 1."""
    def __init__(self, triple, items):
        self.triple = triple
        self.params = {item: ItemParams(1.0, {}) for item in items}

    def predict(self, item_id, days, inputs):
        return [self.triple for _ in days]


def patch_forecasts(monkeypatch, model_value=None, baseline_value=None, model_triple=None,
                    items=ITEMS):
    if model_value is not None:
        model_triple = (model_value, model_value, model_value)
    if model_triple is not None:
        monkeypatch.setattr(backtest, "train_model",
                            lambda inputs, cutoff, config: StubModel(model_triple, items))
    if baseline_value is not None:
        monkeypatch.setattr(
            backtest, "baseline_item",
            lambda item_id, *args: Baseline(item_id, "ok",
                                            expected_by_weekday={w: baseline_value for w in range(7)}))


def test_a_model_that_forecasts_zero_loses_and_the_baseline_is_chosen(monkeypatch):
    patch_forecasts(monkeypatch, model_value=0.0)
    result = run_backtest(inputs_20_weeks(), AS_OF, CONFIG)
    assert result.model_mae > result.baseline_mae
    assert result.chosen_source == "baseline" and "higher than" in result.reason


def test_a_baseline_that_forecasts_zero_loses_and_the_model_is_chosen(monkeypatch):
    patch_forecasts(monkeypatch, baseline_value=0.0)
    result = run_backtest(inputs_20_weeks(), AS_OF, CONFIG)
    assert result.baseline_mae > result.model_mae
    assert result.chosen_source == "model"


def test_a_tie_goes_to_the_model(monkeypatch):
    patch_forecasts(monkeypatch, model_value=5.0, baseline_value=5.0)
    result = run_backtest(inputs_20_weeks(), AS_OF, CONFIG)
    assert result.model_mae == result.baseline_mae
    assert result.chosen_source == "model"


def test_errors_are_measured_on_the_median_forecast_and_coverage_on_the_interval(monkeypatch):
    # Sales are exactly 2 every day. The model says (1, 2, 3): median right, interval holds 2.
    # The baseline says 5: off by 3. The item's level is 1, so scaled errors equal the errors.
    inputs = ForecastInputs({"A": {day(n): 2.0 for n in range(140)}}, {}, {})
    patch_forecasts(monkeypatch, model_triple=(1.0, 2.0, 3.0), baseline_value=5.0, items=["A"])
    result = run_backtest(inputs, AS_OF, CONFIG)
    assert result.item_days == 7 + 7 * 14
    assert (result.model_mae, result.baseline_mae) == (0.0, 3.0)
    assert (result.model_scaled_mae, result.baseline_scaled_mae) == (0.0, 3.0)
    assert result.interval_coverage == 1.0
    assert result.chosen_source == "model"


def test_the_interval_coverage_counts_actuals_between_the_10th_and_90th(monkeypatch):
    # The stub's 10th, 50th and 90th are all equal, so the interval holds only exact matches.
    patch_forecasts(monkeypatch, model_value=-1.0)
    result = run_backtest(inputs_20_weeks(), AS_OF, CONFIG)
    assert result.interval_coverage == 0.0


# --------------------------------------------------------------- what is scored
def test_gaps_and_no_stock_days_are_not_scored():
    inputs = inputs_20_weeks()
    cutoff = day(126)
    del inputs.sales["F0"][day(130)]                         # a gap
    inputs.no_stock_days = {"F0": {day(131)}}                # a day with no stock
    model = train_model(inputs, cutoff, CONFIG)
    scored = {(row.item_id, row.day) for row in scored_rows(inputs, model, cutoff, AS_OF, CONFIG)}
    assert ("F0", day(130)) not in scored and ("F0", day(131)) not in scored
    assert ("F0", day(129)) in scored and ("F0", day(132)) in scored
    assert all(scored_day < AS_OF for _, scored_day in scored)


def test_forecasts_do_not_depend_on_sales_from_the_cutoff_onward():
    cutoff = day(126)
    inputs = inputs_20_weeks()
    before = scored_rows(inputs, train_model(inputs, cutoff, CONFIG), cutoff, AS_OF, CONFIG)
    for item_sales in inputs.sales.values():
        for date in list(item_sales):
            if date >= cutoff:
                item_sales[date] *= 10
    after = scored_rows(inputs, train_model(inputs, cutoff, CONFIG), cutoff, AS_OF, CONFIG)
    assert [(r.p10, r.p50, r.p90, r.baseline) for r in before] == \
           [(r.p10, r.p50, r.p90, r.baseline) for r in after]
    assert [r.actual for r in before] != [r.actual for r in after]   # only the actuals moved


def test_the_backtest_does_not_use_an_event_confirmed_after_the_cutoff():
    cutoff = day(126)
    known = [make_event(1, 20), make_event(2, 41), make_event(3, 62), make_event(4, 83)]
    late = make_event(5, 130, decided_on=128)        # inside the scored days, confirmed after
    # The same sales in both (the late event really happened); only what the forecast knows differs.
    knows_late = make_inputs(ITEMS, weeks=20, noise=0.05, extra_days=0, holidays=HOLIDAYS,
                             events=known + [late])
    ignores_late = make_inputs(ITEMS, weeks=20, noise=0.05, extra_days=0, holidays=HOLIDAYS,
                               events=known + [late])
    ignores_late.events = list(known)
    rows_a = scored_rows(knows_late, train_model(knows_late, cutoff, CONFIG), cutoff, AS_OF, CONFIG)
    rows_b = scored_rows(ignores_late, train_model(ignores_late, cutoff, CONFIG), cutoff, AS_OF,
                         CONFIG)
    assert [(r.p10, r.p50, r.p90, r.baseline) for r in rows_a] == \
           [(r.p10, r.p50, r.p90, r.baseline) for r in rows_b]


def test_with_too_little_history_nothing_is_scored_and_the_baseline_is_used():
    inputs = make_inputs(ITEMS, weeks=7, noise=0.05, extra_days=0)
    result = run_backtest(inputs, day(49), CONFIG)
    assert (result.cutoffs_scored, result.item_days) == (0, 0)
    assert result.model_mae is None and result.interval_coverage is None
    assert result.chosen_source == "baseline" and "too little history" in result.reason


def test_cutoffs_with_under_eight_weeks_before_them_are_skipped_not_fatal():
    inputs = make_inputs(ITEMS, weeks=12, noise=0.05, extra_days=0)
    result = run_backtest(inputs, day(84), CONFIG)           # cutoffs 77, 70, 63, 56 can train
    assert result.cutoffs_scored == 4


# ------------------------------------------------------------------- storage
def fake_result(as_of, chosen="model"):
    return BacktestResult(as_of, 8, 100, 1.0, 2.0, 0.1, 0.2, 0.8, chosen, "test")


def make_db(tmp_path):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    return connection


def test_a_result_can_be_stored_and_read_back(tmp_path):
    connection = make_db(tmp_path)
    assert latest_backtest(connection) is None
    store_backtest(connection, fake_result(day(140)))
    assert latest_backtest(connection) == fake_result(day(140))


def test_a_result_with_no_metrics_can_be_stored(tmp_path):
    connection = make_db(tmp_path)
    empty = BacktestResult(day(49), 0, 0, None, None, None, None, None, "baseline", "none")
    store_backtest(connection, empty)
    assert latest_backtest(connection) == empty


def test_only_model_or_baseline_can_be_the_chosen_source(tmp_path):
    connection = make_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        store_backtest(connection, fake_result(day(140), chosen="both"))


def test_a_backtest_from_the_last_week_is_reused_and_an_older_or_later_one_is_not(
        tmp_path, monkeypatch):
    connection = make_db(tmp_path)
    calls = []

    def fake_run(inputs, as_of, config):
        calls.append(as_of)
        return fake_result(as_of)
    monkeypatch.setattr(backtest, "run_backtest", fake_run)

    ensure_backtest(connection, None, day(140), CONFIG)       # none stored: runs
    ensure_backtest(connection, None, day(140), CONFIG)       # same day: reused
    ensure_backtest(connection, None, day(147), CONFIG)       # 7 days later: reused
    assert calls == [day(140)]
    ensure_backtest(connection, None, day(148), CONFIG)       # 8 days later: runs
    assert calls == [day(140), day(148)]
    ensure_backtest(connection, None, day(141), CONFIG)       # older than the stored one: runs
    assert calls == [day(140), day(148), day(141)]


# -------------------------------------------------------------------- report
def test_the_report_puts_model_and_baseline_side_by_side():
    lines = format_report(fake_result(day(140)), CONFIG).splitlines()
    assert lines[1].split() == ["model", "baseline"]
    assert lines[2].startswith("mean absolute error") and lines[2].split()[-2:] == ["1.000", "2.000"]
    assert lines[3].startswith("error / item level") and lines[3].split()[-2:] == ["0.100", "0.200"]
    assert "held 80.0%" in lines[4] and lines[5] == "Forecast used: model (test)"


def test_the_report_for_an_empty_result_gives_the_reason_without_a_table():
    empty = BacktestResult(day(49), 0, 0, None, None, None, None, None, "baseline", "too short")
    text = format_report(empty, CONFIG)
    assert "mean absolute error" not in text
    assert "Forecast used: baseline (too short)" in text


def test_the_command_runs_the_backtest_stores_it_and_prints_the_report(
        tmp_path, monkeypatch, capsys):
    connection = make_db(tmp_path)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.execute("INSERT INTO lot VALUES ('BASE', 'ITM1', 100000, ?, NULL, 1)",
                           (str(day(0)),))
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, 5, 1)",
                               [(str(day(n)),) for n in range(140)])
    connection.close()
    monkeypatch.setattr("sys.argv", ["backtest", "--db", str(tmp_path / "test.db")])
    main()
    output = capsys.readouterr().out
    assert "Backtest as of 2026-10-19" in output and "mean absolute error" in output
    assert "Forecast used:" in output
    assert latest_backtest(connect(tmp_path / "test.db")).as_of == day(140)
