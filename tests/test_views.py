import datetime as dt
import re

import pytest

from src.access import authenticate
from src.interpreter import MockInterpreter
from src.review import (decide_event, record_action, resolve_exception, review_flag, submit_note)
from src.risk import run_risk
from src import views
from src.views import (COMPARE_WEEK, Shown, calendar_month, calibration_report, day_detail, overview, action_log, comparison_run, exceptions_view, flag_basis,
                       flag_list, notes_view, numbers_without_a_tier, num_text, observed, projected, reason_text, signed_text,
                       run_header)
from tests.dashboard_data import (ACCESS, AS_OF, PASSWORD, Model, add_calibration, build_store,
                                  confirm_event_in_store, one, use_model)
from tests.risk_data import CONFIG, day


@pytest.fixture
def store(tmp_path):
    return build_store(tmp_path)


def run_with(monkeypatch, connection, base, lift=1.10):
    use_model(monkeypatch, Model(base, lift))
    return run_risk(connection, CONFIG)


def manager(connection):
    return authenticate(connection, ACCESS, "maria", PASSWORD)


def is_shown(shown, value, unit="lb", tier=2):
    """A Shown with this value (to rounding), unit and tier."""
    return (shown is not None and shown.value == pytest.approx(value) and shown.unit == unit
            and shown.tier == tier)


def rows_by_lot(view):
    return {row.line_id: row for row in view.rows}


def dump(connection):
    return "\n".join(connection.iterdump())


# ------------------------------------------------------------------ the list, one run
def test_a_baseline_run_lists_the_flags_ranked_soonest_first_with_tiers(store):
    run_risk(store, CONFIG)
    view = flag_list(store)
    assert [(row.rank, row.line_id) for row in view.rows] == [(1, "T1"), (2, "S1")]
    s1 = rows_by_lot(view)["S1"]
    assert is_shown(s1.projected_unsold, 4.0) and s1.estimated_stock.tier == 2
    assert s1.days_to_expiration == observed(5, "days") and s1.days_to_expiration.tier == 1
    assert (s1.projected_low, s1.projected_high, s1.change) == (None, None, None)
    assert (s1.status, s1.status_by, s1.forecast_source) == ("open", None, "baseline")
    assert s1.reason == "Projected 4.0 lb of 12.0 lb unsold, over the 1.2 lb threshold."
    header = view.header
    assert (header.run_id, header.as_of, header.forecast_source) == (1, AS_OF, "baseline")
    assert "Baseline forecast" in header.forecast_label and "not used" in header.forecast_label
    assert header.previous_run_id is None and view.cleared == ()


def test_a_model_run_shows_the_range_and_says_so_in_the_reason(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    s1 = rows_by_lot(flag_list(store))["S1"]
    # 12 lb over 5 days: demand 2.0 a day gives 2.0 unsold; the range runs from 90th to 10th pct.
    assert (s1.projected_unsold.value, s1.projected_low.value, s1.projected_high.value) == (
        pytest.approx(2.0), pytest.approx(0.0), pytest.approx(4.0))
    assert s1.reason == "Projected 2.0 lb of 12.0 lb unsold, over the 1.2 lb threshold."
    assert "Model forecast" in flag_list(store).header.forecast_label


def test_no_runs_gives_no_list(store):
    assert flag_list(store) is None and run_header(store) is None


def test_every_reason_is_at_most_two_sentences_and_fits_a_line():
    cases = [(12, "lb", 4.0, 1.2), (185, "lb", 25.34, 18.5), (1, "ct", 0.5, 1),
             (251, "ct", 39.015, 25.1)]
    for case in cases:
        text = reason_text(*case)
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
        assert len(sentences) == 1 and len(text) <= 70, text


def test_counts_are_whole_numbers_and_weights_keep_one_decimal():
    assert reason_text(251, "ct", 39.015, 25.1) == "Projected 39 ct of 251 ct unsold, over the 25 ct threshold."
    assert reason_text(24, "ct", 7.59, 2.4).startswith("Projected 8 ct of 24 ct unsold")
    assert (num_text(7.6, "ct"), num_text(-0.3, "ct"), num_text(7.6, "lb")) == ("8", "0", "7.6")
    assert (num_text(2.5, "ct"), num_text(3.5, "ct"), num_text(-2.5, "ct")) == ("3", "4", "-3")
    assert (signed_text(2.4, "ct"), signed_text(-2.6, "ct"), signed_text(-0.2, "ct")) == (
        "+2 ct", "-3 ct", "+0 ct")
    assert (signed_text(2.04, "lb"), signed_text(-4.0, "lb"), signed_text(-0.01, "lb")) == (
        "+2.0 lb", "-4.0 lb", "+0.0 lb")
    assert projected(12.4, "ct").text == "12 ct" and projected(12.4, "lb").text == "12.4 lb"
    assert projected(0.02, "lb").text == "0.0 lb"


def test_a_count_item_shows_whole_numbers_everywhere_on_its_row(store, monkeypatch):
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM1'")
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 1.3, "ITM2": 1.0})
    run_with(monkeypatch, store, {"ITM1": 1.9, "ITM2": 1.0})
    row = rows_by_lot(flag_list(store))["S1"]                           # 12 - 5 x 1.9 = 2.5
    assert row.estimated_stock.text == "12 ct" and row.projected_unsold.text == "3 ct"   # 2.5 rounds up
    assert row.reason == "Projected 3 ct of 12 ct unsold, over the 1 ct threshold."
    assert views.describe_change(row.change) == "Better, -3 ct (was 6 ct)"
    assert row.projected_low.text == "1 ct"
    assert flag_basis(store, row.flag_id).lot.received_qty.text == "12 ct"


