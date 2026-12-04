import datetime as dt

import pytest

from src.baseline import Baseline
from src.db import connect, initialize
from src.pipeline_config import PipelineConfig
from src.risk import Flag, flag_item, main, project_lots, rank_flags, run_risk
from src.stock import ItemStock, LotStock

CONFIG = PipelineConfig(baseline_weeks=4, min_history_weeks=4, horizon_cap_days=14,
                        flag_min_units=1, flag_fraction=0.10, gap_suppress_days=2,
                        min_training_weeks=8, level_weeks=8, backtest_weeks=8,
                        model_max_iterations=100, random_seed=42)
AS_OF = dt.date(2026, 6, 1)          # a Monday


def day(n):
    return AS_OF + dt.timedelta(days=n)


def lot(line_id, qty, expires_in, received=0, item_id="ITM1"):
    """A lot received `received` days after the as-of date (0 = this morning)."""
    expiration = None if expires_in is None else day(expires_in)
    return LotStock(line_id, item_id, qty, day(received), expiration, qty)


def constant_demand(per_day, **changes):
    return Baseline("ITM1", "ok", expected_by_weekday={weekday: per_day for weekday in range(7)},
                    **changes)


def item_stock(*lots):
    return ItemStock("ITM1", list(lots), set())


def flag_lots(*lots, baseline):
    return flag_item("ITM1", item_stock(*lots), baseline, AS_OF, CONFIG)


# ------------------------------------------------------------------- E3 (S1, S2)
def test_s1_one_lot_of_12_lb_expiring_in_5_days_at_1_6_lb_a_day_is_flagged_with_4_lb():
    # Days 0 to 4 are sellable: 5 x 1.6 = 8.0 lb sold, so 12 - 8.0 = 4.0 lb is left.
    # Threshold = larger of 1 lb and 10% of 12 lb = 1.2 lb. 4.0 >= 1.2, so it is flagged.
    flags, _, _ = flag_lots(lot("S1", 12, 5), baseline=constant_demand(1.6))
    (flag,) = flags
    assert flag.line_id == "S1" and flag.days_to_expiration == 5
    assert flag.projected_unsold == pytest.approx(4.0)
    assert flag.threshold == pytest.approx(1.2)
    assert flag.estimated_stock == 12


def test_s2_two_lots_sales_go_to_the_sooner_lot_first_and_only_that_lot_is_flagged():
    # Demand 2 lb a day. Lot A (6 lb, expires in 2 days) sells on days 0 and 1: 6 - 4 = 2 lb left.
    # Lot B (8 lb, expires in 6 days) sells on days 2 to 5: 4 x 2 = 8 lb, so 0 lb left.
    # Thresholds are 1 lb for both (10% is 0.6 and 0.8). A is flagged, B is not.
    flags, _, skipped = flag_lots(lot("A", 6, 2), lot("B", 8, 6), baseline=constant_demand(2.0))
    (flag,) = flags
    assert flag.line_id == "A" and flag.projected_unsold == pytest.approx(2.0)
    assert skipped == []                       # B was evaluated; it is simply under the threshold
    assert rank_flags(flags)[0].rank == 1


def test_s2_projection_values_for_both_lots():
    projections, _, _ = project_lots([lot("A", 6, 2), lot("B", 8, 6)], lambda d: 2.0, AS_OF, 14)
    assert {p.line_id: p.projected_unsold for p in projections} == {"A": 2.0, "B": 0.0}


# ------------------------------------------------------------------ projection
def test_a_lot_cannot_sell_on_its_expiration_date():
    # Lot expires in 1 day: only day 0 is sellable. Demand 4 a day takes 4 of 10.
    projections, _, _ = project_lots([lot("X", 10, 1)], lambda d: 4.0, AS_OF, 14)
    assert projections[0].projected_unsold == 6.0


def test_demand_follows_the_weekday():
    # As-of Monday. Demand Mon 1, Tue 2, Wed 3 over a lot that expires in 3 days: 10 - 6 = 4.
    baseline = Baseline("ITM1", "ok", expected_by_weekday={0: 1, 1: 2, 2: 3, 3: 9, 4: 9, 5: 9, 6: 9})
    flags, _, _ = flag_lots(lot("X", 10, 3), baseline=baseline)
    assert flags[0].projected_unsold == 4


