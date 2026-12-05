"""What each confirmed event and holiday does to the model's forecast (design draft D10), and
that a run stores it with the flag's projection if no event counted."""
import dataclasses

import pytest

from src import risk
from src.backtest import BacktestResult
from src.effects import NOT_LEARNED, compute_effects, percent_change
from src.forecast import train_model, without_events, without_holidays
from src.notes import confirmed_events
from src.risk import run_risk
from tests.forecast_data import CUTOFF, ITEMS, day, make_event, make_inputs
from tests.risk_data import AS_OF, CONFIG, day as risk_day, make_store

# Home games in the history, then one coming up. Thursdays 17, 38, 59, 80 were Thanksgiving-like
# holidays (+50%, +15% the day before, -30% the day after); so is day 94, inside the window.
PAST = [make_event(1, 10), make_event(2, 24), make_event(3, 31, 32), make_event(4, 45),
        make_event(5, 52), make_event(6, 66)]
HOLIDAYS = {day(n): "Thanksgiving Day" for n in (17, 38, 59, 80, 94)}
WINDOW_START = day(88)                         # the as-of date: the window is days 88 to 101
ITEM_IDS = sorted(ITEMS)


def inputs_with(events, holidays=HOLIDAYS):
    return make_inputs(ITEMS, noise=0.03, events=events, holidays=holidays)


def effects_for(events, holidays=HOLIDAYS):
    inputs = inputs_with(events, holidays)
    model = train_model(inputs, CUTOFF, CONFIG)
    return compute_effects(model, inputs, ITEM_IDS, WINDOW_START, CONFIG), inputs, model


def by_kind(effects):
    return {(e.kind, e.start_date): e for e in effects}


# ------------------------------------------------------------------ measuring with a real model
def test_an_event_the_history_taught_the_model_shows_about_its_true_lift():
    coming = make_event(7, 90, decided_on=88)
    effects, _, _ = effects_for(PAST + [coming])
    found = by_kind(effects)
    event, before = found[("event", day(90))], found[("event_before", day(89))]
    assert event.effect_pct == pytest.approx(25.0, abs=5.0)
    assert before.effect_pct == pytest.approx(25.0, abs=5.0)
    assert (event.label, before.label) == ("Home game", "Home game, day before")
    assert event.items == len(ITEMS) and event.ref == "7" and event.note == ""


def test_holidays_in_the_window_show_their_lift_and_the_days_around_them():
    effects, _, _ = effects_for(PAST)
    found = by_kind(effects)
    assert found[("holiday", day(94))].effect_pct == pytest.approx(50.0, abs=6.0)
    assert found[("holiday", day(93))].effect_pct == pytest.approx(15.0, abs=6.0)
    assert found[("holiday", day(95))].effect_pct == pytest.approx(-30.0, abs=6.0)
    assert [found[("holiday", day(n))].label for n in (93, 94, 95)] == [
        "Thanksgiving Day, day before", "Thanksgiving Day", "Thanksgiving Day, day after"]
    assert not [e for e in effects if e.kind != "holiday"]          # no events confirmed


def test_an_event_with_no_history_says_nothing_was_learned_rather_than_zero():
    festival = make_event(7, 90, decided_on=88, kind="festival")
    effects, _, _ = effects_for(PAST + [festival])
    found = by_kind(effects)
    for key in (("event", day(90)), ("event_before", day(89))):
        assert found[key].effect_pct is None and found[key].items == 0
        assert found[key].note == NOT_LEARNED


def test_a_learned_effect_that_points_the_other_way_is_flagged():
    lower = [dataclasses.replace(event, direction="lower") for event in PAST + [make_event(7, 90, decided_on=88)]]
    effects, _, _ = effects_for(lower)
    event = by_kind(effects)[("event", day(90))]
    assert event.effect_pct == pytest.approx(25.0, abs=5.0)          # the data lifts demand
    assert event.note == "the model learned the opposite of the direction entered (lower)"


def test_a_day_before_that_another_event_already_covers_is_not_reported_twice():
    first = make_event(7, 90, decided_on=88)
    second = make_event(8, 91, decided_on=88, kind="promotion")          # its day before is day 90
    effects, _, _ = effects_for(PAST + [first, second])
    found = by_kind(effects)
    assert ("event_before", day(90)) not in found                        # day 90 is the first's own day
    assert ("event_before", day(89)) in found and ("event", day(91)) in found