# ------------------------------------------------------------------ changes since last run
def test_a_flag_is_marked_better_worse_unchanged_or_new_against_the_previous_run(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 3.0})        # S1 6.0 unsold; T1 not flagged
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})        # S1 2.0 (better); T1 6.0 (new)
    view = flag_list(store)
    found = rows_by_lot(view)
    change = found["S1"].change
    assert change.kind == "Better" and is_shown(change.previous, 6.0) and is_shown(change.delta, -4.0)
    assert (found["T1"].change.kind, found["T1"].change.previous) == ("New", None)
    assert (view.header.previous_run_id, view.header.previous_as_of) == (1, AS_OF)
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})        # nothing changes
    assert {r.change.kind for r in flag_list(store).rows} == {"Unchanged"}
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.0})        # S1 worse again
    again = rows_by_lot(flag_list(store))
    assert (again["S1"].change.kind, again["S1"].change.delta.value) == ("Worse", pytest.approx(4.0))
    assert again["T1"].change.kind == "Unchanged"


def test_a_change_inside_the_tolerance_counts_as_unchanged(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    run_with(monkeypatch, store, {"ITM1": 2.0 - 0.005, "ITM2": 1.0})     # 12 - 5 x 1.995 = 2.025
    assert rows_by_lot(flag_list(store))["S1"].change.kind == "Unchanged"


def test_a_count_changes_only_when_the_change_would_show_as_a_whole_unit(store, monkeypatch):
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM1'")
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 1.9, "ITM2": 1.0})            # S1: 12 - 9.5 = 2.5 left
    run_with(monkeypatch, store, {"ITM1": 1.84, "ITM2": 1.0})           # 2.8: up 0.3, which shows as 0
    assert rows_by_lot(flag_list(store))["S1"].change.kind == "Unchanged"
    assert overview_by_lot(overview(store))["S1"].change.kind == "Unchanged"
    run_with(monkeypatch, store, {"ITM1": 1.7, "ITM2": 1.0})            # 3.5: up 0.7, which shows as 1
    row = rows_by_lot(flag_list(store))["S1"]
    assert (row.change.kind, views.describe_change(row.change)) == ("Worse", "Worse, +1 ct (was 3 ct)")


def test_a_dismissed_count_shows_the_change_note_only_for_a_whole_unit_or_more(store, monkeypatch):
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM1'")
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 1.9, "ITM2": 1.0})            # 2.5 left, shown as 3 ct
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    review_flag(store, ACCESS, manager(store), flag_id, "dismissed", "Handled by hand.")
    run_with(monkeypatch, store, {"ITM1": 1.84, "ITM2": 1.0})           # 2.8: 0.3 more
    assert rows_by_lot(flag_list(store))["S1"].dismissal_note is None
    run_with(monkeypatch, store, {"ITM1": 1.7, "ITM2": 1.0})            # 3.5: a whole unit more
    assert rows_by_lot(flag_list(store))["S1"].dismissal_note == (
        "Dismissed at 3 ct projected unsold; now 4 ct.")


def test_the_without_events_line_appears_for_a_count_only_when_events_move_it_a_unit(store, monkeypatch):
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM1'")
    store.commit()
    confirm_event_in_store(store, 58)                                    # lifts days 57 and 58 by 10%
    run_with(monkeypatch, store, {"ITM1": 1.9, "ITM2": 1.0})            # 2.5 without, 2.12 with: 0.38
    assert rows_by_lot(flag_list(store))["S1"].without_events_line is None
    run_with(monkeypatch, store, {"ITM1": 1.9, "ITM2": 1.0}, lift=1.25)  # 2.5 without, 1.55 with
    assert rows_by_lot(flag_list(store))["S1"].without_events_line == (
        "Without confirmed events this lot would project 3 ct unsold; with them 2 ct.")


def test_a_weight_changes_at_a_twentieth_of_a_pound(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.6, "ITM2": 1.0})            # S1: 12 - 8 = 4.0 left
    run_with(monkeypatch, store, {"ITM1": 1.592, "ITM2": 1.0})          # 4.04: up 0.04
    assert rows_by_lot(flag_list(store))["S1"].change.kind == "Unchanged"
    run_with(monkeypatch, store, {"ITM1": 1.578, "ITM2": 1.0})          # 4.11: up 0.07 from 4.04
    assert rows_by_lot(flag_list(store))["S1"].change.kind == "Worse"


def test_the_tolerance_depends_on_the_unit():
    assert views.tolerance_for("lb") == 0.05 and views.tolerance_for("ct") == 0.5
    assert views.tolerance_for("each") == 0.5 and views.tolerance_for("kg") == 0.05


def test_comparison_run_finds_the_previous_run_or_the_one_nearest_a_week_earlier(store):
    for as_of in (day(40), day(48), day(49), day(55)):
        store.execute("INSERT INTO run (as_of, started_at, forecast_source) VALUES (?, 'now', 'baseline')",
                      (str(as_of),))
    store.execute("INSERT INTO run (as_of, started_at, forecast_source) VALUES (?, 'now', 'baseline')",
                  (str(day(56)),))
    store.commit()
    assert comparison_run(store, 5) == (4, day(55))                       # the previous run
    assert comparison_run(store, 5, COMPARE_WEEK) == (3, day(49))         # nearest day 49
    assert comparison_run(store, 1) is None and comparison_run(store, 99) is None


def test_the_week_comparison_changes_which_run_the_change_is_against(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 3.0})
    store.execute("UPDATE run SET as_of = ? WHERE id = 1", (str(day(49)),))
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 3.0})
    store.execute("UPDATE run SET as_of = ? WHERE id = 2", (str(day(55)),))
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 1.6, "ITM2": 3.0})
    previous = rows_by_lot(flag_list(store))["S1"].change
    week = rows_by_lot(flag_list(store, compare=COMPARE_WEEK))["S1"].change
    assert (previous.previous.value, week.previous.value) == (pytest.approx(2.0), pytest.approx(6.0))
    assert week.previous_as_of == day(49)