def test_the_forecast_covers_the_horizon_and_no_more():
    _, forecast, _ = project_lots([lot("X", 10, 6)], lambda d: 1.0, AS_OF, 14)
    assert [d for d, _ in forecast] == [day(n) for n in range(6)]


def test_the_horizon_is_capped_at_14_days_and_later_lots_are_not_evaluated():
    projections, forecast, beyond = project_lots(
        [lot("SOON", 5, 5), lot("EDGE", 5, 14), lot("LATE", 5, 15)], lambda d: 0.5, AS_OF, 14)
    assert len(forecast) == 14
    assert [p.line_id for p in projections] == ["SOON", "EDGE"]
    assert [l.line_id for l in beyond] == ["LATE"]


def test_lots_expired_or_empty_at_the_as_of_morning_are_left_out():
    stock = item_stock(lot("EXPIRED", 5, 0), lot("TODAY", 6, 4), lot("EMPTY", 3, 4))
    stock.lots[2].remaining = 0
    flags, _, _ = flag_item("ITM1", stock, constant_demand(0.0), AS_OF, CONFIG)
    assert [f.line_id for f in flags] == ["TODAY"]


# --------------------------------------------------------------- the threshold
@pytest.mark.parametrize("received, sold_today, flagged", [
    (10, 9, True),        # unsold 1.0 = max(1, 10% of 10 = 1.0): equal counts
    (10, 9.01, False),    # 0.99
    (20, 18, True),       # unsold 2.0 = 10% of 20
    (20, 18.1, False),    # 1.9
    (5, 4, True),         # unsold 1.0; 10% is only 0.5, so the 1 unit minimum applies
    (5, 4.5, False),      # 0.5
])
def test_the_flag_threshold_is_the_larger_of_one_unit_and_ten_percent(received, sold_today, flagged):
    flags, _, _ = flag_lots(lot("X", received, 1), baseline=constant_demand(sold_today))
    assert bool(flags) is flagged


# ------------------------------------------------------------------------ rank
def make_flag(line_id, days, unsold):
    return Flag("ITM1", line_id, days, 10, unsold, 1.0)


def test_flags_rank_by_days_to_expiration_then_by_larger_unsold_then_lot_id():
    ranked = rank_flags([make_flag("C", 3, 2.0), make_flag("B", 2, 1.0), make_flag("A", 3, 5.0),
                         make_flag("E", 3, 2.0), make_flag("D", 3, 2.0)])
    assert [(f.line_id, f.rank) for f in ranked] == [
        ("B", 1), ("A", 2), ("C", 3), ("D", 4), ("E", 5)]


# ---------------------------------------------------------- lots not flagged
def test_a_lot_with_no_expiration_date_is_never_flagged_and_is_reported_as_skipped():
    flags, _, skipped = flag_lots(lot("DATED", 5, 1), lot("UNDATED", 50, None),
                                  baseline=constant_demand(0.0))
    assert [f.line_id for f in flags] == ["DATED"]
    assert skipped == [("UNDATED", "no_expiration")]


def test_a_lot_beyond_the_horizon_is_reported_as_skipped():
    flags, _, skipped = flag_lots(lot("NOW", 5, 2), lot("LATE", 5, 20),
                                  baseline=constant_demand(0.0))
    assert [f.line_id for f in flags] == ["NOW"]
    assert skipped == [("LATE", "beyond_horizon")]


def test_an_item_with_no_forecast_gets_no_flags_and_no_forecast_rows():
    baseline = Baseline("ITM1", "insufficient_history", "21 days of history")
    flags, forecast, skipped = flag_lots(lot("X", 5, 2), baseline=baseline)
    assert (flags, forecast) == ([], [])
    assert skipped == [("X", "no_forecast")]


def test_an_item_with_suppressed_flags_gets_none_but_keeps_its_forecast():
    baseline = constant_demand(0.0, suppress_flags=True, labels=["2 or more days missing"])
    flags, forecast, skipped = flag_lots(lot("X", 5, 2), baseline=baseline)
    assert flags == [] and len(forecast) == 2
    assert skipped == [("X", "flags_suppressed")]