def test_a_holiday_the_model_never_saw_says_nothing_was_learned():
    holidays = {day(n): "Thanksgiving Day" for n in (17, 38, 59, 80)} | {day(94): "Mystery Day"}
    effects, _, _ = effects_for(PAST, holidays)
    found = by_kind(effects)
    assert found[("holiday", day(94))].effect_pct is None
    assert found[("holiday", day(94))].note == NOT_LEARNED
    assert found[("holiday", day(94))].label == "Mystery Day"


def test_an_event_confirmed_after_the_window_starts_or_outside_it_is_not_listed():
    late = make_event(7, 90, decided_on=95)                          # confirmed after as-of
    far = make_event(8, 110, decided_on=88)                          # starts after the window
    past = make_event(9, 86, decided_on=80)                          # ended before it
    effects, _, _ = effects_for(PAST + [late, far, past])
    assert not [e for e in effects if e.kind != "holiday"]


def test_an_event_that_started_before_the_window_is_measured_on_its_days_inside_it():
    running = make_event(7, 86, 90, decided_on=80)                   # days 86 to 90
    effects, _, _ = effects_for(PAST + [running])
    event = by_kind(effects)[("event", day(88))]
    assert (event.start_date, event.end_date) == (day(88), day(90))
    assert not [e for e in effects if e.kind == "event_before"]      # its day before is outside


def test_an_item_with_no_history_does_not_count():
    inputs = inputs_with(PAST + [make_event(7, 90, decided_on=88)])
    model = train_model(inputs, CUTOFF, CONFIG)
    counted = compute_effects(model, inputs, ITEM_IDS + ["NO-HISTORY"], WINDOW_START, CONFIG)
    assert {e.items for e in counted if e.kind == "event"} == {len(ITEMS)}


def test_the_percentage_is_what_the_model_says_with_the_event_against_without_it():
    inputs = inputs_with(PAST + [make_event(7, 90, decided_on=88)])
    model = train_model(inputs, CUTOFF, CONFIG)
    pct, items = percent_change(model, inputs, without_events(inputs), ITEM_IDS, [day(90)], day(88))
    assert pct == pytest.approx(25.0, abs=5.0) and items == len(ITEMS)
    same, _ = percent_change(model, inputs, inputs, ITEM_IDS, [day(90)], day(88))
    assert same == 0.0
    assert percent_change(model, inputs, without_events(inputs), ["NO-HISTORY"], [day(90)],
                          day(88)) == (None, 0)


def test_taking_an_event_or_holiday_out_leaves_the_original_inputs_alone():
    inputs = inputs_with(PAST + [make_event(7, 90, decided_on=88)])
    inputs.event_context_on(day(90), day(88))                        # fill the cache
    cleared = without_events(inputs, {7})
    assert [e.candidate_id for e in cleared.events] == [1, 2, 3, 4, 5, 6]
    assert len(inputs.events) == 7 and inputs.event_context_on(day(90), day(88)) != "none"
    assert cleared.event_context_on(day(90), day(88)) == "none"
    assert [e.candidate_id for e in without_events(inputs).events] == []
    ordinary = without_holidays(inputs, {day(94)})
    assert ordinary.context_on(day(94)) == "none" and inputs.context_on(day(94)) != "none"
    assert ordinary.context_on(day(93)) == inputs.context_on(day(93))


# ------------------------------------------------------------------ stored by a run
class EventAwareModel:
    """A stand-in for a trained model: 2.0 a day, 10% more on a day with a confirmed event (the
    event's own days and the day before, as the real categories are)."""
    version = "stub@2026-07-27"
    training_window = "2026-06-01..2026-07-26"
    inputs_description = "stub"
    event_codes = {"home_game:higher:moderate": 0, "before:home_game:higher:moderate": 1}
    categories = {}

    def predict(self, item_id, days, inputs, known_through=None):
        rows = []
        for the_day in days:
            p50 = 2.0 * (1.10 if inputs.event_context_on(the_day, known_through) != "none" else 1.0)
            rows.append((p50 * 0.8, p50, p50 * 1.2))
        return rows