# ------------------------------------------------------------------ cleared flags
def test_a_flag_that_is_gone_is_listed_with_its_old_projection_and_no_invented_reason(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})            # T1 flagged at 6.0
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 3.0})            # T1 sells out
    (cleared,) = flag_list(store).cleared
    assert cleared.line_id == "T1" and is_shown(cleared.previous_projected, 6.0)
    assert cleared.why == ("No longer flagged: below the threshold now, or the item's data checks "
                           "suppress it.")


@pytest.mark.parametrize("expires", [55, 56])                 # before the as-of date, and on it
def test_a_cleared_flag_names_an_expired_lot(store, monkeypatch, expires):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    store.execute("UPDATE lot SET expiration_date = ? WHERE line_id = 'T1'", (str(day(expires)),))
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    assert [c.why for c in flag_list(store).cleared] == ["The lot has expired."]


def test_a_cleared_flag_names_the_event_confirmed_since_the_previous_run(store, monkeypatch):
    base = {"ITM1": 2.0, "ITM2": 2.2}
    run_with(monkeypatch, store, base)                                   # T1: 10 - 8.8 = 1.2, flagged
    assert "T1" in rows_by_lot(flag_list(store))
    confirm_event_in_store(store, 58)
    result = run_with(monkeypatch, store, base)                          # with the event: 0.76
    view = flag_list(store)
    assert "T1" not in rows_by_lot(view) and "T1" not in {f.line_id for f in result.flags}
    (cleared,) = view.cleared
    assert cleared.why == f"Home game, {day(58)} (+10%), was confirmed since the previous run."
    assert view.header.events_confirmed_since == (("Home game +10%", str(day(58)), "maria"),)


def test_a_flag_cleared_for_other_reasons_does_not_blame_an_event_already_known(store, monkeypatch):
    confirm_event_in_store(store, 58)                                    # known to both runs
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})             # T1 flagged
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 3.0})             # T1 sells out
    (cleared,) = flag_list(store).cleared
    assert cleared.line_id == "T1" and cleared.why.startswith("No longer flagged")


def test_an_event_confirmed_before_the_previous_run_is_not_listed_as_new(store, monkeypatch):
    confirm_event_in_store(store, 58)
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 2.2})
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 2.2})
    assert flag_list(store).header.events_confirmed_since == ()


# ------------------------------------------------------------------ events on the flag list
def test_a_flag_lists_the_events_in_its_window_and_what_it_would_be_without_them(store, monkeypatch):
    confirm_event_in_store(store, 58)
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    s1 = rows_by_lot(flag_list(store))["S1"]
    assert [(c.label, c.dates) for c in s1.chips] == [("Home game, day before", str(day(57))),
                                                       ("Home game", str(day(58)))]
    assert all(is_shown(c.effect, 10.0, "%") for c in s1.chips)
    assert s1.without_events_line == ("Without confirmed events this lot would project 2.0 lb unsold; "
                                      "with them 1.6 lb.")


def test_a_flag_with_no_event_in_play_has_no_chips_and_no_without_line(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    s1 = rows_by_lot(flag_list(store))["S1"]
    assert s1.chips == () and s1.without_events_line is None


def test_an_event_the_model_cannot_learn_shows_as_a_chip_without_a_number(store, monkeypatch):
    confirm_event_in_store(store, 58, kind="festival")                    # not in the stub's codes
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    chip = rows_by_lot(flag_list(store))["S1"].chips[-1]
    assert chip.label == "Festival" and chip.effect is None and "not learned" in chip.note


# ------------------------------------------------------------------ status on the list
def test_status_who_and_when_follow_a_review_and_a_dismissal_shows_what_changed(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.6, "ITM2": 1.0})             # S1 unsold 4.0
    user = manager(store)
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    review_flag(store, ACCESS, user, flag_id, "dismissed", "Already marked down by hand.")
    row = rows_by_lot(flag_list(store))["S1"]
    assert (row.status, row.status_by) == ("dismissed", "maria") and row.status_at.startswith("20")
    assert row.dismissal_note is None                                     # nothing has changed yet
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.0})             # now 6.0 unsold
    row = rows_by_lot(flag_list(store))["S1"]
    assert row.status == "dismissed"
    assert row.dismissal_note == "Dismissed at 4.0 lb projected unsold; now 6.0 lb."
    review_flag(store, ACCESS, user, row.flag_id, "reopened")
    reopened = rows_by_lot(flag_list(store))["S1"]
    assert (reopened.status, reopened.status_by, reopened.dismissal_note) == ("open", None, None)


def test_the_list_can_be_filtered_by_status_and_a_past_expiration_shows_expired(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.0})
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    review_flag(store, ACCESS, manager(store), flag_id, "reviewed")
    assert [r.line_id for r in flag_list(store, statuses={"open"}).rows] == ["T1"]
    assert [r.line_id for r in flag_list(store, statuses={"reviewed"}).rows] == ["S1"]
    store.execute("UPDATE lot SET expiration_date = ? WHERE line_id = 'T1'", (str(day(55)),))
    assert rows_by_lot(flag_list(store))["T1"].status == "expired"


