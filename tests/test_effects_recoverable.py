"""The injected weekday, holiday, and event effects can be recovered from sales.csv.

Guards the generator: if its noise, stockout, or effect settings change enough to wash
an effect out, the forecaster's backtest would look bad for reasons that have nothing
to do with the forecaster. Uses a 52-week window so holidays have enough days for a
tight tolerance. The seed is fixed, so the result is deterministic.
"""
import datetime as dt

import pytest

from scripts.check_effects import build_table, lifts, weekday_pattern
from src.generate_data import generate

WEEKDAY_TOLERANCE = 0.05   # absolute, on a ratio to the item mean
LIFT_TOLERANCE = 0.05      # relative, observed lift vs injected factor
HOLIDAY_FACTORS = {0.70, 1.15, 1.40, 1.50}
EVENT_FACTORS = {0.80, 1.15, 1.25, 1.30}


@pytest.fixture(scope="module")
def measured(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("effects")
    generate(data_dir, weeks=52, seed=7, start=dt.date(2026, 1, 5))
    table = build_table(data_dir)
    holiday, event = lifts(table)
    return dict(pattern=weekday_pattern(table), holiday=holiday, event=event)


def test_weekday_pattern_recovered(measured):
    worst = measured["pattern"]["diff"].abs().max()
    assert worst < WEEKDAY_TOLERANCE


def test_holiday_lifts_recovered(measured):
    holiday = measured["holiday"]
    assert set(holiday.index) == HOLIDAY_FACTORS
    for injected, row in holiday.iterrows():
        assert row["observed_lift"] == pytest.approx(injected, rel=LIFT_TOLERANCE), injected


def test_event_lifts_recovered(measured):
    event = measured["event"]
    assert set(event.index) == EVENT_FACTORS
    for injected, row in event.iterrows():
        assert row["observed_lift"] == pytest.approx(injected, rel=LIFT_TOLERANCE), injected


def test_holiday_factors_distinguishable(measured):
    """The tolerance must be tighter than the gap between the 1.40 and 1.50 lifts."""
    holiday = measured["holiday"]
    assert holiday.loc[1.50, "observed_lift"] > holiday.loc[1.40, "observed_lift"]
