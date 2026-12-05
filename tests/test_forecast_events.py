"""Confirmed events as model features: learned from past events, used only from the day they
were confirmed, and never mixed into an item's ordinary weekday pattern."""
import datetime as dt

import pytest

from src.db import connect, initialize
from src.forecast import event_categories, item_params, load_inputs, train_model
from src.notes import confirm, edit, propose, reject, validate_interpretation
from src.stock import replay_all
from tests.forecast_data import (CUTOFF, EVENT_LIFT, ITEMS, WEEKDAY, day, make_event, make_inputs,
                                 true_value)
from tests.risk_data import CONFIG

# Six past events on different weekdays, then one coming up after the cutoff (day 84).
PAST = [make_event(1, 10), make_event(2, 24), make_event(3, 31, 32), make_event(4, 45),
        make_event(5, 52), make_event(6, 66)]
COMING = make_event(7, 90, decided_on=88)           # confirmed on day 88
NOISE = 0.03


def inputs_with(events, **changes):
    return make_inputs(ITEMS, noise=NOISE, events=events, **changes)


# ------------------------------------------------------------------ the categories
def test_event_categories_cover_the_dates_and_the_day_before():
    event = make_event(1, 10, 11)
    assert event_categories([event], known_through=day(100)) == {
        day(9): "before:home_game:higher:moderate",
        day(10): "home_game:higher:moderate",
        day(11): "home_game:higher:moderate"}


def test_an_event_decided_after_the_known_date_is_not_in_the_categories():
    events = [make_event(1, 10, decided_on=8), make_event(2, 20, decided_on=18)]
    assert set(event_categories(events, day(9))) == {day(9), day(10)}       # only the first
    assert set(event_categories(events, day(18))) == {day(9), day(10), day(19), day(20)}
    assert event_categories(events, day(7)) == {}


def test_an_events_own_date_beats_another_events_day_before():
    events = [make_event(1, 10), make_event(2, 11, kind="promotion")]
    categories = event_categories(events, day(100))
    assert categories[day(10)] == "home_game:higher:moderate"      # not "before:promotion..."
    assert categories[day(11)] == "promotion:higher:moderate"


# --------------------------------------------------------------- learning the lift
def test_an_event_seen_in_the_history_is_forecast_with_its_lift_once_it_is_confirmed():
    inputs = inputs_with(PAST + [COMING])
    model = train_model(inputs, CUTOFF, CONFIG)
    for item_id in ITEMS:
        (_, before, _), (_, event_day, _) = model.predict(item_id, [day(89), day(90)], inputs,
                                                          known_through=day(88))
        assert event_day == pytest.approx(true_value(item_id, 90) * EVENT_LIFT, rel=0.08), item_id
        assert before == pytest.approx(true_value(item_id, 89) * EVENT_LIFT, rel=0.08), item_id


def test_an_event_is_not_used_before_the_day_it_was_confirmed():
    inputs = inputs_with(PAST + [COMING])
    without = inputs_with(PAST)
    model = train_model(inputs, CUTOFF, CONFIG)
    days = [day(89), day(90)]
    for item_id in ITEMS:
        a_day_early = model.predict(item_id, days, inputs, known_through=day(87))
        assert a_day_early == model.predict(item_id, days, without, known_through=day(87))


def test_the_forecast_without_the_event_is_the_ordinary_one():
    inputs = inputs_with(PAST)
    model = train_model(inputs, CUTOFF, CONFIG)
    ((_, p50, _),) = model.predict("S0", [day(90)], inputs)
    assert p50 == pytest.approx(true_value("S0", 90), rel=0.08)


# ---------------------------------------------------------------- no look-ahead
def test_training_ignores_an_event_confirmed_after_the_cutoff_even_if_it_is_in_the_past():
    late = make_event(8, 40, decided_on=85)          # about day 40, but only confirmed on day 85
    # The same sales in both (the late event really happened); only what the forecast knows differs.
    knows_late = inputs_with(PAST + [late])
    ignores_late = inputs_with(PAST + [late])
    ignores_late.events = list(PAST)
    days = [day(n) for n in range(84, 98)]
    for item_id in ("S0", "K1"):
        assert (train_model(knows_late, CUTOFF, CONFIG).predict(item_id, days, knows_late)
                == train_model(ignores_late, CUTOFF, CONFIG).predict(item_id, days, ignores_late))


def test_an_event_confirmed_exactly_on_the_cutoff_day_counts_for_that_cutoff():
    on_cutoff = make_event(8, 40, decided_on=84)
    assert train_model(inputs_with(PAST + [on_cutoff]), CUTOFF, CONFIG).n_events == len(PAST) + 1


def test_the_run_record_counts_the_events_the_model_knew():
    model = train_model(inputs_with(PAST + [COMING]), CUTOFF, CONFIG)
    assert model.n_events == len(PAST)               # COMING was decided after the cutoff
    assert f"{len(PAST)} confirmed events" in model.inputs_description


# ------------------------------------------------- events stay out of the weekday pattern
def test_event_days_do_not_change_an_items_ordinary_weekday_demand():
    # No noise, so the only difference from the clean data is the lifted event days.
    with_events = item_params(make_inputs({"S0": ITEMS["S0"]}, events=PAST), "S0", CUTOFF, CONFIG)
    for weekday in range(7):
        ordinary = 20 * WEEKDAY[weekday]             # S0: base 20, skew 1
        assert with_events.level * with_events.weekday_ratio[weekday] == pytest.approx(
            ordinary, rel=1e-9), weekday


def test_without_knowing_the_events_the_weekday_demand_is_contaminated():
    # The same sales, but the events are not known to the forecast, so nothing is excluded.
    contaminated = make_inputs({"S0": ITEMS["S0"]}, events=PAST)
    contaminated.events = []
    params = item_params(contaminated, "S0", CUTOFF, CONFIG)
    assert any(params.level * params.weekday_ratio[weekday] > 20 * WEEKDAY[weekday] * 1.01
               for weekday in range(7))


# ----------------------------------------------------------- only confirmed events load
def test_only_confirmed_and_edited_events_decided_by_the_as_of_date_are_loaded(tmp_path):
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.execute("INSERT INTO sales_daily VALUES ('ITM1', '2026-06-01', 5, 1)")
        for number in range(1, 7):
            connection.execute("INSERT INTO note (note_id, note_date, note_text, source_file_id) "
                               "VALUES (?, '2026-06-01', 'x', 1)", (f"N{number}",))
    today = dt.date(2026, 6, 2)
    answer = validate_interpretation(
        dict(event_type="home_game", start_date="2026-06-05", end_date="2026-06-05",
             direction="higher", magnitude="moderate", rationale="A game."), today, CONFIG)
    ids = {number: propose(connection, f"N{number}", answer, "mock-rules-1")
           for number in range(1, 7)}
    confirm(connection, ids[1], "Dana", "2026-06-01T09:00:00+00:00")           # known
    reject(connection, ids[2], "Dana", "2026-06-01T09:00:00+00:00")            # rejected
    edit(connection, ids[3], "Dana", {"magnitude": "large"}, today, CONFIG,
         decided_at="2026-06-02T09:00:00+00:00")                               # known, edited
    confirm(connection, ids[4], "Dana", "2026-06-03T09:00:00+00:00")           # decided later
    # ids[5] and ids[6] stay proposed.
    inputs = load_inputs(connection, replay_all(connection, today), today, CONFIG)
    assert sorted(event.candidate_id for event in inputs.events) == sorted([ids[1], ids[3]])
    assert {event.magnitude for event in inputs.events} == {"moderate", "large"}