# ------------------------------------------------------------------ the basis (FR-7, E13)
def test_the_basis_resolves_to_the_lot_the_forecast_the_context_and_the_allocation(store, monkeypatch):
    confirm_event_in_store(store, 58)
    store.execute("INSERT INTO context_signal VALUES (?, 'holiday', 'Founders Day', 'test')",
                  (str(day(59)),))
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    basis = flag_basis(store, flag_id)
    # 1. the lot record
    assert (basis.lot.line_id, basis.lot.item_description) == ("S1", "Turkey")
    assert is_shown(basis.lot.received_qty, 12.0, tier=1)
    assert (basis.lot.receipt_date, basis.lot.expiration_date, basis.lot.source_file) == (
        day(56), day(61), "x")
    store.execute("UPDATE source_file SET path = ? WHERE id = 1", ("C:/Users/someone/deli/data/receiving.csv",))
    assert flag_basis(store, flag_id).lot.source_file == "receiving.csv"     # no folder, no user name
    assert basis.lot.received_qty.tier == 1
    # 2. the forecast with its interval, up to the day before the lot expires
    assert [d.day for d in basis.forecast.days] == [day(n) for n in range(56, 61)]
    first, second = basis.forecast.days[0], basis.forecast.days[1]
    assert (first.p10.value, first.p50.value, first.p90.value) == (
        pytest.approx(1.6), pytest.approx(2.0), pytest.approx(2.4))
    assert second.p50.value == pytest.approx(2.2)                         # the day before the event
    assert first.baseline.value == pytest.approx(1.6) and first.p50.tier == 2
    assert basis.forecast.expected_demand.value == pytest.approx(10.4)
    assert (basis.forecast.source, basis.forecast.model_version) == ("model", "stub@2026-07-27")
    # 3. the context used: the holiday, and the event with its estimated effect and who confirmed it
    assert basis.context.holidays == ((day(59), "Founders Day"),)
    (event,) = basis.context.events
    assert (event.label, event.dates, event.direction, event.decided_by) == (
        "Home game", str(day(58)), "higher", "maria")
    assert is_shown(event.effect, 10.0, "%")
    # 4. the allocation assumption, and the item's other lots
    assert "oldest expiration first" in basis.allocation.assumption
    assert is_shown(basis.allocation.this_lot_estimate, 12.0)
    assert [(o.line_id, o.estimated_stock) for o in basis.allocation.other_lots] == [
        ("S1B", None), ("BASE", None)]


def test_every_number_on_the_basis_equals_what_the_flag_stored(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    for row in flag_list(store).rows:
        basis = flag_basis(store, row.flag_id)
        stored = one(store, "SELECT estimated_stock, projected_unsold, days_to_expiration FROM flag "
                            "WHERE id = ?", (row.flag_id,))
        assert basis.allocation.this_lot_estimate.value == stored[0]
        assert basis.row.projected_unsold.value == stored[1]
        assert basis.row.days_to_expiration.value == stored[2]
        assert (basis.lot.expiration_date - AS_OF).days == stored[2]


def test_the_basis_of_a_baseline_flag_says_events_are_not_used(store):
    confirm_event_in_store(store, 58)
    run_risk(store, CONFIG)
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    basis = flag_basis(store, flag_id)
    assert basis.forecast.source == "baseline" and basis.context.events == ()
    assert "not used" in basis.context.events_note
    assert basis.forecast.days[0].p50 is None and basis.forecast.days[0].baseline.value == pytest.approx(1.6)


def test_an_event_after_the_lot_expires_is_not_listed_on_that_flag(store, monkeypatch):
    confirm_event_in_store(store, 66)           # inside the 14-day window, five days after S1 expires
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    s1 = rows_by_lot(flag_list(store))["S1"]
    assert s1.chips == () and s1.without_events_line is None
    basis = flag_basis(store, s1.flag_id)
    assert basis.context.events == () and basis.context.chips == ()
    assert "No confirmed event" in basis.context.events_note


def test_an_event_that_ended_before_the_as_of_date_is_not_on_any_flag(store, monkeypatch):
    confirm_event_in_store(store, 50, 52)
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    assert all(row.chips == () for row in flag_list(store).rows)


def test_the_basis_compares_expected_demand_with_the_previous_run_over_the_same_days(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.6, "ITM2": 1.0})
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    change = flag_basis(store, rows_by_lot(flag_list(store))["S1"].flag_id).forecast.change
    assert change.now.value == pytest.approx(10.0) and change.before.value == pytest.approx(8.0)
    assert is_shown(change.change, 25.0, "%")
    assert change.same_source and change.previous_as_of == AS_OF


def test_the_basis_notes_when_the_forecast_source_changed_between_runs(store, monkeypatch):
    run_risk(store, CONFIG)                                               # baseline first
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    change = flag_basis(store, rows_by_lot(flag_list(store))["S1"].flag_id).forecast.change
    assert change.same_source is False


def test_an_unknown_flag_has_no_basis(store):
    assert flag_basis(store, 999) is None


# ------------------------------------------------------------------ the overview of every lot
def overview_by_lot(view):
    return {row.line_id: row for row in view.rows}


def test_the_overview_lists_every_lot_soonest_first_with_why_some_have_no_projection(store):
    run_risk(store, CONFIG)
    view = overview(store)
    assert [row.line_id for row in view.rows] == ["T1", "S1", "S1B", "BASE2", "BASE"]
    assert (view.lots, view.flagged, view.not_evaluated) == (5, 2, 3)
    assert view.header.forecast_source == "baseline"
    rows = overview_by_lot(view)
    t1, s1 = rows["T1"], rows["S1"]
    assert (t1.item_description, t1.expiration_date, t1.days_to_expiration.text) == (
        "Roast beef", day(60), "4 days")
    assert is_shown(t1.estimated_stock, 10.0) and is_shown(t1.unsold, 6.0)
    assert is_shown(t1.will_sell, 4.0)                       # 10 on hand, 6 left over, so 4 sell
    assert (t1.status, t1.flagged, t1.flag_status) == ("Flagged (priority 1)", True, "open")
    assert (s1.status, s1.low, s1.high) == ("Flagged (priority 2)", None, None)
    assert t1.flag_id is not None and rows["S1B"].flag_id is None
    far = rows["S1B"]
    assert far.status == "Not evaluated: beyond forecast window"
    assert (far.unsold, far.will_sell, far.low) == (None, None, None)
    assert is_shown(far.estimated_stock, 20.0) and far.days_to_expiration.text == "64 days"
    for undated in ("BASE", "BASE2"):
        assert rows[undated].status == "Not evaluated: no expiration date"
        assert rows[undated].expiration_date is None and rows[undated].days_to_expiration is None


