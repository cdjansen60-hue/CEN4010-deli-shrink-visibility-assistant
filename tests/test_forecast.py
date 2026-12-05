import datetime as dt

import numpy as np
import pytest

from src.db import connect, initialize
from src.forecast import (ForecastInputs, ModelUnavailable, item_params, load_inputs,
                          train_model, training_cutoff)
from src.pipeline_config import PipelineConfig
from src.stock import replay_all
from tests.forecast_data import CUTOFF, ITEMS, START, WEEKDAY, day, make_inputs, true_value

CONFIG = PipelineConfig(baseline_weeks=4, min_history_weeks=4, horizon_cap_days=14,
                        flag_min_units=1, flag_fraction=0.10, gap_suppress_days=2,
                        min_training_weeks=8, level_weeks=8, backtest_weeks=8,
                        model_max_iterations=100, random_seed=42,
                        event_window_back_days=1, event_window_ahead_days=14, rationale_max_chars=200,
                        interpreter_model="claude-opus-5-5",
                        calibration_lead_days=3, pattern_weeks=3, pattern_fraction=0.10)


# --------------------------------------------------------------------- cutoff
@pytest.mark.parametrize("as_of, cutoff", [
    (dt.date(2026, 6, 1), dt.date(2026, 6, 1)),      # Monday: the same day
    (dt.date(2026, 6, 3), dt.date(2026, 6, 1)),      # Wednesday
    (dt.date(2026, 6, 7), dt.date(2026, 6, 1)),      # Sunday
    (dt.date(2026, 6, 8), dt.date(2026, 6, 8)),
])
def test_the_training_cutoff_is_the_most_recent_monday(as_of, cutoff):
    assert training_cutoff(as_of) == cutoff


# ---------------------------------------------------------------- item params
def test_level_and_weekday_ratios_come_from_valid_non_holiday_days():
    inputs = make_inputs({"S0": ITEMS["S0"]})
    params = item_params(inputs, "S0", CUTOFF, CONFIG)
    assert params.level == pytest.approx(
        np.mean([true_value("S0", n) for n in range(84 - 56, 84)]))
    # A ratio is the ordinary demand for the weekday over the level. Thursday has the
    # holidays (lifted 1.5) in this data, Wednesday and Friday the days before and after;
    # none of that is in the ratios.
    for weekday in (2, 3, 4, 5):
        assert params.weekday_ratio[weekday] == pytest.approx(20 * WEEKDAY[weekday] / params.level)


def test_the_level_follows_the_last_eight_weeks_not_all_history():
    inputs = make_inputs({"S0": ITEMS["S0"]})
    for date in inputs.sales["S0"]:
        if date < day(28):                                   # demand was double in the first weeks
            inputs.sales["S0"][date] *= 2
    params = item_params(inputs, "S0", CUTOFF, CONFIG)
    assert params.level == pytest.approx(
        np.mean([true_value("S0", n) for n in range(84 - 56, 84)]))


def test_no_stock_days_do_not_count_toward_level_or_ratios():
    inputs = make_inputs({"S0": ITEMS["S0"]})
    inputs.sales["S0"][day(80)] = 0.0                       # a Thursday, recorded as zero
    clean = item_params(inputs, "S0", CUTOFF, CONFIG)
    inputs.no_stock_days = {"S0": {day(80)}}
    skipped = item_params(inputs, "S0", CUTOFF, CONFIG)
    assert skipped.level > clean.level
    assert skipped.weekday_ratio[day(80).weekday()] == pytest.approx(
        20 * WEEKDAY[day(80).weekday()] / skipped.level)


def test_an_item_with_under_four_weeks_of_history_has_no_params():
    inputs = make_inputs({"NEW": (10, 1.0)}, weeks=12)
    inputs.sales["NEW"] = {d: q for d, q in inputs.sales["NEW"].items() if d >= day(60)}
    assert item_params(inputs, "NEW", CUTOFF, CONFIG) is None   # 24 days before the cutoff


# ----------------------------------------------------------------- the model
def test_ordinary_days_are_forecast_close_to_the_true_weekday_demand():
    inputs = make_inputs(ITEMS, noise=0.03)   # noiseless data would sit exactly on the starting guess
    model = train_model(inputs, CUTOFF, CONFIG)
    days = [day(n) for n in (91, 92, 93, 95, 96, 97)]        # day 94 is skipped: a Thursday
    for item_id in ITEMS:
        predicted = model.predict(item_id, days, inputs)
        for date, (_, p50, _) in zip(days, predicted):
            n = (date - START).days
            assert p50 == pytest.approx(true_value(item_id, n), rel=0.05), (item_id, date)


def test_a_holiday_seen_in_the_history_is_forecast_with_its_uplift():
    inputs = make_inputs(ITEMS, noise=0.03)
    inputs.contexts[day(87)] = "Thanksgiving Day"             # the next Thursday, as a holiday
    inputs.contexts[day(86)] = "before:Thanksgiving Day"
    inputs.contexts[day(88)] = "after:Thanksgiving Day"
    model = train_model(inputs, CUTOFF, CONFIG)
    for item_id in ITEMS:
        base, skew = ITEMS[item_id]
        multiplier = lambda n: base * (1 + skew * (WEEKDAY[day(n).weekday()] - 1))
        (_, before, _), (_, holiday, _), (_, after, _) = model.predict(
            item_id, [day(86), day(87), day(88)], inputs)
        assert holiday == pytest.approx(multiplier(87) * 1.5, rel=0.08), item_id
        assert before == pytest.approx(multiplier(86) * 1.15, rel=0.08), item_id
        assert after == pytest.approx(multiplier(88) * 0.7, rel=0.08), item_id


