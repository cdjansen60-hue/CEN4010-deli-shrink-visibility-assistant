"""A run keeps a row for every lot it looked at, flagged or not, so the dashboard can show every lot
with stock (the overview) and say why a lot has no projection."""
import pytest

from src.baseline import Baseline
from src.risk import LotRow, flag_item, run_risk
from tests.dashboard_data import Model, build_store, one, use_model
from tests.risk_data import AS_OF, CONFIG, constant_demand, day, item_stock, lot


@pytest.fixture
def store(tmp_path):
    return build_store(tmp_path)


def stored(connection, run_id=None):
    sql = ("SELECT line_id, item_id, expiration_date, days_to_expiration, estimated_stock, "
           "projected_unsold, projected_unsold_low, projected_unsold_high, status, flagged, "
           "forecast_source FROM lot_projection")
    if run_id:
        sql += f" WHERE run_id = {run_id}"
    return {row[0]: row for row in connection.execute(sql + " ORDER BY line_id")}


# ------------------------------------------------------------------ what a run stores
def test_a_baseline_run_stores_every_open_lot_with_why_it_has_no_projection(store):
    run_risk(store, CONFIG)
    rows = stored(store)
    assert set(rows) == {"S1", "T1", "S1B", "BASE", "BASE2"}
    s1, t1 = rows["S1"], rows["T1"]
    assert s1[1:] == ("ITM1", str(day(61)), 5, pytest.approx(12.0), pytest.approx(4.0), None, None,
                      "projected", 1, "baseline")
    assert (t1[3], t1[8], t1[9]) == (4, "projected", 1) and t1[5] == pytest.approx(6.0)
    assert one(store, "SELECT threshold FROM lot_projection WHERE line_id = 'S1'")[0] == pytest.approx(1.2)
    assert one(store, "SELECT threshold FROM lot_projection WHERE line_id = 'T1'")[0] == pytest.approx(1.0)
    assert one(store, "SELECT threshold FROM lot_projection WHERE line_id = 'S1B'")[0] is None
    assert rows["S1B"][8:10] == ("beyond_horizon", 0) and rows["S1B"][4] == pytest.approx(20.0)
    assert rows["S1B"][5] is None and rows["S1B"][3] == 64                 # expires after the horizon
    for undated in ("BASE", "BASE2"):
        assert rows[undated][2:4] == (None, None) and rows[undated][8:10] == ("no_expiration", 0)
        assert rows[undated][5] is None


def test_a_lot_that_is_projected_but_not_flagged_keeps_its_projection(store, monkeypatch):
    use_model(monkeypatch, Model({"ITM1": 2.0, "ITM2": 3.0}))                # T1 sells out
    run_risk(store, CONFIG)
    rows = stored(store)
    assert rows["T1"][8:10] == ("projected", 0)                              # projected, not flagged
    assert rows["T1"][5] == pytest.approx(0.0) and rows["T1"][10] == "model"
    assert rows["S1"][8:10] == ("projected", 1)
    low, high = rows["S1"][6], rows["S1"][7]
    assert (low, high) == (pytest.approx(0.0), pytest.approx(4.0))           # the model's range


def test_the_flagged_rows_are_exactly_the_flags_of_the_run(store, monkeypatch):
    use_model(monkeypatch, Model({"ITM1": 1.2, "ITM2": 1.0}))
    run_risk(store, CONFIG)
    flags = {row[0]: row[1] for row in store.execute(
        "SELECT line_id, projected_unsold FROM flag WHERE run_id = 1")}
    flagged = {line: row[5] for line, row in stored(store, 1).items() if row[9]}
    assert flagged == {line: pytest.approx(value) for line, value in flags.items()} and flags


def test_every_run_has_its_own_rows(store):
    run_risk(store, CONFIG)
    run_risk(store, CONFIG)
    assert set(stored(store, 1)) == set(stored(store, 2))
    assert one(store, "SELECT COUNT(*) FROM lot_projection")[0] == 10


def test_a_lot_with_no_stock_left_is_not_listed(store):
    store.execute("INSERT INTO lot VALUES ('GONE', 'ITM2', 0.5, ?, ?, 1)", (str(day(0)), str(day(70))))
    store.commit()
    run_risk(store, CONFIG)                              # the old stock sold it long ago
    assert "GONE" not in stored(store)


# ------------------------------------------------------------------ the engine's cases, directly
def collected(*lots, baseline, forecast=None):
    rows = []
    flags, _, _ = flag_item("ITM1", item_stock(*lots), baseline, AS_OF, CONFIG, forecast,
                            collect=rows)
    return flags, rows


def test_an_item_with_too_little_history_gets_no_forecast_rows_with_its_stock():
    short = Baseline("ITM1", "insufficient_history", "21 days of history")
    flags, rows = collected(lot("A", 10, 3), lot("B", 5, None), baseline=short)
    assert flags == []
    assert [(r.line_id, r.status, r.estimated_stock, r.projected_unsold) for r in rows] == [
        ("A", "no_forecast", 10, None), ("B", "no_forecast", 5, None)]
    assert rows[0].days_to_expiration == 3 and rows[1].days_to_expiration is None


def test_missing_sales_days_suppress_the_flag_but_the_projection_is_kept_and_labeled():
    suppressed = constant_demand(1.0, suppress_flags=True)
    flags, rows = collected(lot("A", 10, 4), baseline=suppressed)
    assert flags == []
    (row,) = rows
    assert (row.status, row.flagged, row.projected_unsold) == ("suppressed", False, pytest.approx(6.0))
    assert row.days_to_expiration == 4 and row.expiration_date == day(4)


def test_collecting_does_not_change_what_the_engine_returns():
    lots = (lot("A", 10, 4), lot("B", 20, 9), lot("C", 3, None), lot("D", 8, 30))
    plain = flag_item("ITM1", item_stock(*lots), constant_demand(1.0), AS_OF, CONFIG)
    rows = []
    with_rows = flag_item("ITM1", item_stock(*lots), constant_demand(1.0), AS_OF, CONFIG,
                          collect=rows)
    assert plain == with_rows
    assert {r.line_id: r.status for r in rows} == {
        "A": "projected", "B": "projected", "C": "no_expiration", "D": "beyond_horizon"}


def test_a_projected_row_flags_exactly_at_the_threshold():
    # 10 lb, 4 days, 1.5 a day: 4 lb left, the threshold is 1.0 (10% of 10 lb is 1.0, unit is 1).
    flags, rows = collected(lot("A", 10, 4), baseline=constant_demand(1.5))
    assert [r.flagged for r in rows] == [True] and [f.line_id for f in flags] == ["A"]
    flags, rows = collected(lot("A", 10, 4), baseline=constant_demand(2.4))      # 0.4 left
    assert [r.flagged for r in rows] == [False] and flags == []
    assert rows[0].projected_unsold == pytest.approx(0.4)


def test_lot_row_is_a_plain_record():
    row = LotRow("ITM1", "L1", None, None, 5.0, "no_expiration")
    assert (row.projected_unsold, row.flagged, row.forecast_source) == (None, False, "baseline")