def test_a_lot_below_the_flag_threshold_still_shows_its_projection(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 3.0})            # T1 sells out
    t1 = overview_by_lot(overview(store))["T1"]
    assert t1.status == "OK: under its flag threshold of 1.0 lb" and not t1.flagged and t1.flag_id is None
    assert is_shown(t1.unsold, 0.0) and is_shown(t1.will_sell, 10.0)
    assert t1.low is not None and t1.high is not None             # the model's range is kept


def test_the_status_of_an_unflagged_lot_names_its_own_threshold(store, monkeypatch):
    # The threshold is the larger of one selling unit and 10% of what the lot received, so two lots
    # with about the same amount left can differ: 1.0 lb is under it for a 10 lb lot, and a 200 ct
    # lot's threshold is 20 ct.
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM2'")
    store.execute("UPDATE lot SET received_qty = 200 WHERE line_id = 'T1'")
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 2.4, "ITM2": 49.0})           # S1: 0 left; T1: 200 - 196 = 4
    rows = overview_by_lot(overview(store))
    assert rows["S1"].status == "OK: under its flag threshold of 1.2 lb"
    assert rows["T1"].status == "OK: under its flag threshold of 20 ct"


def test_what_will_sell_and_what_is_left_always_add_up_to_what_is_on_hand(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.7})
    projected_rows = [r for r in overview(store).rows if r.unsold is not None]
    assert len(projected_rows) == 2
    for row in projected_rows:
        assert row.will_sell.value + row.unsold.value == pytest.approx(row.estimated_stock.value)
        assert row.will_sell.tier == row.unsold.tier == 2


def test_the_overview_says_when_a_flag_has_been_reviewed_or_dismissed(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.0})
    user = manager(store)
    rows = overview_by_lot(overview(store))
    review_flag(store, ACCESS, user, rows["S1"].flag_id, "reviewed")
    review_flag(store, ACCESS, user, rows["T1"].flag_id, "dismissed", "Handled by hand.")
    after = overview_by_lot(overview(store))
    assert after["S1"].status == "Flagged (priority 2), reviewed"
    assert after["T1"].status == "Flagged (priority 1), dismissed"


def test_the_overview_shows_the_change_since_the_previous_run(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 3.0})            # S1 6.0 left; T1 0 left
    store.execute("INSERT INTO lot VALUES ('N1', 'ITM2', 4, ?, ?, 1)", (str(day(56)), str(day(59))))
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})            # S1 2.0; T1 6.0; N1 new
    view = overview(store)
    assert view.lots == 6 and len(view.rows) == 6                       # one row per lot, not per run
    rows = overview_by_lot(view)
    assert (rows["S1"].change.kind, rows["S1"].change.delta.value) == ("Better", pytest.approx(-4.0))
    assert rows["T1"].change.kind == "Worse"                            # 0 before, though unflagged
    assert is_shown(rows["T1"].change.previous, 0.0)
    assert rows["N1"].change.kind == "New"
    assert rows["S1B"].change is None and rows["BASE"].change is None   # nothing projected to compare


def test_a_lot_that_had_no_projection_last_time_is_new_not_an_error(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    store.execute("UPDATE lot_projection SET status = 'no_forecast', projected_unsold = NULL, "
                  "projected_unsold_low = NULL, projected_unsold_high = NULL WHERE line_id = 'T1'")
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    assert overview_by_lot(overview(store))["T1"].change.kind == "New"


def test_the_overview_has_no_change_without_an_earlier_run(store):
    run_risk(store, CONFIG)
    assert all(row.change is None for row in overview(store).rows)


def test_the_overview_compares_with_the_run_nearest_a_week_earlier_on_request(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.0})
    store.execute("UPDATE run SET as_of = ? WHERE id = 1", (str(day(49)),))
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    store.execute("UPDATE run SET as_of = ? WHERE id = 2", (str(day(55)),))
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 1.6, "ITM2": 1.0})
    assert is_shown(overview_by_lot(overview(store))["S1"].change.previous, 2.0)
    assert is_shown(overview_by_lot(overview(store, COMPARE_WEEK))["S1"].change.previous, 6.0)


def test_the_other_reasons_for_no_projection_read_plainly(store):
    run_risk(store, CONFIG)
    store.execute("UPDATE lot_projection SET status = 'suppressed' WHERE line_id = 'S1'")
    store.execute("UPDATE lot_projection SET status = 'no_forecast', projected_unsold = NULL "
                  "WHERE line_id = 'T1'")
    store.commit()
    rows = overview_by_lot(overview(store))
    assert rows["S1"].status == "Not flagged: sales data missing"
    assert rows["T1"].status == "Not evaluated: too little sales history"
    assert rows["T1"].unsold is None and rows["T1"].will_sell is None


def test_a_count_item_shows_whole_numbers_on_the_overview(store, monkeypatch):
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM2'")
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.35})           # T1: 10 - 4 x 1.35 = 4.6
    t1 = overview_by_lot(overview(store))["T1"]
    assert (t1.estimated_stock.text, t1.unsold.text, t1.will_sell.text) == ("10 ct", "5 ct", "5 ct")
    assert (t1.low.text, t1.high.text) == ("4 ct", "6 ct")             # 3.52 and 5.68 round to 4 and 6