def test_a_holiday_never_seen_is_forecast_as_an_ordinary_day():
    inputs = make_inputs(ITEMS, noise=0.03)
    inputs.contexts[day(91)] = "Never Seen Day"               # a Monday
    model = train_model(inputs, CUTOFF, CONFIG)
    (_, odd, _), (_, ordinary, _) = model.predict("S0", [day(91), day(98)], inputs)
    assert odd == pytest.approx(ordinary, rel=0.15)


def test_the_three_quantiles_are_ordered_and_not_negative_and_have_width_with_noisy_sales():
    inputs = make_inputs(ITEMS, noise=0.15)
    model = train_model(inputs, CUTOFF, CONFIG)
    days = [day(n) for n in range(84, 98)]
    widths = []
    for item_id in ITEMS:
        for p10, p50, p90 in model.predict(item_id, days, inputs):
            assert 0 <= p10 <= p50 <= p90
            widths.append(p90 - p10)
    assert min(widths) > 0


def test_the_same_data_and_settings_give_the_same_forecast():
    inputs = make_inputs(ITEMS, noise=0.1)
    days = [day(n) for n in range(84, 98)]
    first = train_model(inputs, CUTOFF, CONFIG).predict("S0", days, inputs)
    second = train_model(inputs, CUTOFF, CONFIG).predict("S0", days, inputs)
    assert first == second


def test_sales_on_or_after_the_cutoff_do_not_change_the_forecast():
    inputs = make_inputs(ITEMS, noise=0.1)
    days = [day(n) for n in range(84, 98)]
    before = train_model(inputs, CUTOFF, CONFIG).predict("S0", days, inputs)
    for item_sales in inputs.sales.values():
        for date in list(item_sales):
            if date >= CUTOFF:
                item_sales[date] *= 10
    assert train_model(inputs, CUTOFF, CONFIG).predict("S0", days, inputs) == before


def test_gaps_and_no_stock_days_are_not_training_rows():
    inputs = make_inputs({"S0": ITEMS["S0"]})
    valid_before = len([d for d in inputs.sales["S0"] if d < CUTOFF])
    for n in (10, 11, 12):                                    # three missing days
        del inputs.sales["S0"][day(n)]
    inputs.no_stock_days = {"S0": {day(20), day(21)}}        # two days with no stock
    model = train_model(inputs, CUTOFF, CONFIG)
    assert model.n_rows == valid_before - 3 - 2


def test_an_item_with_too_little_history_gets_no_forecast_while_others_do():
    inputs = make_inputs({"S0": ITEMS["S0"], "NEW": (10, 1.0)})
    inputs.sales["NEW"] = {d: q for d, q in inputs.sales["NEW"].items() if d >= day(60)}
    model = train_model(inputs, CUTOFF, CONFIG)
    assert model.predict("NEW", [day(90)], inputs) is None
    assert model.predict("S0", [day(90)], inputs) is not None


def test_under_eight_weeks_of_history_means_no_model():
    inputs = make_inputs({"S0": ITEMS["S0"]}, weeks=6)
    with pytest.raises(ModelUnavailable, match="at least 56"):
        train_model(inputs, day(42), CONFIG)


def test_with_no_usable_item_there_is_no_model():
    with pytest.raises(ModelUnavailable, match="no item"):
        train_model(ForecastInputs({}, {}, {}), CUTOFF, CONFIG)


def test_the_run_record_fields_describe_the_model():
    model = train_model(make_inputs({"S0": ITEMS["S0"]}), CUTOFF, CONFIG)
    assert model.version == "hgb-q10-50-90@2026-08-24"
    assert model.training_window == "2026-06-01..2026-08-23"
    assert ("item-days, 1 items, 0 confirmed events, features: weekday, holiday_context, "
            "event_context") in model.inputs_description


# --------------------------------------------------------------- data store
def make_store(tmp_path, weeks=10):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.execute("INSERT INTO lot VALUES ('BASE', 'ITM1', 100000, ?, NULL, 1)",
                           (str(day(0)),))
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, 5, 1)",
                               [(str(day(n)),) for n in range(weeks * 7)])
    return connection


def test_load_inputs_stores_holidays_and_returns_contexts_over_the_horizon(tmp_path):
    connection = make_store(tmp_path)
    as_of = day(70)
    stock = replay_all(connection, as_of)
    inputs = load_inputs(connection, stock, as_of, CONFIG)
    assert inputs.context_available
    assert sorted(inputs.sales) == ["ITM1"] and len(inputs.sales["ITM1"]) == 70
    assert min(inputs.contexts) == day(0)
    assert max(inputs.contexts) == as_of + dt.timedelta(days=CONFIG.horizon_cap_days)
    assert inputs.contexts[dt.date(2026, 7, 4)] == "Independence Day"
    assert inputs.no_stock_days["ITM1"] == set()


def test_load_inputs_with_no_sales_reports_no_context(tmp_path):
    connection = connect(tmp_path / "empty.db")
    initialize(connection)
    inputs = load_inputs(connection, {}, day(0), CONFIG)
    assert inputs.sales == {} and not inputs.context_available