def test_data_labels_travel_with_the_flag():
    baseline = constant_demand(0.0, labels=["1 missing sales day(s) skipped in the last 4 weeks"])
    flags, _, _ = flag_lots(lot("X", 5, 2), baseline=baseline)
    assert flags[0].labels == ["1 missing sales day(s) skipped in the last 4 weeks"]


# ---------------------------------------------------------------- data store
def make_store(tmp_path):
    """Eight weeks of steady 1.6 a day, all from one big undated lot, then an S1 lot of
    12 lb received on the as-of morning (day 56) that expires in 5 days."""
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    with connection:
        connection.execute("INSERT INTO source_file (id, path, status, loaded_at) "
                           "VALUES (1, 'x', 'loaded', 'now')")
        connection.execute("INSERT INTO item VALUES ('ITM1', 'Turkey', 'lb', 1)")
        connection.execute("INSERT INTO lot VALUES ('BASE', 'ITM1', 100000, ?, NULL, 1)",
                           (str(day(0)),))
        connection.execute("INSERT INTO lot VALUES ('S1', 'ITM1', 12, ?, ?, 1)",
                           (str(day(56)), str(day(61))))
        connection.executemany("INSERT INTO sales_daily VALUES ('ITM1', ?, 1.6, 1)",
                               [(str(day(n)),) for n in range(56)])
    return connection


def rows(connection, sql):
    return connection.execute(sql).fetchall()


def test_run_risk_writes_the_run_its_forecast_and_the_ranked_flag(tmp_path):
    connection = make_store(tmp_path)
    result = run_risk(connection, CONFIG)
    assert result.as_of == day(56)
    (flag,) = result.flags
    assert (flag.line_id, flag.rank) == ("S1", 1)

    assert rows(connection, "SELECT as_of, forecast_source FROM run") == [(str(day(56)), "baseline")]
    assert rows(connection, "SELECT forecast_date FROM forecast ORDER BY forecast_date") == [
        (str(day(56 + n)),) for n in range(5)]
    (row,) = rows(connection, "SELECT line_id, days_to_expiration, estimated_stock, "
                              "projected_unsold, projected_unsold_low, projected_unsold_high, "
                              "threshold, rank, status, tier, forecast_source, data_labels, "
                              "allocation_assumption FROM flag")
    assert row[:3] == ("S1", 5, 12)
    assert row[3] == pytest.approx(4.0)
    assert row[4:6] == (None, None)                       # a point forecast has no interval
    assert row[6] == pytest.approx(1.2)
    assert row[7:12] == (1, "open", 2, "baseline", "")
    assert "oldest expiration first" in row[12]
    assert result.skipped == [("ITM1", "BASE", "no_expiration")]


def test_each_run_adds_its_own_rows(tmp_path):
    connection = make_store(tmp_path)
    run_risk(connection, CONFIG)
    run_risk(connection, CONFIG)
    assert rows(connection, "SELECT COUNT(*) FROM run") == [(2,)]
    assert rows(connection, "SELECT run_id, line_id FROM flag ORDER BY run_id") == [(1, "S1"), (2, "S1")]


def test_a_flag_cannot_be_stored_with_a_tier_other_than_2(tmp_path):
    connection = make_store(tmp_path)
    run_risk(connection, CONFIG)
    with pytest.raises(Exception):
        connection.execute("UPDATE flag SET tier = 1")


def test_the_command_prints_the_ranked_flags_as_tier_2_projections(tmp_path, monkeypatch, capsys):
    make_store(tmp_path).close()
    monkeypatch.setattr("sys.argv", ["risk", "--db", str(tmp_path / "test.db")])
    main()
    output = capsys.readouterr().out
    assert "1 flagged lots (tier 2, projected" in output
    assert "  1  ITM1  S1  expires in 5d  stock 12  projected unsold 4.00 (threshold 1.20)" in output
    assert "Not flagged: 1 no_expiration" in output


def test_run_risk_with_no_sales_says_so(tmp_path):
    connection = connect(tmp_path / "empty.db")
    initialize(connection)
    with pytest.raises(ValueError, match="no sales"):
        run_risk(connection, CONFIG)