def test_no_run_means_no_overview(store):
    assert overview(store) is None


# ------------------------------------------------------------------ notes
def test_notes_show_the_mock_label_effects_and_what_a_manager_edited(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    user = manager(store)
    first = submit_note(store, ACCESS, user, "Home game Friday.", MockInterpreter(), CONFIG)
    submit_note(store, ACCESS, user, "Back door sticky, maintenance called.", MockInterpreter(), CONFIG)
    views = {note.note_id: note for note in notes_view(store)}
    note = views["UI-1"]
    assert note.candidate.status == "proposed" and note.candidate.is_mock and note.is_mock
    assert note.candidate.interpreter == "Mock interpreter" and note.interpreter == "Mock interpreter"
    assert note.candidate.effect_text == "Not in the forecast until you confirm it."
    assert views["UI-2"].candidate is None and views["UI-2"].status == "no_event"
    assert notes_view(store)[0].note_id == "UI-1"                         # undecided ones come first
    decide_event(store, ACCESS, user, first.candidate_id, "edit", CONFIG, changes={"magnitude": "large"})
    edited = {n.note_id: n for n in notes_view(store)}["UI-1"].candidate
    assert edited.status == "edited" and edited.magnitude == "large"
    assert edited.original["magnitude"] != "large"
    assert edited.effect_text == "Takes effect at the next refresh."


def test_a_notes_candidate_shows_the_effect_the_last_run_estimated(store, monkeypatch):
    confirm_event_in_store(store, 58)
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    (note,) = notes_view(store)
    assert note.candidate.effect_text == "The model's estimate: +10% on these days (projected, tier 2)."
    assert not note.is_mock and note.candidate.interpreter == "x"


def test_notes_say_when_an_event_is_not_used_or_was_not_learned_or_was_rejected(store, monkeypatch):
    confirm_event_in_store(store, 58)
    run_risk(store, CONFIG)                                               # baseline run
    assert notes_view(store)[0].candidate.effect_text == "Baseline forecast: events are not used."
    store.execute("DELETE FROM forecast_effect")
    confirm_event_in_store(store, 62, kind="festival", note_id="N2")
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    festival = {n.note_id: n for n in notes_view(store)}["N2"].candidate
    assert festival.effect_text.startswith("No effect learned")
    store.execute("UPDATE event_candidate SET status = 'rejected' WHERE note_id = 'N2'")
    assert {n.note_id: n for n in notes_view(store)}["N2"].candidate.effect_text == "Not in the forecast."


# ------------------------------------------------------------------ the calendar
def cells(month):
    return {cell.day: cell for week in month.weeks for cell in week}


def test_the_month_is_a_grid_of_whole_weeks_starting_on_monday(store):
    month = calendar_month(store, 2026, 7)                  # July 2026 starts on a Wednesday
    assert month.title == "July 2026" and month.month_start == dt.date(2026, 7, 1)
    assert len(month.weeks) == 5 and all(len(week) == 7 for week in month.weeks)
    assert month.weeks[0][0].day == dt.date(2026, 6, 29) and month.weeks[0][0].day.weekday() == 0
    assert month.weeks[-1][-1].day == dt.date(2026, 8, 2)
    grid = cells(month)
    assert [c.in_month for c in (grid[dt.date(2026, 6, 30)], grid[dt.date(2026, 7, 1)],
                                 grid[dt.date(2026, 7, 31)], grid[dt.date(2026, 8, 1)])] == [False, True, True, False]
    assert sum(c.in_month for c in grid.values()) == 31
    assert month.today is None and not any(c.is_today for c in grid.values())   # no run yet


def test_a_month_that_fits_four_weeks_and_one_that_needs_six(store):
    assert len(calendar_month(store, 2027, 2).weeks) == 4         # Feb 2027: Monday the 1st to Sunday the 28th
    assert len(calendar_month(store, 2026, 2).weeks) == 5         # Feb 2026 starts on a Sunday
    assert len(calendar_month(store, 2026, 8).weeks) == 6         # Aug 2026: Saturday the 1st to Monday the 31st


def test_the_datas_today_is_marked_once(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    month = calendar_month(store, 2026, 7)
    assert month.today == day(56)
    assert [c.day for c in cells(month).values() if c.is_today] == [day(56)]
    august = cells(calendar_month(store, 2026, 8))                       # its first row is July 27 to Aug 2
    assert august[day(56)].is_today and not august[day(56)].in_month
    assert not any(c.is_today for c in cells(calendar_month(store, 2026, 9)).values())


def test_a_confirmed_event_marks_every_day_it_covers_and_a_waiting_one_is_marked_apart(store):
    confirm_event_in_store(store, 58, 60)                                  # July 29 to 31, confirmed
    confirm_event_in_store(store, 62, note_id="N2", kind="festival")        # Aug 2, then made proposed
    store.execute("UPDATE event_candidate SET status = 'proposed', decided_by = NULL, "
                  "decided_at = NULL WHERE note_id = 'N2'")
    store.commit()
    grid = cells(calendar_month(store, 2026, 7))
    for n in (58, 59, 60):
        assert grid[day(n)].confirmed == ("Home game",) and grid[day(n)].waiting == ()
    assert grid[day(57)].confirmed == () and grid[day(61)].confirmed == ()
    assert grid[day(62)].waiting == ("Festival",) and grid[day(62)].confirmed == ()


def test_an_event_that_starts_in_another_month_still_shows_on_the_days_in_this_one(store):
    confirm_event_in_store(store, 64, 68)                                  # Aug 6 to 10
    july = cells(calendar_month(store, 2026, 7))
    august = cells(calendar_month(store, 2026, 8))
    assert all(not c.confirmed for c in july.values())
    assert [d for d, c in august.items() if c.confirmed] == [day(n) for n in range(64, 69)]
    store.execute("UPDATE event_candidate SET start_date = ?, end_date = ?", (str(day(60)), str(day(66))))
    store.commit()
    last_week_of_july = cells(calendar_month(store, 2026, 7))              # grid runs to Aug 2
    assert [d for d, c in last_week_of_july.items() if c.confirmed] == [day(n) for n in range(60, 63)]


def test_an_edited_event_counts_as_confirmed_and_a_rejected_one_is_not_shown(store):
    confirm_event_in_store(store, 58)
    confirm_event_in_store(store, 59, note_id="N2")
    confirm_event_in_store(store, 60, note_id="N3")
    store.execute("UPDATE event_candidate SET status = 'edited' WHERE note_id = 'N2'")
    store.execute("UPDATE event_candidate SET status = 'rejected' WHERE note_id = 'N3'")
    store.commit()
    grid = cells(calendar_month(store, 2026, 7))
    assert grid[day(59)].confirmed == ("Home game",) and grid[day(60)].confirmed == ()
    assert grid[day(60)].waiting == ()


def test_two_events_on_one_day_are_both_listed_and_holidays_are_marked(store):
    confirm_event_in_store(store, 58)
    confirm_event_in_store(store, 58, note_id="N2", kind="promotion")
    store.execute("INSERT INTO context_signal VALUES (?, 'holiday', 'Founders Day', 'test')", (str(day(58)),))
    store.execute("INSERT INTO context_signal VALUES (?, 'weather', 'Rain', 'test')", (str(day(59)),))
    store.commit()
    grid = cells(calendar_month(store, 2026, 7))
    assert grid[day(58)].confirmed == ("Home game", "Promotion")
    assert grid[day(58)].holidays == ("Founders Day",) and grid[day(59)].holidays == ()


def test_the_detail_of_a_day_lists_its_events_holidays_and_notes(store, monkeypatch):
    confirm_event_in_store(store, 58, 59)
    store.execute("INSERT INTO context_signal VALUES (?, 'holiday', 'Founders Day', 'test')", (str(day(58)),))
    store.commit()
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    submit_note(store, ACCESS, manager(store), "Back door sticky.", MockInterpreter(), CONFIG)
    detail = day_detail(store, day(58))
    assert detail.day == day(58) and detail.holidays == ("Founders Day",)
    (event,) = detail.events
    assert (event.label, event.dates, event.status, event.decided_by) == (
        "Home game", f"{day(58)} to {day(59)}", "confirmed", "maria")
    assert event.effect_text == "The model's estimate: +10% on these days (projected, tier 2)."
    assert detail.notes == ()                                            # nothing was written on that day
    written = day_detail(store, day(56))                                 # the data's today
    assert [n.text for n in written.notes] == ["Back door sticky."] and written.events == ()
    assert written.notes[0].note_id == "UI-1" and written.notes[0].status == "no_event"


def test_the_detail_shows_a_waiting_and_a_rejected_event_with_what_that_means(store):
    confirm_event_in_store(store, 58)
    confirm_event_in_store(store, 58, note_id="N2")
    store.execute("UPDATE event_candidate SET status = 'proposed', decided_by = NULL, decided_at = NULL "
                  "WHERE note_id = 'N1'")
    store.execute("UPDATE event_candidate SET status = 'rejected' WHERE note_id = 'N2'")
    store.commit()
    detail = day_detail(store, day(58))
    assert [(e.status, e.effect_text) for e in detail.events] == [
        ("proposed", "Not in the forecast until you confirm it."), ("rejected", "Not in the forecast.")]


def test_the_detail_lists_only_the_notes_written_on_that_day(store):
    for note_id, when in (("A", 50), ("B", 56), ("C", 60)):
        store.execute("INSERT INTO note VALUES (?, ?, ?, 1, 'no_event', 'r', 'x')",
                      (note_id, str(day(when)), f"note {note_id}"))
    store.commit()
    assert [n.note_id for n in day_detail(store, day(56)).notes] == ["B"]
    assert [n.note_id for n in day_detail(store, day(50)).notes] == ["A"]


def test_a_day_with_nothing_on_it_has_an_empty_detail(store):
    detail = day_detail(store, day(40))
    assert (detail.holidays, detail.events, detail.notes) == ((), (), ())


def test_the_calendar_views_carry_no_bare_numbers_and_change_nothing(store, monkeypatch):
    confirm_event_in_store(store, 58, 59)
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    store.commit()
    before = dump(store)
    assert numbers_without_a_tier(calendar_month(store, 2026, 7)) == []
    assert numbers_without_a_tier(day_detail(store, day(58))) == []
    assert dump(store) == before


# ------------------------------------------------------------------ the calibration report
def test_the_calibration_report_lists_weeks_newest_first_with_tiers(store):
    add_calibration(store)
    report = calibration_report(store)
    assert [w.week_start for w in report.weeks] == [day(49), day(42)]
    empty, week = report.weeks
    assert empty.rows == () and empty.totals == () and week.week_end == day(48)
    turkey, beef = week.rows
    assert (turkey.item_description, turkey.lots_expired, turkey.lots_projected, turkey.over) == ("Turkey", 1, 1, False)
    assert is_shown(turkey.projected, 4.0) and is_shown(turkey.discarded, 5.0, tier=1)
    assert is_shown(turkey.variance, 1.0)                              # the S5 variance
    assert beef.projected is None and beef.variance is None and beef.over
    assert report.lead_days == 3


def test_weekly_totals_are_per_unit_and_count_only_projected_lots(store):
    store.execute("UPDATE item SET selling_unit = 'ct' WHERE item_id = 'ITM2'")
    store.commit()
    add_calibration(store)
    (unit_ct, proj_ct, disc_ct), (unit_lb, proj_lb, disc_lb) = calibration_report(store).weeks[1].totals
    assert (unit_ct, proj_ct, disc_ct.text) == ("ct", None, "2 ct")
    assert unit_lb == "lb" and is_shown(proj_lb, 4.0) and is_shown(disc_lb, 5.0, tier=1)


def test_a_pattern_lists_its_scans_in_date_order(store):
    scans = add_calibration(store)
    (pattern,) = calibration_report(store).patterns
    assert (pattern.item_description, pattern.weeks, pattern.first_week, pattern.last_day) == (
        "Roast beef", 3, day(28), day(48))
    assert is_shown(pattern.total_discarded, 5.5, tier=1)
    assert [s.scan_id for s in pattern.scans] == scans and pattern.scans[0].discard_date == day(28)


def test_no_calibration_means_an_empty_report(store):
    report = calibration_report(store)
    assert (report.weeks, report.patterns, report.lead_days) == ((), (), None)


def test_the_calibration_report_carries_its_tiers_and_changes_nothing(store):
    add_calibration(store)
    before = dump(store)
    assert numbers_without_a_tier(calibration_report(store)) == []
    assert dump(store) == before


# ------------------------------------------------------------------ exceptions and the log
def test_exceptions_are_listed_open_first_and_resolved_ones_show_who_and_why(store):
    (open_one,) = exceptions_view(store)
    assert (open_one.type, open_one.record_ref, open_one.reason, open_one.status) == (
        "missing_expiration", "L9", "no expiration date", "open")
    resolve_exception(store, ACCESS, manager(store), open_one.exception_id, "Supplier called.")
    assert exceptions_view(store) == ()
    (done,) = exceptions_view(store, status="resolved")
    assert (done.resolved_by, done.resolution_note) == ("maria", "Supplier called.")
    assert len(exceptions_view(store, status=None)) == 1


def test_the_action_log_lists_reviews_and_actions_newest_first(store, monkeypatch):
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 1.0})
    user = manager(store)
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    review_flag(store, ACCESS, user, flag_id, "reviewed", "Checked the case.")
    record_action(store, ACCESS, user, flag_id, "order_reduced", "Cut Monday's order by 6 lb.")
    log = action_log(store)
    assert [(e.who, e.what, e.line_id, e.item_description, e.detail) for e in log] == [
        ("maria", "order reduced", "S1", "Turkey", "Cut Monday's order by 6 lb."),
        ("maria", "reviewed", "S1", "Turkey", "Checked the case.")]