def confirm_event_in_store(connection, start, end=None, decided=55, kind="home_game"):
    connection.execute("INSERT INTO note VALUES ('N1', ?, 'Home game.', 1, 'interpreted', NULL, 'x')",
                       (str(risk_day(decided)),))
    connection.execute(
        "INSERT INTO event_candidate (note_id, event_type, start_date, end_date, direction, "
        "magnitude, rationale, status, decided_by, decided_at, interpreter_version, proposed_json) "
        "VALUES ('N1', ?, ?, ?, 'higher', 'moderate', 'r', 'confirmed', 'maria', ?, 'x', '{}')",
        (kind, str(risk_day(start)), str(risk_day(end or start)), f"{risk_day(decided)}T09:00:00+00:00"))
    connection.commit()


def use_model(monkeypatch, model):
    monkeypatch.setattr(risk, "ensure_backtest", lambda *a, **k: BacktestResult(
        as_of=risk_day(56), cutoffs_scored=8, item_days=100, model_mae=1.0, baseline_mae=2.0,
        model_scaled_mae=0.5, baseline_scaled_mae=1.0, interval_coverage=0.8, chosen_source="model",
        reason="model MAE 1.0 vs baseline MAE 2.0"))
    monkeypatch.setattr(risk, "train_model", lambda inputs, cutoff, config: model)


def rows(connection, sql):
    return connection.execute(sql).fetchall()


def test_a_run_stores_each_events_effect_and_the_projection_without_events(tmp_path, monkeypatch):
    connection = make_store(tmp_path)
    confirm_event_in_store(connection, 58)                    # a lift on day 58, inside S1's life
    use_model(monkeypatch, EventAwareModel())
    run_risk(connection, CONFIG)
    # S1: 12 lb, days 56 to 60. The event on day 58 lifts days 57 and 58 by 10%: 2+2.2+2.2+2+2
    # = 10.4 sold, 1.6 left. Without the event: 10 sold, 2.0 left.
    assert rows(connection, "SELECT projected_unsold, projected_unsold_no_events FROM flag") == [
        (pytest.approx(1.6), pytest.approx(2.0))]
    stored = rows(connection, "SELECT kind, ref, label, start_date, end_date, effect_pct, items, note "
                              "FROM forecast_effect ORDER BY kind")
    assert stored == [
        ("event", "1", "Home game", str(risk_day(58)), str(risk_day(58)), 10.0, 1, ""),
        ("event_before", "1", "Home game, day before", str(risk_day(57)), str(risk_day(57)), 10.0, 1, "")]


def test_with_a_higher_event_the_projection_without_it_is_never_lower(tmp_path, monkeypatch):
    connection = make_store(tmp_path)
    confirm_event_in_store(connection, 58, 59)
    use_model(monkeypatch, EventAwareModel())
    run_risk(connection, CONFIG)
    unsold, without = rows(connection, "SELECT projected_unsold, projected_unsold_no_events FROM flag")[0]
    assert without >= unsold


def test_an_event_confirmed_after_the_as_of_date_changes_neither(tmp_path, monkeypatch):
    connection = make_store(tmp_path)
    confirm_event_in_store(connection, 58, decided=60)        # confirmed 4 days after the run's date
    use_model(monkeypatch, EventAwareModel())
    run_risk(connection, CONFIG)
    assert rows(connection, "SELECT projected_unsold, projected_unsold_no_events FROM flag") == [
        (pytest.approx(2.0), pytest.approx(2.0))]
    assert rows(connection, "SELECT * FROM forecast_effect") == []


def test_a_run_with_no_events_still_stores_the_projection_and_no_effect_rows(tmp_path, monkeypatch):
    connection = make_store(tmp_path)
    use_model(monkeypatch, EventAwareModel())
    run_risk(connection, CONFIG)
    assert rows(connection, "SELECT projected_unsold, projected_unsold_no_events FROM flag") == [
        (pytest.approx(2.0), pytest.approx(2.0))]
    assert rows(connection, "SELECT * FROM forecast_effect") == []


def test_a_baseline_run_stores_no_effects_and_no_projection_without_events(tmp_path):
    connection = make_store(tmp_path)
    confirm_event_in_store(connection, 58)
    result = run_risk(connection, CONFIG)                     # eight weeks only: the baseline wins
    assert result.forecast_source == "baseline"
    assert rows(connection, "SELECT projected_unsold_no_events FROM flag") == [(None,)]
    assert rows(connection, "SELECT * FROM forecast_effect") == []
    assert [e.candidate_id for e in confirmed_events(connection, risk_day(56))] == [1]