# ------------------------------------------------------------------ tiers (FR-8, E14) and read-only
def test_every_number_in_every_view_carries_its_tier(store, monkeypatch):
    confirm_event_in_store(store, 58)
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 3.0})
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    user = manager(store)
    submit_note(store, ACCESS, user, "Home game Friday.", MockInterpreter(), CONFIG)
    flag_id = rows_by_lot(flag_list(store))["S1"].flag_id
    review_flag(store, ACCESS, user, flag_id, "reviewed")
    record_action(store, ACCESS, user, flag_id, "other", "Talked to the buyer.")
    views = [flag_list(store), flag_list(store, compare=COMPARE_WEEK), run_header(store),
             overview(store), overview(store, COMPARE_WEEK),
             notes_view(store), exceptions_view(store), action_log(store)]
    views += [flag_basis(store, row.flag_id) for row in flag_list(store).rows]
    assert all(numbers_without_a_tier(view) == [] for view in views)
    shown = [row.projected_unsold for row in flag_list(store).rows]
    assert shown and all(isinstance(value, Shown) and value.tier == 2 for value in shown)
    assert all(row.days_to_expiration.tier == 1 for row in flag_list(store).rows)


def test_the_check_for_untiered_numbers_catches_a_bare_number():
    from dataclasses import dataclass

    @dataclass
    class Bad:
        projected_unsold: float
        flag_id: int

    assert numbers_without_a_tier(Bad(4.0, 7)) == ["projected_unsold"]
    assert numbers_without_a_tier([Bad(1.0, 1)]) == ["[0].projected_unsold"]


def test_shown_says_what_it_is_and_formats_itself():
    assert projected(4.0, "lb").text == "4.0 lb" and projected(4.0, "lb").tier_name == "projected (tier 2)"
    assert observed(12, "lb").tier_name == "recorded (tier 1)"
    assert projected(12.34, "%").text == "+12%" and projected(-10.0, "%").text == "-10%"
    assert projected(None, "lb").text == "n/a"
    assert observed(5, "days").text == "5 days" and observed(1, "days").text == "1 day"


def test_building_the_views_changes_nothing_in_the_database(store, monkeypatch):
    confirm_event_in_store(store, 58)
    run_with(monkeypatch, store, {"ITM1": 1.2, "ITM2": 3.0})
    run_with(monkeypatch, store, {"ITM1": 2.0, "ITM2": 1.0})
    submit_note(store, ACCESS, manager(store), "Home game Friday.", MockInterpreter(), CONFIG)
    store.commit()
    before = dump(store)
    for compare in ("previous", COMPARE_WEEK):
        view = flag_list(store, compare=compare)
        for row in view.rows:
            flag_basis(store, row.flag_id, compare)
    notes_view(store), exceptions_view(store), action_log(store), run_header(store)
    overview(store), overview(store, COMPARE_WEEK)
    assert dump(store) == before
